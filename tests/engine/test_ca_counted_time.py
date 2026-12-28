"""The time of a CA point is counted, and the saved charge follows it.

Lines of a fast read reach the computer in bursts. The time a line arrived
is therefore not the time its sample was taken, and a charge integrated
over arrival times is wrong. The engine counts instead: sample k (from 0)
of a channel's run is at ``t0 + k * interval``, where t0 is the time the
first sample arrived and the interval is the one in the script. A sample
the instrument flags "timing not met" was taken after its turn; the count
starts again there, at the time it arrived.

The engine is fed the lines an instrument would send, each at a time the
test chooses. The expected times and charges are written out by hand.
"""

from __future__ import annotations

import csv
import json
import os
import sys

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

PyQt6 = pytest.importorskip("PyQt6")

from PyQt6.QtWidgets import QApplication  # noqa: E402

from src.agent.engine_adapter import EngineAdapter  # noqa: E402
from src.data.exporters import CSVExporter, PsSessionExporter  # noqa: E402
from src.data.models import AutoSaveConfig, TechniqueConfig  # noqa: E402
from src.engine import measurement_engine  # noqa: E402
from src.engine.measurement_engine import MeasurementEngine  # noqa: E402
from src.gui.plot_widget import LivePlotWidget  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication(sys.argv)
    yield app


class _Clock:
    """Stands in for the engine's clock; the connection moves it."""

    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def clock(monkeypatch) -> _Clock:
    fake = _Clock()
    monkeypatch.setattr(measurement_engine, "time", fake)
    return fake


_E = f"da{2**27 + 250000:07X}u"  # 0.25 V


def _packet(picoamperes: int, late: bool = False) -> str:
    return f"P{_E};ba{2**27 + picoamperes:07X}p,1{int(late)},202"


class _Connection:
    """Replays ``(gap, line)`` entries; the gap is the wait before a line.

    ``halt_at`` is ``(entry number, seconds)``: Halt before that entry and
    Resume so many seconds later. ``abort_at`` is the entry at which the
    person presses Abort.
    """

    is_connected = True
    firmware_version = "espico1601"
    serial_number = "TESTUNIT"

    def __init__(self, engine, clock, entries, halt_at=None, abort_at=None):
        self._engine = engine
        self._clock = clock
        self._entries = list(entries)
        self._halt_at = halt_at
        self._abort_at = abort_at
        self._index = 0

    def send_script(self, lines, save_to=None) -> None:
        pass

    def read_response(self, timeout=None) -> str:
        if self._index == self._abort_at:
            self._engine.abort()
            return ""
        if self._halt_at is not None and self._index == self._halt_at[0]:
            self._engine.halt()
            self._clock.sleep(self._halt_at[1])
            self._engine.resume()
            self._halt_at = None
        if self._index >= len(self._entries):
            return ""
        gap, line = self._entries[self._index]
        self._index += 1
        self._clock.sleep(gap)
        return line

    def abort(self) -> None:
        pass

    def halt(self) -> None:
        pass

    def resume(self) -> None:
        pass


def _run(clock, entries, channels=(3,), technique="ca", params=None, **kwargs):
    """Run the engine over *entries* without its thread; return the engine."""
    config_args = {
        name: kwargs.pop(name)
        for name in ("auto_save", "continuous")
        if name in kwargs
    }
    engine = MeasurementEngine()
    engine._connection = _Connection(engine, clock, entries, **kwargs)  # noqa: SLF001
    engine._config = TechniqueConfig(  # noqa: SLF001
        technique=technique,
        params=(
            {"e_dc": 0.25, "t_run": 0.01, "t_interval": 0.002, "cr": "2u"}
            if params is None
            else params
        ),
        channels=list(channels),
        **config_args,
    )
    engine._run_measurement()  # noqa: SLF001
    return engine


def _times(engine, channel=3) -> list[float]:
    return engine.result.channel_data(channel).timestamps()


# Five samples of 2 ms: 400, 100, 300, 200 and 500 nA. The first arrives
# alone, the next three together 0.3 s later, the last one after that.
_CURRENTS = [400_000, 100_000, 300_000, 200_000, 500_000]
_GAPS = [0.031, 0.3, 0.00005, 0.00005, 0.001]
_READ = [
    (0, "e"),
    (0, "M0007"),
    *[(gap, _packet(pa)) for gap, pa in zip(_GAPS, _CURRENTS)],
    (0, "*"),
    (0, "+"),
]
_TIMES = [0.031, 0.033, 0.035, 0.037, 0.039]
# Trapezoid by hand, in nA x 2 ms: 250, 200, 250 and 350 give 0.5, 0.9,
# 1.4 and 2.1 nC. Over the arrival times the first step alone would be
# 250 nA x 0.3 s = 75 nC.
_CHARGE_UC = [0.0, 0.0005, 0.0009, 0.0014, 0.0021]


def _session(result, path) -> tuple[dict, dict]:
    """Export and read back; return ``(curve, arrays by type)``."""
    PsSessionExporter().export_pssession(result, str(path))
    text = path.read_bytes().decode("utf-16").replace("\ufeff", "")
    (measurement,) = json.loads(text)["Measurements"]
    (curve,) = measurement["Curves"]
    arrays = {
        a["Type"].rsplit("DataArray", 1)[1]: [v["V"] for v in a["DataValues"]]
        for a in measurement["DataSet"]["Values"]
    }
    return curve, arrays


def _rows(path) -> tuple[list[str], list[list[str]]]:
    with open(path, newline="", encoding="utf-8") as handle:
        rows = [r for r in csv.reader(handle) if not r[0].startswith("#")]
    return rows[0], rows[1:]


# ---------------------------------------------------------------------------
# One plain read: result, live plot, session file, both CSV files
# ---------------------------------------------------------------------------


def test_points_are_one_interval_apart_however_they_arrive(qapp, clock) -> None:
    engine = _run(clock, _READ)

    assert _times(engine) == pytest.approx(_TIMES, abs=1e-12)
    # The currents are the ones that were sent, in order.
    assert [
        round(p.variables["current"] * 1e12) for p in engine.result.data_points
    ] == _CURRENTS


def test_the_session_file_has_the_counted_times_and_their_charge(
    qapp, clock, tmp_path
) -> None:
    engine = _run(clock, _READ)

    curve, arrays = _session(engine.result, tmp_path / "ca.pssession")

    x = [v["V"] for v in curve["XAxisDataArray"]["DataValues"]]
    assert x == pytest.approx([0.0, 0.002, 0.004, 0.006, 0.008], abs=1e-12)
    assert arrays["Time"] == pytest.approx(x, abs=1e-12)
    assert curve["XAxisDataArray"]["IntervalTime"] == pytest.approx(0.002)
    assert arrays["Charge"] == pytest.approx(_CHARGE_UC, abs=1e-15)
    y = [v["V"] for v in curve["YAxisDataArray"]["DataValues"]]
    assert y == [
        p.variables["current"] * 1e6 for p in engine.result.data_points
    ]


def test_both_csv_files_have_the_counted_times(qapp, clock, tmp_path) -> None:
    saved: list[str] = []
    engine = _run(
        clock,
        _READ,
        auto_save=AutoSaveConfig(enabled=True, output_dir=str(tmp_path / "a")),
    )
    saved = [str(p) for p in (tmp_path / "a").rglob("ch03.csv")]
    saved += CSVExporter().export_csv(engine.result, str(tmp_path / "b"))

    assert len(saved) == 2
    for path in saved:
        header, rows = _rows(path)
        assert header[0] == "timestamp"
        assert [float(row[0]) for row in rows] == pytest.approx(
            _TIMES, abs=1e-12
        )
        current = header.index("current")
        assert [round(float(row[current]) * 1e12) for row in rows] == _CURRENTS


def test_the_live_plot_is_sent_the_same_times(qapp, clock) -> None:
    engine = MeasurementEngine()
    engine._connection = _Connection(engine, clock, _READ)  # noqa: SLF001
    engine._config = TechniqueConfig(  # noqa: SLF001
        technique="ca", params={"t_run": 0.01, "t_interval": 0.002}, channels=[3]
    )
    plot = LivePlotWidget()
    plot.set_technique("ca")
    sent: list = []
    engine.data_point_ready.connect(sent.append)

    engine._run_measurement()  # noqa: SLF001

    assert sent == engine.result.data_points
    assert [plot._extract_x(p) for p in sent] == pytest.approx(  # noqa: SLF001
        _TIMES, abs=1e-12
    )
    plot.deleteLater()


# ---------------------------------------------------------------------------
# Reads that do not go straight through
# ---------------------------------------------------------------------------


def test_a_stopped_read_keeps_counted_times(qapp, clock, tmp_path) -> None:
    engine = _run(clock, _READ, abort_at=5)  # three samples were read

    assert _times(engine) == pytest.approx(_TIMES[:3], abs=1e-12)
    _, arrays = _session(engine.result, tmp_path / "ca.pssession")
    assert arrays["Charge"] == pytest.approx(_CHARGE_UC[:3], abs=1e-15)


def test_a_pause_shows_and_the_count_starts_again_after_it(
    qapp, clock
) -> None:
    entries = list(_READ)
    entries[5] = (0.001, entries[5][1])
    engine = _run(clock, entries, halt_at=(5, 4.0))

    # Three samples before the pause. The fourth arrived 0.00005 + 4 +
    # 0.001 s after the third line, which came 0.33105 s into the run.
    resumed = 0.031 + 0.3 + 0.00005 + 4.0 + 0.001
    assert _times(engine) == pytest.approx(
        [*_TIMES[:3], resumed, resumed + 0.002], abs=1e-12
    )


def test_time_never_runs_backwards_after_a_short_pause(qapp, clock) -> None:
    """The first sample came 0.25 s late, the pause lasted 0.05 s."""
    entries = [(0, "e"), (0.25, _packet(100_000))]
    entries += [(0, _packet(100_000))] * 100
    entries += [(0.001, _packet(100_000))] * 3
    engine = _run(clock, entries, halt_at=(102, 0.05))

    times = _times(engine)
    steps = [later - earlier for earlier, later in zip(times, times[1:])]
    assert len(times) == 104
    assert steps == pytest.approx([0.002] * 103, abs=1e-12)


def test_a_point_without_a_current_keeps_its_place_in_time(
    qapp, clock, tmp_path
) -> None:
    """A damaged line: the current of the second sample is missing."""
    entries = list(_READ)
    entries[3] = (entries[3][0], f"P{_E};ba80")
    engine = _run(clock, entries)

    assert _times(engine) == pytest.approx(_TIMES, abs=1e-12)
    (path,) = CSVExporter().export_csv(engine.result, str(tmp_path))
    header, rows = _rows(path)
    assert [row[header.index("current")] == "" for row in rows] == [
        False, True, False, False, False,
    ]
    # In the session file every current keeps its own time. By hand: 350 nA
    # over 4 ms, then 250 and 350 nA over 2 ms: 1.4, 1.9 and 2.6 nC.
    curve, arrays = _session(engine.result, tmp_path / "ca.pssession")
    x = [v["V"] for v in curve["XAxisDataArray"]["DataValues"]]
    assert x == pytest.approx([0.0, 0.004, 0.006, 0.008], abs=1e-12)
    assert arrays["Time"] == pytest.approx(x, abs=1e-12)
    assert len(curve["YAxisDataArray"]["DataValues"]) == 4
    assert len(arrays["Potentials"]) == len(arrays["Currents"]) == 4
    assert arrays["Charge"] == pytest.approx(
        [0.0, 0.0014, 0.0019, 0.0026], abs=1e-15
    )


def _two_channels(first, second) -> list:
    """Two runs of _READ's samples; *first* and *second* change a line."""
    entries = [(0, "e")]
    for changed in (first, second):
        run = list(_READ[1:-1])
        for number, line in changed.items():
            run[number] = (run[number][0], line)
        entries += run
    return [*entries, (0, "+")]


@pytest.mark.parametrize("damaged_channel", [1, 3])
@pytest.mark.parametrize("sample", [1, 2, 3, 5])
def test_a_damaged_line_leaves_the_shared_time_of_the_others_alone(
    qapp, clock, tmp_path, sample, damaged_channel
) -> None:
    damaged = {sample: f"P{_E};ba80"}
    lines = (damaged, {}) if damaged_channel == 1 else ({}, damaged)
    engine = _run(clock, _two_channels(*lines), channels=(1, 3))

    path = tmp_path / "ca.pssession"
    PsSessionExporter().export_pssession(engine.result, str(path))
    text = path.read_bytes().decode("utf-16").replace("\ufeff", "")
    (measurement,) = json.loads(text)["Measurements"]
    arrays = measurement["DataSet"]["Values"]
    (shared,) = [a for a in arrays if a["Type"].endswith("DataArrayTime")]
    times = [v["V"] for v in shared["DataValues"]]
    assert times == pytest.approx([0, 0.002, 0.004, 0.006, 0.008], abs=1e-12)
    sizes = {
        channel: {
            len(a["DataValues"])
            for a in arrays
            if a["Description"] == f"channel{channel}"
        }
        for channel in (1, 3)
    }
    assert sizes == {damaged_channel: {4}, 4 - damaged_channel: {5}}
    # The interval is the one of the run, also beside the gap.
    curves = [c["XAxisDataArray"] for c in measurement["Curves"]]
    intervals = [a["IntervalTime"] for a in (shared, *curves)]
    assert intervals == pytest.approx([0.002] * 3)


def test_every_channel_counts_from_its_own_first_sample(qapp, clock) -> None:
    first = [(0.05, _packet(1)), (0.2, _packet(2)), (0, _packet(3))]
    second = [(0.07, _packet(4)), (0, _packet(5)), (0.1, _packet(6))]
    entries = [(0, "e"), (0, "M0007"), *first, (0.01, "*")]
    entries += [(0, "M0007"), *second, (0, "*"), (0, "+")]

    engine = _run(clock, entries, channels=(1, 3))

    assert _times(engine, 1) == pytest.approx([0.05, 0.052, 0.054], abs=1e-12)
    assert _times(engine, 3) == pytest.approx([0.07, 0.072, 0.074], abs=1e-12)


def test_every_round_of_a_continuous_run_counts_from_its_first_sample(
    qapp, clock
) -> None:
    round_ = [(0, "e"), (0.05, _packet(1)), (0, _packet(2)), (0, "*")]
    entries = [*round_, (0, "+"), *round_, (100.0, "+")]

    engine = _run(
        clock,
        entries,
        params={"t_run": 60.0, "t_interval": 0.002},
        continuous=True,
    )

    # The engine waits 0.5 s between rounds: 0.05 + 0.5 + 0.05 s.
    assert _times(engine) == pytest.approx([0.05, 0.052, 0.6, 0.602], abs=1e-12)


def test_a_round_never_starts_before_the_end_of_the_one_before(
    qapp, clock
) -> None:
    """The first line of round 1 was held up for 2 s; round 2's was not."""
    first = [(0, "e"), (2.0, _packet(1)), (0, _packet(2)), (0, _packet(3))]
    second = [(0, "e"), (0.05, _packet(4)), (0, _packet(5))]
    entries = [*first, (0, "*"), (0, "+"), *second, (0, "*"), (100.0, "+")]
    engine = _run(
        clock,
        entries,
        params={"t_run": 60.0, "t_interval": 0.5},
        continuous=True,
    )

    # Round 2 arrives at 2.0 + 0.5 + 0.05 s, before round 1's last sample.
    assert _times(engine) == pytest.approx(
        [2.0, 2.5, 3.0, 3.5, 4.0], abs=1e-12
    )


def test_a_write_that_fails_does_not_double_the_rows(
    qapp, clock, tmp_path, monkeypatch
) -> None:
    """The disk reports an error once, after the rows are in the file."""
    from src.data import incremental_writer

    real, calls = os.fsync, []

    def fsync(handle):
        calls.append(handle)
        if len(calls) == 1:
            raise OSError(5, "Input/output error")
        return real(handle)

    monkeypatch.setattr(incremental_writer.os, "fsync", fsync)
    errors = []
    engine = MeasurementEngine()
    engine.measurement_error.connect(errors.append)
    engine._connection = _Connection(engine, clock, _READ)  # noqa: SLF001
    engine._config = TechniqueConfig(  # noqa: SLF001
        technique="ca",
        params={"e_dc": 0.25, "t_run": 0.01, "t_interval": 0.002},
        channels=[3],
        auto_save=AutoSaveConfig(enabled=True, output_dir=str(tmp_path)),
    )
    engine.run()

    assert len(errors) == 1 and "Input/output error" in errors[0]
    (path,) = tmp_path.rglob("ch03.csv")
    _, rows = _rows(path)
    assert [float(row[0]) for row in rows] == pytest.approx(_TIMES)


def test_the_interval_that_the_script_carries_is_counted(qapp, clock) -> None:
    """1/300 s is written \"3m\" in the script: 3 ms, not 3.33 ms."""
    engine = _run(clock, _READ, params={"t_run": 0.5, "t_interval": 1 / 300})

    assert _times(engine)[4] - _times(engine)[0] == pytest.approx(0.012)


def test_the_default_interval_is_counted_when_none_is_given(
    qapp, clock
) -> None:
    engine = _run(clock, _READ, params={"t_run": 0.5})

    assert _times(engine)[1] - _times(engine)[0] == pytest.approx(0.1)


# ---------------------------------------------------------------------------
# Samples the instrument took late ("timing not met")
# ---------------------------------------------------------------------------


def test_an_interval_the_instrument_cannot_keep(qapp, clock, tmp_path) -> None:
    """2 ms are asked and the instrument needs 10 ms: every sample is late."""
    entries = [(0, "e"), (0.031, _packet(_CURRENTS[0]))]
    entries += [(0.01, _packet(pa, late=True)) for pa in _CURRENTS[1:]]
    entries += [(0, "*"), (0, "+")]
    engine = _run(
        clock,
        entries,
        auto_save=AutoSaveConfig(enabled=True, output_dir=str(tmp_path / "a")),
    )

    times = [0.031, 0.041, 0.051, 0.061, 0.071]
    assert _times(engine) == pytest.approx(times, abs=1e-12)
    saved = [str(p) for p in (tmp_path / "a").rglob("ch03.csv")]
    saved += CSVExporter().export_csv(engine.result, str(tmp_path / "b"))
    assert len(saved) == 2
    for path in saved:
        _, rows = _rows(path)
        assert [float(row[0]) for row in rows] == pytest.approx(times)
    # Trapezoid by hand: the same means as in _CHARGE_UC, over 10 ms.
    _, arrays = _session(engine.result, tmp_path / "ca.pssession")
    assert arrays["Charge"] == pytest.approx(
        [5 * charge for charge in _CHARGE_UC], abs=1e-15
    )


def test_the_count_goes_on_from_one_late_sample(qapp, clock) -> None:
    """The third sample comes 0.5 s after its turn, the others on time."""
    engine = _run(
        clock,
        [
            (0, "e"),
            (0.031, _packet(1)),
            (0.002, _packet(2)),
            (0.502, _packet(3, late=True)),
            (0.0001, _packet(4)),
            (0.0039, _packet(5)),
            (0, "+"),
        ],
    )

    assert _times(engine) == pytest.approx(
        [0.031, 0.033, 0.535, 0.537, 0.539], abs=1e-12
    )


def test_a_reader_that_has_caught_up_keeps_nothing_back(qapp, clock) -> None:
    """The reader is 0.6 s behind at the first late sample, then catches up.

    A second late sample, 2 s after its turn, comes when the reader is no
    longer behind: all of the 2 s must be in its time.
    """
    dt = 0.002
    lines = [(0.031, _packet(1)), (0.6 + dt, _packet(2))]
    lines += [(0, _packet(3, late=True))]
    lines += [(0, _packet(4))] * 299  # one burst: 299 x 2 ms caught up
    lines += [(0.004, _packet(5))] * 2
    lines += [(2.0 + dt, _packet(6, late=True)), (dt, _packet(7))]
    engine = _run(clock, [(0, "e"), *lines, (0, "+")])

    times = _times(engine)
    arrived = 0.031 + 0.6 + dt + 2 * 0.004 + 2.0 + dt
    assert times[-2] == pytest.approx(arrived, abs=0.007)
    assert times[-1] - times[-2] == pytest.approx(dt)
    assert all(b > a for a, b in zip(times, times[1:]))


def test_a_late_sample_is_never_put_before_its_turn(qapp, clock) -> None:
    """The first line was held up for 0.25 s; the late one was not."""
    entries = [(0, "e"), (0.25, _packet(1)), (0, _packet(2))]
    entries += [(0.001, _packet(3, late=True)), (0, _packet(4, late=True))]
    engine = _run(clock, entries)

    assert _times(engine) == pytest.approx(
        [0.25, 0.252, 0.254, 0.256], abs=1e-12
    )


def test_a_reader_that_was_already_behind_is_not_taken_for_a_late_sample(
    qapp, clock
) -> None:
    """Reading takes 10 ms a line, the instrument 2 ms a sample.

    When the 51st sample comes late, the reader is 49 x 8 ms = 0.392 s
    behind with samples that were all on time. Its line arrives 0.31 s
    after the one before, so it was taken about 0.31 s after that one, and
    not 0.7 s.
    """
    entries = [(0, "e"), (0.0, _packet(1)), *[(0.01, _packet(1))] * 49]
    entries += [(0.31, _packet(1, late=True)), (0.01, _packet(1))]
    times = _times(_run(clock, entries))

    assert times[:50] == pytest.approx([0.002 * k for k in range(50)])
    assert times[50:] == pytest.approx([0.098 + 0.31, 0.098 + 0.312])


def test_a_computer_that_stood_still_does_not_hide_the_gap(
    qapp, clock
) -> None:
    """No line is read for 10 s, then everything that waited, at once.

    The full buffer has stopped the instrument meanwhile; it goes on when
    the lines are read, with a late sample. That one arrives when it is
    taken, 10.4 s into the run.
    """
    entries = [(0, "e"), (0.0, _packet(1)), *[(0.1, _packet(1))] * 4]
    entries += [(10.0, _packet(1)), *[(0, _packet(1))] * 40]
    entries += [(0, _packet(1, late=True)), (0.1, _packet(1))]
    engine = _run(clock, entries, params={"t_run": 5.0, "t_interval": 0.1})

    times = _times(engine)
    assert times[:46] == pytest.approx([0.1 * k for k in range(46)])
    assert times[46:] == pytest.approx([10.4, 10.5])


def test_a_late_sample_right_after_a_pause(qapp, clock) -> None:
    entries = [(0, "e"), *[(0.002, _packet(1))] * 3]
    entries += [(0.001, _packet(1, late=True)), (0.003, _packet(1, late=True))]
    engine = _run(clock, entries, halt_at=(4, 4.0))

    assert _times(engine) == pytest.approx(
        [0.002, 0.004, 0.006, 4.007, 4.010], abs=1e-12
    )


def test_a_late_sample_inside_a_block_moves_the_stored_time(
    qapp, clock
) -> None:
    """Points of 5 samples; the 2nd sample of the 2nd point is 0.3 s late."""
    on_time = (0.002, _packet(1))
    entries = [(0, "e"), (0.0, _packet(1)), *[on_time] * 5]
    entries += [(0.302, _packet(1, late=True)), *[on_time] * 8]
    engine = _run(
        clock,
        entries,
        params={"t_run": 0.03, "t_interval": 0.01, "samples_per_point": 5},
    )

    assert _times(engine) == pytest.approx([0.008, 0.318, 0.328], abs=1e-12)


def test_blocks_of_samples_that_are_all_late(qapp, clock) -> None:
    """0.1 s points of 50 samples; a sample takes 10.4 ms, not 2 ms."""
    entries = [(0, "e"), (0.0, _packet(100_000))]
    entries += [(0.0104, _packet(100_000, late=True))] * 249
    engine = _run(
        clock,
        entries,
        params={"t_run": 0.5, "t_interval": 0.1, "samples_per_point": 50},
    )

    assert _times(engine) == pytest.approx(
        [0.0104 * (50 * n - 1) for n in range(1, 6)], abs=1e-9
    )


# ---------------------------------------------------------------------------
# The number of late samples is kept, saved and reported
# ---------------------------------------------------------------------------


def _header(path) -> list[str]:
    with open(path, encoding="utf-8") as handle:
        return [ln.rstrip("\n") for ln in handle if ln.startswith("#")]


def _late_line(count: int) -> str:
    return (
        f"# Samples late: {count} (timing not met; the times from the first "
        "one on are estimates)"
    )


def test_the_late_samples_of_each_channel_are_counted_and_saved(
    qapp, clock, tmp_path
) -> None:
    ok, late = _packet(1), _packet(2, late=True)
    entries = [(0, "e"), *[(0.01, ln) for ln in (ok, ok, ok)], (0, "*")]
    entries += [(0.01, ln) for ln in (ok, late, ok, late)]
    entries += [(0, "*"), (0, "+")]

    engine = _run(
        clock,
        entries,
        channels=(1, 3),
        auto_save=AutoSaveConfig(enabled=True, output_dir=str(tmp_path / "a")),
    )

    result = engine.result
    assert result.samples_late == {3: 2}
    assert result.late_note == (
        "2 sample(s) late: the instrument did not keep the interval, and the "
        "times from the first one on are estimates"
    )
    exported = CSVExporter().export_csv(result, str(tmp_path / "b"))
    saved = [*(tmp_path / "a").rglob("ch*.csv"), *exported]
    assert len(saved) == 4
    for path in saved:
        lines = [ln for ln in _header(path) if "late" in ln]
        assert lines == ([_late_line(2)] if "ch03" in str(path) else [])
    path = tmp_path / "ca.pssession"
    PsSessionExporter().export_pssession(result, str(path))
    text = path.read_bytes().decode("utf-16").replace("\ufeff", "")
    assert json.loads(text)["SamplesLate"] == {"3": 2}
    config = engine._config  # noqa: SLF001
    summary = EngineAdapter._summarize(result, config)  # noqa: SLF001
    assert summary["samples_late"] == {"3": 2}
    assert summary["samples_late_note"] == result.late_note
    json.dumps(summary)


def test_a_read_that_kept_time_says_nothing_about_late_samples(
    qapp, clock, tmp_path
) -> None:
    engine = _run(clock, _READ)

    result = engine.result
    assert result.samples_late == {} and result.late_note == ""
    (path,) = CSVExporter().export_csv(result, str(tmp_path))
    assert not any("late" in line for line in _header(path))
    path = tmp_path / "ca.pssession"
    PsSessionExporter().export_pssession(result, str(path))
    assert "SamplesLate" not in path.read_bytes().decode("utf-16")
    config = engine._config  # noqa: SLF001
    summary = EngineAdapter._summarize(result, config)  # noqa: SLF001
    assert not any("late" in key for key in summary)


def test_a_late_sample_that_is_averaged_away_is_counted(qapp, clock) -> None:
    entries = [(0, "e"), (0, _packet(1)), (0.3, _packet(1, late=True))]
    entries += [(0.002, _packet(1))] * 3 + [(0, "+")]  # one point of 5
    engine = _run(
        clock,
        entries,
        params={"t_run": 0.01, "t_interval": 0.01, "samples_per_point": 5},
    )

    assert len(engine.result.data_points) == 1
    assert engine.result.samples_late == {3: 1}


def test_other_techniques_count_no_late_samples(qapp, clock) -> None:
    entries = [(0, "e"), (0.1, _packet(1, late=True)), (0, "*"), (0, "+")]
    engine = _run(clock, entries, technique="ca_alt_mux", params={})

    assert engine.result.samples_late == {}


def test_an_auto_saved_file_gets_the_late_line_of_a_later_round(
    qapp, clock, tmp_path
) -> None:
    """The header is written after round 1, which kept time."""
    round_1 = [(0, "e"), *[(0.002, _packet(1))] * 3, (0, "*"), (0, "+")]
    round_2 = [(0, "e"), (0.002, _packet(1)), (0.5, _packet(1, late=True))]
    entries = [*round_1, *round_2, (0, "*"), (100.0, "+")]

    engine = _run(
        clock,
        entries,
        params={"t_run": 60.0, "t_interval": 0.002},
        continuous=True,
        auto_save=AutoSaveConfig(enabled=True, output_dir=str(tmp_path / "a")),
    )

    (auto,) = (tmp_path / "a").rglob("ch03.csv")
    (exported,) = CSVExporter().export_csv(engine.result, str(tmp_path / "b"))
    assert _late_line(1) in _header(auto)
    without_time = [
        [ln for ln in _header(path) if not ln.startswith("# Timestamp")]
        for path in (auto, exported)
    ]
    assert without_time[0] == without_time[1]
    times = [[row[0] for row in _rows(path)[1]] for path in (auto, exported)]
    assert times[0] == times[1] and len(times[0]) == 5
    assert os.listdir(auto.parent) == ["ch03.csv"]


# ---------------------------------------------------------------------------
# Every other technique keeps the time its line arrived
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("technique", ["cv", "ca_alt_mux", "swv"])
def test_other_techniques_keep_the_arrival_times(
    qapp, clock, technique
) -> None:
    engine = _run(clock, _READ, technique=technique, params={})

    arrived = [0.031, 0.331, 0.33105, 0.3311, 0.3321]
    assert _times(engine) == pytest.approx(arrived, abs=1e-12)
