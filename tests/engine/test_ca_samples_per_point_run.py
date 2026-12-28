"""A CA run with ``samples_per_point``: N samples in, one stored point out.

The engine is fed the lines an instrument would send, as in
``test_ca_range_and_status.py``, with N samples for every point that is to
be stored. The tests read what the engine stored and sent on: one point for
every N samples, each the mean of its samples, at a counted time; the
overload flag, the status bits and the range of the samples; and nothing
for samples that do not fill a block. They then follow the stored points
and the setting through everything that saves or reports the run.

The expected values are written out by hand, not worked out with the code
under test. The instrument is simulated: the last test plays 500 samples a
second through the real connection and the real engine thread, but no test
here shows what a real read looks like with this setting.
"""

from __future__ import annotations

import csv
import json
import logging
import os
import sys

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

PyQt6 = pytest.importorskip("PyQt6")

_COMMS_TESTS = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "comms"
)
if _COMMS_TESTS not in sys.path:
    sys.path.insert(0, _COMMS_TESTS)

from PyQt6.QtCore import QEventLoop, QTimer  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from fake_pico_port import FakePicoPort  # noqa: E402
from src.agent.engine_adapter import EngineAdapter  # noqa: E402
from src.comms.serial_connection import (  # noqa: E402
    PicoConnection,
    PicoConnectionError,
)
from src.data.exporters import CSVExporter, PsSessionExporter  # noqa: E402
from src.data.models import AutoSaveConfig, TechniqueConfig  # noqa: E402
from src.engine import measurement_engine  # noqa: E402
from src.engine.measurement_engine import MeasurementEngine  # noqa: E402

KEY = "samples_per_point"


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


# Applied potential 0.25 V, as the instrument sends it (250000 uV).
_E = f"da{2**27 + 250000:07X}u"
_OK = ",10,202"  # status 0, range 2


def _packet(picoamperes: int, metadata: str = _OK) -> str:
    return f"P{_E};ba{2**27 + picoamperes:07X}p{metadata}"


class _ScriptedConnection:
    """Stands in for the serial connection: replays a list of lines.

    An entry is a line, or ``(seconds, line)``: the clock is then moved on
    by that many seconds before the line is handed out, which is how a
    test says when a line arrived.
    """

    is_connected = True
    firmware_version = "espico1601"
    serial_number = "TESTUNIT"

    def __init__(
        self, lines, clock=None, abort_after=None, pause=None, engine=None
    ):
        self._lines = list(lines)
        self._clock = clock
        self._abort_after = abort_after
        self._pause = pause
        self._engine = engine
        self._handed_out = 0
        self.scripts: list[list[str]] = []
        self.commands: list[str] = []

    def send_script(self, lines, save_to=None) -> None:
        self.scripts.append(list(lines))

    def read_response(self, timeout=None) -> str:
        if self._abort_after is not None and (
            self._handed_out >= self._abort_after
        ):
            # The person pressed Abort: the read comes back empty and the
            # engine sees the request before it reads another line.
            self._engine._abort_requested = True  # noqa: SLF001
            return ""
        if self._pause is not None and self._handed_out == self._pause[0]:
            # The person pressed Halt and, some seconds later, Resume.
            self._engine.halt()
            self._clock.sleep(self._pause[1])
            self._engine.resume()
            self._pause = None
        if not self._lines:
            return ""
        entry = self._lines.pop(0)
        self._handed_out += 1
        if isinstance(entry, tuple):
            gap, entry = entry
            if self._clock is not None:
                self._clock.sleep(gap)
        return entry

    def abort(self) -> None:  # pragma: no cover - not reached
        pass

    def halt(self) -> None:
        self.commands.append("halt")

    def resume(self) -> None:
        self.commands.append("resume")


def _one_channel(packets) -> list:
    return ["e", "M0007", *packets, "*", "+"]


def _burst(seconds: float, currents) -> list:
    """Samples that arrive together, ``seconds`` after the line before."""
    packets = [_packet(pa) for pa in currents]
    return [(seconds, packets[0]), *packets[1:]]


def _config(params=None, channels=(3,), auto_save_dir=None, continuous=False):
    return TechniqueConfig(
        technique="ca",
        params={
            "e_dc": 0.25,
            "t_run": 0.4,
            "t_interval": 0.1,
            "cr": "2u",
            "bw_hz": 400,
            **(params or {}),
        },
        channels=list(channels),
        continuous=continuous,
        auto_save=(
            AutoSaveConfig(enabled=True, output_dir=auto_save_dir)
            if auto_save_dir
            else None
        ),
    )


def _run(qapp, lines, config, clock=None, abort_after=None, pause=None):
    """Run the engine over ``lines`` without its thread.

    ``pause`` is ``(lines read before Halt, seconds until Resume)``.

    Returns ``(engine, connection, emitted, errors, auto_dirs)``; the
    result is ``engine.result``, also for a run that was aborted.
    """
    engine = MeasurementEngine()
    connection = _ScriptedConnection(
        lines,
        clock=clock,
        abort_after=abort_after,
        pause=pause,
        engine=engine,
    )
    emitted: list = []
    finished: list = []
    errors: list[str] = []
    auto_dirs: list[str] = []
    engine.data_point_ready.connect(emitted.append)
    engine.measurement_finished.connect(finished.append)
    engine.measurement_error.connect(errors.append)
    engine.auto_save_completed.connect(auto_dirs.append)
    engine._connection = connection  # noqa: SLF001 - run without the thread
    engine._config = config  # noqa: SLF001
    engine._run_measurement()  # noqa: SLF001
    if abort_after is None:
        assert len(finished) == 1 and not errors, errors
        assert finished[0] is engine.result
    return engine, connection, emitted, errors, auto_dirs


def _nanoamperes(points) -> list[float]:
    return [p.variables["current"] * 1e9 for p in points]


# Twenty samples for four points of five: currents in pA. The four block
# means, worked out by hand, are 102, 205, 298 and 400 nA.
_TWENTY = [
    100000, 101000, 102000, 103000, 104000,
    200000, 210000, 190000, 205000, 220000,
    300000, 300000, 300000, 295000, 295000,
    400000, 380000, 420000, 390000, 410000,
]
_FOUR_MEANS_NA = [102.0, 205.0, 298.0, 400.0]


# ---------------------------------------------------------------------------
# N x M samples give M points
# ---------------------------------------------------------------------------


def test_twenty_samples_give_four_block_means(qapp) -> None:
    lines = _one_channel([_packet(pa) for pa in _TWENTY])

    engine, connection, emitted, _, _ = _run(
        qapp, lines, _config({KEY: 5})
    )

    points = engine.result.data_points
    assert len(points) == 4
    assert _nanoamperes(points) == pytest.approx(_FOUR_MEANS_NA, rel=1e-12)
    # Every variable is averaged: the potential too.
    assert [p.variables["set_potential"] for p in points] == pytest.approx(
        [0.25] * 4
    )
    assert {p.channel for p in points} == {3}
    assert all(set(p.variables) == {"set_potential", "current"} for p in points)
    # The instrument was given t_interval / N; t_run is the request's.
    (script,) = connection.scripts
    assert [line for line in script if "meas_loop_ca" in line] == [
        "meas_loop_ca p c 250m 20m 400m"
    ]
    # The live plot is sent the stored points and no others.
    assert emitted == points
    assert engine.result.num_points == 4
    assert engine.result.params[KEY] == 5


def test_without_the_key_every_sample_is_stored(qapp, monkeypatch) -> None:
    def never(*_args, **_kwargs):  # pragma: no cover - must not run
        raise AssertionError("averaging ran in a run without the key")

    monkeypatch.setattr(measurement_engine, "_averaged_point", never)
    monkeypatch.setattr(
        MeasurementEngine, "_drop_unfinished_block", staticmethod(never)
    )
    lines = _one_channel([_packet(pa) for pa in _TWENTY])

    engine, connection, emitted, _, _ = _run(qapp, lines, _config())

    points = engine.result.data_points
    assert len(points) == 20
    assert _nanoamperes(points) == pytest.approx(
        [pa / 1000 for pa in _TWENTY], rel=1e-12
    )
    assert emitted == points
    assert KEY not in engine.result.params
    (script,) = connection.scripts
    assert [line for line in script if "meas_loop_ca" in line] == [
        "meas_loop_ca p c 250m 100m 400m"
    ]


def test_a_hundred_samples_of_two_milliseconds_give_two_points(qapp) -> None:
    """t_interval 0.1 s with 50 samples: each point is 100 ms of samples."""
    # 100.000 to 100.049 nA, then 200.000 to 200.049 nA.
    currents = [100000 + i for i in range(50)]
    currents += [200000 + i for i in range(50)]
    lines = _one_channel([_packet(pa) for pa in currents])

    engine, connection, _, _, _ = _run(
        qapp, lines, _config({KEY: 50, "t_run": 0.2})
    )

    points = engine.result.data_points
    assert _nanoamperes(points) == pytest.approx(
        [100.0245, 200.0245], rel=1e-12
    )
    (script,) = connection.scripts
    assert "meas_loop_ca p c 250m 2m 200m" in script


# ---------------------------------------------------------------------------
# The time of a stored point is counted
# ---------------------------------------------------------------------------


def test_stored_points_are_exactly_t_interval_apart(qapp, clock) -> None:
    """Lines arrive in bursts; the stored times do not follow them.

    The first sample arrives 0.031 s into the channel's run. Point k
    (from 0) is stored at 0.031 + ((k + 1) * 5 - 1) * 0.02 s.
    """
    # The first five samples arrive together, the next ten 0.7 s later,
    # the last five one by one.
    gaps = [0.031, 0, 0, 0, 0, 0.7, 0, 0, 0, 0, 0, 0, 0, 0, 0]
    gaps += [0.02, 0.02, 0.02, 0.02, 0.02]
    packets = [(gap, _packet(pa)) for gap, pa in zip(gaps, _TWENTY)]

    engine, _, _, _, _ = _run(
        qapp, _one_channel(packets), _config({KEY: 5}), clock=clock
    )

    times = [p.timestamp for p in engine.result.data_points]
    assert times == pytest.approx([0.111, 0.211, 0.311, 0.411], abs=1e-12)
    steps = [later - earlier for earlier, later in zip(times, times[1:])]
    assert steps == pytest.approx([0.1, 0.1, 0.1], abs=1e-12)
    assert _nanoamperes(engine.result.data_points) == pytest.approx(
        _FOUR_MEANS_NA, rel=1e-12
    )


def test_the_count_starts_where_a_plain_run_has_its_first_point(
    qapp, clock
) -> None:
    packets = _burst(0.031, _TWENTY)

    plain, _, _, _, _ = _run(
        qapp, _one_channel(packets), _config(), clock=clock
    )
    first_plain = plain.result.data_points[0].timestamp
    clock.now = 0.0
    averaged, _, _, _, _ = _run(
        qapp, _one_channel(packets), _config({KEY: 5}), clock=clock
    )

    # t0 is the time the engine gives the run's first sample ...
    assert first_plain == pytest.approx(0.031, abs=1e-12)
    # ... and the first stored point lies four sample intervals after it,
    # at its block's last sample.
    assert averaged.result.data_points[0].timestamp == pytest.approx(
        first_plain + 4 * 0.02, abs=1e-12
    )


def test_fifty_samples_of_two_milliseconds_are_timed_in_steps_of_a_tenth(
    qapp, clock
) -> None:
    packets = _burst(0.004, [100000] * 150)

    engine, _, _, _, _ = _run(
        qapp,
        _one_channel(packets),
        _config({KEY: 50, "t_run": 0.3}),
        clock=clock,
    )

    # 0.004 + 49 * 0.002, then 0.1 s more for each point.
    assert [p.timestamp for p in engine.result.data_points] == pytest.approx(
        [0.102, 0.202, 0.302], abs=1e-12
    )


# ---------------------------------------------------------------------------
# Overload, status and range of the samples stay on the point
# ---------------------------------------------------------------------------


def test_one_late_sample_marks_its_point_and_no_other(qapp) -> None:
    packets = [_packet(pa) for pa in _TWENTY]
    packets[7] = _packet(_TWENTY[7], ",11,202")  # timing not met

    engine, _, _, _, _ = _run(
        qapp, _one_channel(packets), _config({KEY: 5})
    )

    points = engine.result.data_points
    assert [p.current_status for p in points] == [0, 1, 0, 0]
    assert [p.current_range for p in points] == [2, 2, 2, 2]
    assert [p.overload for p in points] == [False] * 4


def test_status_bits_of_a_block_are_combined(qapp) -> None:
    packets = [_packet(pa) for pa in _TWENTY]
    packets[10] = _packet(_TWENTY[10], ",11,202")  # timing not met
    packets[12] = _packet(_TWENTY[12], ",18,202")  # overload warning
    packets[14] = _packet(_TWENTY[14], ",14,202")  # underload

    engine, _, _, _, _ = _run(
        qapp, _one_channel(packets), _config({KEY: 5})
    )

    assert [p.current_status for p in engine.result.data_points] == [
        0, 0, 1 | 8 | 4, 0,
    ]


def test_one_overloaded_sample_marks_its_point_overloaded(qapp) -> None:
    packets = [_packet(pa) for pa in _TWENTY]
    packets[0] = _packet(_TWENTY[0], ",12,202")  # overload

    engine, _, _, _, _ = _run(
        qapp, _one_channel(packets), _config({KEY: 5})
    )

    points = engine.result.data_points
    assert [p.overload for p in points] == [True, False, False, False]
    assert [p.current_status for p in points] == [2, 0, 0, 0]
    # The mean is still the mean of all five samples.
    assert _nanoamperes(points)[0] == pytest.approx(102.0, rel=1e-12)


def test_a_block_over_a_range_switch_has_no_single_range(qapp) -> None:
    packets = [_packet(pa) for pa in _TWENTY]
    # The instrument moves from range 2 to range 3 inside the second
    # block and stays there.
    for index in range(8, 20):
        packets[index] = _packet(_TWENTY[index], ",10,203")

    engine, _, _, _, _ = _run(
        qapp, _one_channel(packets), _config({KEY: 5})
    )

    assert [p.current_range for p in engine.result.data_points] == [
        2, None, 3, 3,
    ]
    assert [p.current_status for p in engine.result.data_points] == [0] * 4


def test_samples_without_metadata_give_points_without_it(qapp) -> None:
    lines = _one_channel([_packet(pa, "") for pa in _TWENTY])

    engine, _, _, _, _ = _run(qapp, lines, _config({KEY: 5}))

    points = engine.result.data_points
    assert [p.current_range for p in points] == [None] * 4
    assert [p.current_status for p in points] == [None] * 4
    assert _nanoamperes(points) == pytest.approx(_FOUR_MEANS_NA, rel=1e-12)


# ---------------------------------------------------------------------------
# Samples that do not fill a block are dropped
# ---------------------------------------------------------------------------


def test_leftover_samples_at_the_end_of_a_run_are_dropped(
    qapp, caplog
) -> None:
    # Thirteen samples: two blocks of five, and three that fill none.
    lines = _one_channel([_packet(pa) for pa in _TWENTY[:13]])

    with caplog.at_level(logging.INFO, logger=measurement_engine.__name__):
        engine, _, emitted, _, _ = _run(qapp, lines, _config({KEY: 5}))

    points = engine.result.data_points
    assert _nanoamperes(points) == pytest.approx([102.0, 205.0], rel=1e-12)
    assert emitted == points
    dropped = [
        r.getMessage() for r in caplog.records if "dropped" in r.getMessage()
    ]
    assert dropped == [
        "Channel 3: dropped 3 sample(s) that did not fill a block of 5 "
        "(samples_per_point)."
    ]


def test_fewer_samples_than_one_block_store_nothing(qapp) -> None:
    lines = _one_channel([_packet(pa) for pa in _TWENTY[:4]])

    engine, _, emitted, _, _ = _run(qapp, lines, _config({KEY: 5}))

    assert engine.result.data_points == []
    assert emitted == []


def test_a_full_run_drops_nothing_and_logs_nothing(qapp, caplog) -> None:
    lines = _one_channel([_packet(pa) for pa in _TWENTY])

    with caplog.at_level(logging.INFO, logger=measurement_engine.__name__):
        engine, _, _, _, _ = _run(qapp, lines, _config({KEY: 5}))

    assert not [r for r in caplog.records if "dropped" in r.getMessage()]
    # Zero is a statement too: nothing was left out.
    assert engine.result.samples_left_out == {3: 0}
    assert engine.result.left_out_note == ""


# ---------------------------------------------------------------------------
# How many were dropped is kept, saved and reported
# ---------------------------------------------------------------------------


def _left_out_line(path: str) -> list[str]:
    with open(path, encoding="utf-8") as handle:
        return [ln.strip() for ln in handle if ln.startswith("# Samples left")]


def test_the_result_counts_the_dropped_samples_per_channel(qapp) -> None:
    # Channel 1 ends after 13 samples (3 left over), channel 3 after 9 (4).
    lines = ["e", "M0007", *[_packet(pa) for pa in _TWENTY[:13]], "*"]
    lines += ["M0007", *[_packet(pa) for pa in _TWENTY[:9]], "*", "+"]

    engine, _, _, _, _ = _run(qapp, lines, _config({KEY: 5}, channels=(1, 3)))

    assert engine.result.samples_left_out == {1: 3, 3: 4}
    assert engine.result.left_out_note == (
        "7 sample(s) left out: they did not fill a point of 5 samples"
    )


def test_stopping_and_pausing_count_too(qapp, clock) -> None:
    lines = _one_channel([_packet(pa) for pa in _TWENTY])

    stopped, _, _, _, _ = _run(
        qapp, lines, _config({KEY: 5}), abort_after=14
    )
    paused, _, _, _, _ = _run(
        qapp, lines, _config({KEY: 5}), clock=clock, pause=(9, 3.0)
    )

    assert stopped.result.samples_left_out == {3: 2}
    # Two before the pause and three at the end.
    assert paused.result.samples_left_out == {3: 5}


def test_a_plain_run_keeps_and_saves_no_count(qapp, tmp_path) -> None:
    lines = _one_channel([_packet(pa) for pa in _TWENTY[:13]])

    engine, _, _, _, _ = _run(qapp, lines, _config())

    assert engine.result.samples_left_out == {}
    (path,) = CSVExporter().export_csv(engine.result, str(tmp_path))
    assert _left_out_line(path) == []
    session = PsSessionExporter().export_pssession(
        engine.result, str(tmp_path / "ca.pssession")
    )
    assert "SamplesLeftOut" not in _session(session)


@pytest.mark.parametrize(("samples", "left_out"), [(13, 3), (15, 0), (4, 4)])
def test_the_saved_files_say_how_many_were_left_out(
    qapp, tmp_path, samples, left_out
) -> None:
    lines = _one_channel([_packet(pa) for pa in _TWENTY[:samples]])

    engine, _, _, _, dirs = _run(
        qapp, lines, _config({KEY: 5}, auto_save_dir=str(tmp_path / "auto"))
    )
    exported = CSVExporter().export_csv(engine.result, str(tmp_path / "out"))
    session = PsSessionExporter().export_pssession(
        engine.result, str(tmp_path / "out" / "ca.pssession")
    )

    # The session file names every channel, also one that stored no point
    # and so has no curve and no CSV file.
    assert _session(session)["SamplesLeftOut"] == {"3": left_out}
    if samples < 5:
        assert exported == [] and dirs == []
        return
    expected = (
        f"# Samples left out: {left_out} (measured, but they did not fill a "
        "stored point; see samples_per_point)"
    )
    assert _left_out_line(exported[0]) == [expected]
    assert _left_out_line(os.path.join(dirs[0], "ch03.csv")) == [expected]


def test_an_auto_saved_file_counts_every_round(qapp, clock, tmp_path) -> None:
    """The header is written after round 1 and is right after round 2."""
    lines = ["e", "M0007", *[_packet(pa) for pa in _TWENTY[:7]], "*", "+"]
    lines += ["e", "M0007", *[_packet(pa) for pa in _TWENTY[:9]], "*"]
    lines += [(100.0, "+")]

    engine, _, _, _, dirs = _run(
        qapp,
        lines,
        _config(
            {KEY: 5, "t_run": 60.0},
            continuous=True,
            auto_save_dir=str(tmp_path),
        ),
        clock=clock,
    )

    assert engine.result.samples_left_out == {3: 2 + 4}
    path = os.path.join(dirs[0], "ch03.csv")
    (line,) = _left_out_line(path)
    assert line.startswith("# Samples left out: 6 ")
    _, header, rows = _csv(path)
    assert header[0] == "timestamp" and len(rows) == 2
    assert os.listdir(dirs[0]) == ["ch03.csv"]  # no temporary file is left


def _run_into_an_error(qapp, monkeypatch, how, lines, config, clock=None):
    """Run ``lines``, then fail; return ``(engine, errors, folders)``."""
    if how == "device":
        lines = [*lines, "!4004"]
    engine = MeasurementEngine()
    connection = _ScriptedConnection(lines, clock=clock, engine=engine)
    read = connection.read_response

    def read_response(timeout=None) -> str:
        if not connection._lines:  # noqa: SLF001
            raise {"read": PicoConnectionError, "other": RuntimeError}[how](
                "gone"
            )
        return read(timeout)

    monkeypatch.setattr(connection, "read_response", read_response)
    errors: list[str] = []
    order: list[str] = []
    engine.measurement_error.connect(errors.append)
    engine.measurement_error.connect(lambda _message: order.append("error"))
    dirs: list[str] = []
    engine.auto_save_completed.connect(dirs.append)
    engine.auto_save_completed.connect(lambda _dir: order.append("saved"))
    monkeypatch.setattr(connection, "abort", lambda: order.append("cell off"))
    engine._connection = connection  # noqa: SLF001
    engine._config = config  # noqa: SLF001
    engine.run()  # as the thread does, on this thread
    assert order == ["cell off", "saved", "error"]
    return engine, errors, dirs


@pytest.mark.parametrize(
    ("how", "message"),
    [
        ("device", "Device error: !4004"),
        ("read", "Serial read error: gone"),
        ("other", "Unexpected error: gone"),
    ],
)
def test_an_error_leaves_whole_auto_saved_files(
    qapp, tmp_path, monkeypatch, how, message
) -> None:
    """Channel 1 is complete; the error comes in the middle of channel 3."""
    lines = ["e", "M0007", *[_packet(pa) for pa in _TWENTY[:5]], "*"]
    lines += ["M0007", *[_packet(pa) for pa in _TWENTY[5:15]]]

    engine, errors, dirs = _run_into_an_error(
        qapp,
        monkeypatch,
        how,
        lines,
        _config({KEY: 5}, channels=(1, 3), auto_save_dir=str(tmp_path)),
    )

    assert errors == [message]
    assert engine._writer is None  # noqa: SLF001
    assert sorted(os.listdir(dirs[0])) == ["ch01.csv", "ch03.csv"]
    for name, means in (("ch01.csv", [102.0]), ("ch03.csv", [205.0, 298.0])):
        _, header, rows = _csv(os.path.join(dirs[0], name))
        column = header.index("current")
        assert [float(row[column]) * 1e9 for row in rows] == pytest.approx(
            means
        )


@pytest.mark.parametrize("how", ["device", "read"])
def test_an_error_leaves_the_final_counts_in_the_auto_saved_file(
    qapp, clock, tmp_path, monkeypatch, how
) -> None:
    """Two left over in round 1, and three waiting when round 2 fails."""
    lines = ["e", "M0007", *[_packet(pa) for pa in _TWENTY[:7]], "*", "+"]
    lines += ["e", "M0007", *[_packet(pa) for pa in _TWENTY[:8]]]

    engine, _, dirs = _run_into_an_error(
        qapp,
        monkeypatch,
        how,
        lines,
        _config(
            {KEY: 5, "t_run": 60.0},
            continuous=True,
            auto_save_dir=str(tmp_path),
        ),
        clock=clock,
    )

    assert engine.result.samples_left_out == {3: 2 + 3}
    path = os.path.join(dirs[0], "ch03.csv")
    (line,) = _left_out_line(path)
    assert line.startswith("# Samples left out: 5 ")
    _, _, rows = _csv(path)
    assert len(rows) == 2


def test_the_agents_result_says_how_many_were_left_out(qapp) -> None:
    config = _config({KEY: 5})
    lines = _one_channel([_packet(pa) for pa in _TWENTY[:13]])
    short, _, _, _, _ = _run(qapp, lines, config)
    full, _, _, _, _ = _run(
        qapp, _one_channel([_packet(pa) for pa in _TWENTY]), config
    )

    summary = EngineAdapter._summarize(short.result, config)  # noqa: SLF001
    assert summary["samples_left_out"] == {"3": 3}
    assert summary["samples_left_out_note"].startswith("3 sample(s) left out")
    json.dumps(summary)
    summary = EngineAdapter._summarize(full.result, config)  # noqa: SLF001
    assert summary["samples_left_out"] == {"3": 0}
    assert "samples_left_out_note" not in summary


def test_an_aborted_run_keeps_its_full_blocks_only(qapp, caplog) -> None:
    lines = _one_channel([_packet(pa) for pa in _TWENTY])

    # "e", "M0007" and twelve samples were read when Abort was pressed.
    with caplog.at_level(logging.INFO, logger=measurement_engine.__name__):
        engine, _, emitted, errors, _ = _run(
            qapp, lines, _config({KEY: 5}), abort_after=14
        )

    assert errors == ["Measurement aborted by user."]
    points = engine.result.data_points
    assert _nanoamperes(points) == pytest.approx([102.0, 205.0], rel=1e-12)
    assert emitted == points
    dropped = [
        r.getMessage() for r in caplog.records if "dropped" in r.getMessage()
    ]
    assert len(dropped) == 1 and "dropped 2 sample(s)" in dropped[0]


def test_a_run_that_ends_without_markers_drops_its_leftovers(qapp) -> None:
    """The instrument goes quiet: no '*' and no '+' (the idle fallback)."""
    lines = ["e", "M0007", *[_packet(pa) for pa in _TWENTY[:7]]]

    engine, _, _, _, _ = _run(qapp, lines, _config({KEY: 5}))

    assert _nanoamperes(engine.result.data_points) == pytest.approx(
        [102.0], rel=1e-12
    )


def test_a_device_error_stores_no_short_block(qapp) -> None:
    lines = ["e", "M0007", *[_packet(pa) for pa in _TWENTY[:7]], "!0004"]
    engine = MeasurementEngine()
    connection = _ScriptedConnection(lines)
    errors: list[str] = []
    engine.measurement_error.connect(errors.append)
    engine._connection = connection  # noqa: SLF001
    engine._config = _config({KEY: 5})  # noqa: SLF001

    engine._run_measurement()  # noqa: SLF001

    assert len(errors) == 1 and errors[0].startswith("Device error")
    assert _nanoamperes(engine.result.data_points) == pytest.approx(
        [102.0], rel=1e-12
    )


def test_halt_and_resume_start_a_new_block_and_show_the_pause(
    qapp, clock, caplog
) -> None:
    """A mean never holds samples from both sides of a pause."""
    packets = _burst(0.031, _TWENTY)
    # Halt after "e", "M0007" and seven samples; Resume three seconds on.
    pause = (9, 3.0)

    with caplog.at_level(logging.INFO, logger=measurement_engine.__name__):
        engine, connection, _, _, _ = _run(
            qapp,
            _one_channel(packets),
            _config({KEY: 5}),
            clock=clock,
            pause=pause,
        )
    clock.now = 0.0
    plain, _, _, _, _ = _run(
        qapp, _one_channel(packets), _config(), clock=clock, pause=pause
    )

    assert connection.commands == ["halt", "resume"]
    points = engine.result.data_points
    # Samples 1 to 5; then 8 to 12 and 13 to 17 (243 and 334 nA by hand).
    # Samples 6 and 7, from before the pause, and 18 to 20 fill no block.
    assert _nanoamperes(points) == pytest.approx(
        [102.0, 243.0, 334.0], rel=1e-12
    )
    dropped = [
        r.getMessage() for r in caplog.records if "dropped" in r.getMessage()
    ]
    assert len(dropped) == 2
    assert "dropped 2 sample(s)" in dropped[0]
    assert "dropped 3 sample(s)" in dropped[1]
    # The count of time starts again at the first sample after the
    # pause, which a plain run stores at 3.031 s.
    assert plain.result.data_points[7].timestamp == pytest.approx(3.031)
    assert [p.timestamp for p in points] == pytest.approx(
        [0.111, 3.031 + 0.08, 3.031 + 0.18], abs=1e-12
    )


# ---------------------------------------------------------------------------
# Channels and rounds start with an empty block
# ---------------------------------------------------------------------------


def test_a_new_channel_starts_a_new_block_and_a_new_count(
    qapp, clock
) -> None:
    # Channel 1 is cut short after twelve samples: two points, and two
    # samples that must not go into channel 3's first point.
    first = _burst(0.05, _TWENTY[:12])
    second = _burst(0.25, _TWENTY[10:20])
    lines = ["e", "M0007", *first, "*", "M0007", *second, "*", "+"]

    engine, _, _, _, _ = _run(
        qapp, lines, _config({KEY: 5}, channels=(1, 3)), clock=clock
    )

    one = [p for p in engine.result.data_points if p.channel == 1]
    three = [p for p in engine.result.data_points if p.channel == 3]
    assert len(engine.result.data_points) == 4
    assert _nanoamperes(one) == pytest.approx([102.0, 205.0], rel=1e-12)
    # Channel 3 has its own samples only: 298 and 400 nA.
    assert _nanoamperes(three) == pytest.approx([298.0, 400.0], rel=1e-12)
    # Each channel counts from its own first sample: 0.05 s into channel
    # 1's run, 0.25 s into channel 3's.
    assert [p.timestamp for p in one] == pytest.approx(
        [0.05 + 0.08, 0.05 + 0.18], abs=1e-12
    )
    assert [p.timestamp for p in three] == pytest.approx(
        [0.25 + 0.08, 0.25 + 0.18], abs=1e-12
    )


def test_a_new_round_starts_a_new_block_and_a_new_count(qapp, clock) -> None:
    """Continuous mode sends the script again for every round."""
    # Round 1: seven samples (one point, two left over). Round 2: five.
    first = _burst(0.05, _TWENTY[:7])
    second = _burst(0.05, _TWENTY[15:20])
    lines = ["e", "M0007", *first, "*", "+"]
    # The second round ends after the run time of the request (60 s).
    lines += ["e", "M0007", *second, "*", (100.0, "+")]

    engine, connection, _, _, _ = _run(
        qapp,
        lines,
        _config({KEY: 5, "t_run": 60.0}, continuous=True),
        clock=clock,
    )

    assert len(connection.scripts) == 2
    points = engine.result.data_points
    # 102 nA from round 1; round 2's point is the mean of its own five
    # samples (400 nA), without the two left over from round 1.
    assert _nanoamperes(points) == pytest.approx([102.0, 400.0], rel=1e-12)
    # Continuous runs count time from the start of the measurement. The
    # engine waits 0.5 s between rounds, so round 2's first sample came
    # at 0.05 + 0.5 + 0.05 s.
    assert [p.timestamp for p in points] == pytest.approx(
        [0.05 + 0.08, 0.6 + 0.08], abs=1e-12
    )


# ---------------------------------------------------------------------------
# What is saved and reported
# ---------------------------------------------------------------------------


def _csv(path: str) -> tuple[list[str], list[str], list[list[str]]]:
    """Return (comment lines, header row, data rows)."""
    with open(path, newline="", encoding="utf-8") as handle:
        rows = list(csv.reader(handle))
    comments = [",".join(r) for r in rows if r and r[0].startswith("#")]
    data = [r for r in rows if not (r and r[0].startswith("#"))]
    return comments, data[0], data[1:]


def _parameters_line(path: str) -> str:
    comments, _, _ = _csv(path)
    (line,) = [c for c in comments if c.startswith("# Parameters:")]
    return line


def _session(path: str) -> dict:
    with open(path, "rb") as handle:
        text = handle.read().decode("utf-16").replace("\ufeff", "")
    return json.loads(text)


def _averaged_and_plain(qapp, **kwargs):
    lines = _one_channel([_packet(pa) for pa in _TWENTY])
    averaged, _, _, _, averaged_dirs = _run(
        qapp, lines, _config({KEY: 5}, **kwargs.get("averaged", {}))
    )
    plain, _, _, _, plain_dirs = _run(
        qapp, lines, _config(**kwargs.get("plain", {}))
    )
    return averaged, plain, averaged_dirs, plain_dirs


def test_exported_csv_has_the_stored_points_and_names_the_setting(
    qapp, tmp_path
) -> None:
    averaged, plain, _, _ = _averaged_and_plain(qapp)

    (path,) = CSVExporter().export_csv(averaged.result, str(tmp_path / "avg"))
    (plain_path,) = CSVExporter().export_csv(
        plain.result, str(tmp_path / "plain")
    )

    _, header, rows = _csv(path)
    assert len(rows) == 4
    current = header.index("current")
    assert [float(row[current]) * 1e9 for row in rows] == pytest.approx(
        _FOUR_MEANS_NA, rel=1e-9
    )
    assert len(_csv(plain_path)[2]) == 20
    assert "samples_per_point=5" in _parameters_line(path).split(", ")
    assert "t_interval=0.1" in _parameters_line(path).split(", ")
    assert KEY not in _parameters_line(plain_path)
    # The setting is one more entry on the parameters line, nothing else.
    assert _parameters_line(path) == (
        _parameters_line(plain_path) + ", samples_per_point=5"
    )


def test_auto_saved_csv_has_the_stored_points_and_names_the_setting(
    qapp, tmp_path
) -> None:
    _, _, averaged_dirs, plain_dirs = _averaged_and_plain(
        qapp,
        averaged={"auto_save_dir": str(tmp_path / "avg")},
        plain={"auto_save_dir": str(tmp_path / "plain")},
    )

    path = os.path.join(averaged_dirs[0], "ch03.csv")
    plain_path = os.path.join(plain_dirs[0], "ch03.csv")
    _, header, rows = _csv(path)
    assert len(rows) == 4
    current = header.index("current")
    assert [float(row[current]) * 1e9 for row in rows] == pytest.approx(
        _FOUR_MEANS_NA, rel=1e-9
    )
    assert len(_csv(plain_path)[2]) == 20
    assert "samples_per_point=5" in _parameters_line(path).split(", ")
    assert KEY not in _parameters_line(plain_path)


def test_session_method_block_names_the_setting_and_keeps_t_interval(
    qapp, tmp_path
) -> None:
    averaged, plain, _, _ = _averaged_and_plain(qapp)

    path = PsSessionExporter().export_pssession(
        averaged.result, str(tmp_path / "avg.pssession")
    )
    plain_path = PsSessionExporter().export_pssession(
        plain.result, str(tmp_path / "plain.pssession")
    )

    block = _session(path)["MethodForMeasurement"].split("\r\n")
    plain_block = _session(plain_path)["MethodForMeasurement"].split("\r\n")
    assert not [line for line in plain_block if "SAMPLES" in line]
    # The application's own key, written like its other settings. It is
    # not a key PSTrace reads.
    assert "SAMPLES_PER_POINT=5" in block
    # The interval of the method is the spacing of the stored points,
    # not the instrument's sample interval.
    assert "T_INTERVAL=1.0000000E-01" in block
    for key in ("E=", "T_RUN=", "T_INTERVAL=", "TECHNIQUE=7"):
        assert [line for line in block if line.startswith(key)] == [
            line for line in plain_block if line.startswith(key)
        ]
    # Apart from the header's time stamp, the block gained one line.
    assert [
        line for line in block[2:] if not line.startswith("SAMPLES")
    ] == plain_block[2:]


def test_session_curve_holds_the_stored_points(qapp, tmp_path, clock) -> None:
    packets = _burst(0.031, _TWENTY)
    engine, _, _, _, _ = _run(
        qapp, _one_channel(packets), _config({KEY: 5}), clock=clock
    )

    path = PsSessionExporter().export_pssession(
        engine.result, str(tmp_path / "avg.pssession")
    )

    (measurement,) = _session(path)["Measurements"]
    (curve,) = measurement["Curves"]
    readings = curve["YAxisDataArray"]["DataValues"]
    assert [r["V"] for r in readings] == pytest.approx(
        [0.102, 0.205, 0.298, 0.400], rel=1e-9  # microamperes
    )
    # The file counts time from its first point: the stored points are
    # 0.1 s apart there too.
    times = [r["V"] for r in curve["XAxisDataArray"]["DataValues"]]
    assert times == pytest.approx([0.0, 0.1, 0.2, 0.3], abs=1e-9)
    assert curve["CurrentRangeIds"] == [2, 2, 2, 2]
    assert curve["CurrentStatusBits"] == [0, 0, 0, 0]


def test_agent_summary_counts_the_stored_points(qapp) -> None:
    packets = [_packet(pa) for pa in _TWENTY]
    packets[7] = _packet(_TWENTY[7], ",11,202")  # timing not met
    config = _config({KEY: 5})
    engine, _, _, _, _ = _run(qapp, _one_channel(packets), config)

    summary = EngineAdapter._summarize(  # noqa: SLF001
        engine.result, config
    )

    assert summary["params"][KEY] == 5
    assert summary["params"]["t_interval"] == 0.1
    assert summary["num_points"] == 4
    assert summary["points_per_channel"] == {"3": 4}
    # One of the four stored points holds the late sample.
    status = summary["range_status"]["3"]
    assert status["status_counts"]["timing_not_met"] == 1
    json.dumps(summary)  # the tools send it as JSON


# ---------------------------------------------------------------------------
# Together with the acquisition fraction
# ---------------------------------------------------------------------------


def test_it_runs_together_with_the_acquisition_fraction(qapp) -> None:
    lines = _one_channel([_packet(pa) for pa in _TWENTY])

    engine, connection, _, _, _ = _run(
        qapp, lines, _config({KEY: 5, "acquisition_frac": 0.373})
    )

    (script,) = connection.scripts
    assert script.index("set_acquisition_frac 373m") == (
        script.index("set_pgstat_mode 2") + 1
    )
    assert "meas_loop_ca p c 250m 20m 400m" in script
    assert _nanoamperes(engine.result.data_points) == pytest.approx(
        _FOUR_MEANS_NA, rel=1e-12
    )
    assert engine.result.params["acquisition_frac"] == 0.373
    assert engine.result.params[KEY] == 5


# ---------------------------------------------------------------------------
# 500 samples a second through the real connection and engine thread
# ---------------------------------------------------------------------------


def test_one_second_at_500_samples_a_second_gives_ten_points(qapp) -> None:
    """0.1 s points, 50 samples each, read from a simulated instrument.

    The instrument takes a sample every 0.002 s (``t_interval / 50``) and
    sends sample ``i`` as 100 nA + i pA. The read must keep up (no sample
    late) and store ten points, each the mean of its fifty samples.
    """
    n_samples = 500
    port = FakePicoPort(0.002, n_samples)
    connection = PicoConnection("SIMULATED")
    connection._serial = port  # noqa: SLF001 - in place of the COM port
    connection.firmware_version = "espico1601"
    connection.serial_number = "SIMULATED"
    engine = MeasurementEngine()
    loop = QEventLoop()
    errors: list[str] = []
    emitted: list = []
    engine.data_point_ready.connect(emitted.append)
    engine.measurement_finished.connect(lambda _result: loop.quit())
    engine.measurement_error.connect(
        lambda message: (errors.append(message), loop.quit())
    )
    watchdog = QTimer()
    watchdog.setSingleShot(True)
    watchdog.timeout.connect(engine.abort)
    watchdog.start(30000)
    config = _config({KEY: 50, "t_run": 1.0}, channels=(5,))

    try:
        engine.start_measurement(connection, config)
        loop.exec()
        assert engine.wait(15000), "the engine thread did not end"
    finally:
        watchdog.stop()
        qapp.processEvents()

    assert errors == []
    assert port.late_points == []
    assert port.points_sent == n_samples
    points = engine.result.data_points
    assert len(points) == 10
    assert len(emitted) == 10
    # Block k holds samples 50 k to 50 k + 49: 100 nA + (50 k + 24.5) pA.
    assert _nanoamperes(points) == pytest.approx(
        [100.0 + (50 * k + 24.5) / 1000 for k in range(10)], rel=1e-12
    )
    times = [p.timestamp for p in points]
    steps = [later - earlier for earlier, later in zip(times, times[1:])]
    assert steps == pytest.approx([0.1] * 9, abs=1e-9)
    assert {p.current_range for p in points} == {2}
    assert {p.current_status for p in points} == {0}
    assert {p.channel for p in points} == {5}
