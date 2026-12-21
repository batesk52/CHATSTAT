"""A CA read keeps the range and status of every point, end to end.

The engine is fed the lines an instrument would send for a chronoamperometry
hold whose current falls and whose range switches on the way. The test then
follows each point's range index and status bits through everything that
saves or reports the run: the data points, both CSV writers, the .pssession
file and the summary the agent tools return.

The stream is hand-made. The expected values below are written out by hand
too, not worked out with the code under test.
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
from src.engine.measurement_engine import MeasurementEngine  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication(sys.argv)
    yield app


def _current_field(picoamperes: int, metadata: str) -> str:
    """One ``ba`` field: a current in pA plus its metadata fields."""
    return f"ba{2**27 + picoamperes:07X}p{metadata}"


# Applied potential 0.25 V, as the instrument sends it (250000 uV).
_E = f"da{2**27 + 250000:07X}u"

# (current in pA, metadata as sent, range index, status bits)
_HOLD = [
    (150000, ",10,202", 2, 0),   # 150 nA on range 2 (3.91 uA), OK
    (120000, ",10,202", 2, 0),
    (97000, ",10,202", 2, 0),
    (94000, ",14,202", 2, 4),    # under 95.6 nA: underload on range 2
    (88000, ",10,201", 1, 0),    # the instrument moved to range 1
    (86000, ",10,201", 1, 0),
    (85000, ",11,201", 1, 1),    # timing not met
    (84000, ",18,200", 0, 8),    # range 0 (100 nA), overload warning
    (83000, ",12,200", 0, 2),    # overload
    (82000, ",15,200", 0, 5),    # timing not met + underload
]

_RANGES = [row[2] for row in _HOLD]
_STATUSES = [row[3] for row in _HOLD]


class _ScriptedConnection:
    """Stands in for the serial connection: replays a list of lines."""

    is_connected = True
    firmware_version = "espico1601"
    serial_number = "TESTUNIT"

    def __init__(self, lines: list[str]) -> None:
        self._lines = list(lines)
        self.scripts: list[list[str]] = []

    def send_script(self, lines, save_to=None) -> None:
        self.scripts.append(list(lines))

    def read_response(self, timeout=None) -> str:
        return self._lines.pop(0) if self._lines else ""

    def abort(self) -> None:  # pragma: no cover - not reached
        pass


def _stream(rows) -> list[str]:
    lines = ["e", "M0007"]
    lines += [f"P{_E};{_current_field(pa, meta)}" for pa, meta, _, _ in rows]
    lines += ["*", "+"]
    return lines


def _run(qapp, rows, params=None, auto_save_dir=None):
    config = TechniqueConfig(
        technique="ca",
        params={
            "e_dc": 0.25,
            "t_run": 1.0,
            "t_interval": 0.1,
            "cr": "2u",
            "bw_hz": 400,
            **(params or {}),
        },
        channels=[3],
        auto_save=(
            AutoSaveConfig(enabled=True, output_dir=auto_save_dir)
            if auto_save_dir
            else None
        ),
    )
    engine = MeasurementEngine()
    connection = _ScriptedConnection(_stream(rows))
    finished: list = []
    auto_dirs: list[str] = []
    engine.measurement_finished.connect(finished.append)
    engine.auto_save_completed.connect(auto_dirs.append)
    engine._connection = connection  # noqa: SLF001 - run without the thread
    engine._config = config  # noqa: SLF001
    engine._run_measurement()  # noqa: SLF001
    assert len(finished) == 1, "the run did not finish"
    return finished[0], config, connection, auto_dirs


def _csv(path: str) -> tuple[list[str], list[str], list[list[str]]]:
    """Return (comment lines, header row, data rows)."""
    with open(path, newline="", encoding="utf-8") as handle:
        rows = list(csv.reader(handle))
    comments = [",".join(r) for r in rows if r and r[0].startswith("#")]
    data = [r for r in rows if not (r and r[0].startswith("#"))]
    return comments, data[0], data[1:]


def _session(path: str) -> dict:
    with open(path, "rb") as handle:
        text = handle.read().decode("utf-16").replace("\ufeff", "")
    return json.loads(text)


def test_every_point_keeps_its_range_and_status(qapp) -> None:
    result, _, _, _ = _run(qapp, _HOLD)

    assert [dp.current_range for dp in result.data_points] == [
        2, 2, 2, 2, 1, 1, 1, 0, 0, 0,
    ]
    assert [dp.current_status for dp in result.data_points] == [
        0, 0, 0, 4, 0, 0, 1, 8, 2, 5,
    ]
    assert result.data_points[0].variables["current"] == pytest.approx(150e-9)
    assert result.data_points[0].variables["set_potential"] == pytest.approx(
        0.25
    )
    # The overload flag is still only the overload bit.
    assert [dp.overload for dp in result.data_points] == [
        False, False, False, False, False, False, False, False, True, False,
    ]


def test_exported_csv_has_range_and_status_columns(qapp, tmp_path) -> None:
    result, _, _, _ = _run(qapp, _HOLD)

    (path,) = CSVExporter().export_csv(result, str(tmp_path))
    comments, header, rows = _csv(path)

    assert header == [
        "timestamp", "current", "set_potential",
        "current_range", "current_status",
    ]
    assert [r[3] for r in rows] == [str(v) for v in _RANGES]
    assert [r[4] for r in rows] == [str(v) for v in _STATUSES]
    assert float(rows[4][1]) == pytest.approx(88e-9)
    legend = [c for c in comments if c.startswith("# Reading metadata:")]
    assert len(legend) == 1
    assert "4 underload" in legend[0] and "2 overload" in legend[0]


def _column(header: list[str], rows: list[list[str]], name: str) -> list[str]:
    return [row[header.index(name)] for row in rows]


def test_auto_saved_csv_carries_the_same_range_and_status(
    qapp, tmp_path
) -> None:
    """The crash-safety copy has the two columns, last, and the legend.

    The auto-saved file also has the technique's full column set (an empty
    ``potential`` column here), as before, so columns are read by name.
    """
    result, _, _, auto_dirs = _run(
        qapp, _HOLD, auto_save_dir=str(tmp_path / "auto")
    )
    (auto_dir,) = auto_dirs
    a_comments, a_header, a_rows = _csv(os.path.join(auto_dir, "ch03.csv"))

    (path,) = CSVExporter().export_csv(result, str(tmp_path / "manual"))
    m_comments, m_header, m_rows = _csv(path)

    assert a_header[-2:] == ["current_range", "current_status"]
    assert _column(a_header, a_rows, "current_range") == [
        "2", "2", "2", "2", "1", "1", "1", "0", "0", "0",
    ]
    assert _column(a_header, a_rows, "current_status") == [
        "0", "0", "0", "4", "0", "0", "1", "8", "2", "5",
    ]
    for name in ("current", "current_range", "current_status"):
        assert _column(a_header, a_rows, name) == _column(
            m_header, m_rows, name
        )
    assert [c for c in a_comments if "Reading metadata" in c] == [
        c for c in m_comments if "Reading metadata" in c
    ]


def test_pssession_carries_the_true_range_and_status(qapp, tmp_path) -> None:
    result, _, _, _ = _run(qapp, _HOLD)

    path = PsSessionExporter().export_pssession(
        result, str(tmp_path / "ca.pssession")
    )
    measurement = _session(path)["Measurements"][0]
    (curve,) = measurement["Curves"]

    # The instrument's own values, point by point.
    assert curve["CurrentRangeIds"] == _RANGES
    assert curve["CurrentStatusBits"] == _STATUSES

    # PSTrace's codes: range 2 (3.91 uA) is 10, range 1 (1.95 uA) is 9,
    # range 0 (100 nA) is 2; status OK 0, overload 1, underload 2,
    # overload warning 3 (timing not met alone has no code there).
    readings = curve["YAxisDataArray"]["DataValues"]
    assert [r["C"] for r in readings] == [10, 10, 10, 10, 9, 9, 9, 2, 2, 2]
    assert [r["S"] for r in readings] == [0, 0, 0, 2, 0, 0, 0, 3, 1, 2]
    assert readings[0]["V"] == pytest.approx(0.150)  # microamperes

    # The data set holds the same readings.
    current_arrays = [
        a for a in measurement["DataSet"]["Values"]
        if a["Type"] == "PalmSens.Data.DataArrayCurrents"
    ]
    (current_array,) = current_arrays
    assert current_array["DataValues"] == readings


def test_agent_result_reports_ranges_switches_and_status(qapp) -> None:
    """What the MCP ``run_ca`` tool returns for this hold."""
    result, config, _, _ = _run(qapp, _HOLD)

    summary = EngineAdapter._summarize(result, config)  # noqa: SLF001
    block = summary["range_status"]["3"]

    assert block["points"] == 10
    assert block["points_with_range"] == 10
    # [range index, consecutive points]: every point is accounted for.
    assert block["range_runs"] == [[2, 4], [1, 3], [0, 3]]
    assert block["status_runs"] == [
        [0, 3], [4, 1], [0, 2], [1, 1], [8, 1], [2, 1], [5, 1],
    ]
    assert [r["range_id"] for r in block["ranges_seen"]] == [0, 1, 2]
    assert [r["range"] for r in block["ranges_seen"]] == [
        "100 nA", "1.95 uA", "3.91 uA",
    ]
    assert block["ranges_seen"][2]["underload_below_a"] == pytest.approx(
        95.6e-9
    )

    assert block["range_switch_count"] == 2
    first, second = block["range_switches"]
    assert (first["index"], first["from_range_id"], first["to_range_id"]) == (
        4, 2, 1,
    )
    assert first["current_before_a"] == pytest.approx(94e-9)
    assert first["current_at_a"] == pytest.approx(88e-9)
    assert first["step_a"] == pytest.approx(-6e-9)
    assert (second["index"], second["from_range_id"]) == (7, 1)

    assert block["status_counts"] == {
        "ok": 5,
        "timing_not_met": 2,
        "overload": 1,
        "underload": 2,
        "overload_warning": 1,
    }
    assert "range_status_note" in summary
    json.dumps(summary)  # the tools send it as JSON


def test_fixed_range_request_reaches_the_instrument(qapp) -> None:
    """``range_mode`` changes one script line; the default sends the old one."""
    _, _, auto, _ = _run(qapp, _HOLD)
    _, _, fixed, _ = _run(qapp, _HOLD, params={"range_mode": "fixed"})

    (auto_script,) = auto.scripts
    (fixed_script,) = fixed.scripts
    assert "set_autoranging 100n 2u" in auto_script
    assert "set_autoranging 2u 2u" in fixed_script
    differing = [
        (a, f) for a, f in zip(auto_script, fixed_script) if a != f
    ]
    assert differing == [("set_autoranging 100n 2u", "set_autoranging 2u 2u")]
    assert len(auto_script) == len(fixed_script)


# ---------------------------------------------------------------------------
# Multiplexed CA with several samples averaged into one point per visit
# ---------------------------------------------------------------------------


def test_averaged_visit_combines_its_samples_metadata(qapp) -> None:
    """Two channels, two rounds, two samples per visit.

    A visit whose samples share a range keeps it; one that spans a range
    switch has no single range (None). Status bits of the samples add up.
    """
    visits = [
        # channel 1, round 1: both samples on range 2, one underloaded
        [(100000, ",10,202"), (90000, ",14,202")],
        # channel 2, round 1: range 3 on both
        [(300000, ",10,203"), (300000, ",10,203")],
        # channel 1, round 2: the range changes inside the visit
        [(90000, ",14,202"), (88000, ",10,201")],
        # channel 2, round 2: overload warning and timing not met
        [(300000, ",18,203"), (300000, ",11,203")],
    ]
    lines = ["e"]
    for samples in visits:
        lines.append("M0007")
        lines += [f"P{_E};{_current_field(pa, meta)}" for pa, meta in samples]
        lines.append("*")
    lines.append("+")

    config = TechniqueConfig(
        technique="ca_alt_mux",
        params={
            "e_dc": 0.25, "t_run": 0.2, "t_interval": 0.1, "cr": "8u",
            "samples_per_visit": 2,
        },
        channels=[1, 2],
    )
    engine = MeasurementEngine()
    finished: list = []
    engine.measurement_finished.connect(finished.append)
    engine._connection = _ScriptedConnection(lines)  # noqa: SLF001
    engine._config = config  # noqa: SLF001
    engine._run_measurement()  # noqa: SLF001
    (result,) = finished

    assert [dp.channel for dp in result.data_points] == [1, 2, 1, 2]
    assert [dp.current_range for dp in result.data_points] == [2, 3, None, 3]
    assert [dp.current_status for dp in result.data_points] == [4, 0, 4, 9]
    assert result.data_points[0].variables["current"] == pytest.approx(95e-9)


# ---------------------------------------------------------------------------
# An instrument that sends no metadata: everything stays as it was
# ---------------------------------------------------------------------------

_BARE = [(150000, "", None, None), (120000, "", None, None)]


def test_no_metadata_leaves_the_files_as_before(qapp, tmp_path) -> None:
    result, config, _, _ = _run(qapp, _BARE)

    assert [dp.current_range for dp in result.data_points] == [None, None]
    assert [dp.current_status for dp in result.data_points] == [None, None]

    (path,) = CSVExporter().export_csv(result, str(tmp_path))
    comments, header, rows = _csv(path)
    assert header == ["timestamp", "current", "set_potential"]
    assert all(len(r) == 3 for r in rows)
    assert not [c for c in comments if "Reading metadata" in c]

    session = _session(
        PsSessionExporter().export_pssession(
            result, str(tmp_path / "bare.pssession")
        )
    )
    (curve,) = session["Measurements"][0]["Curves"]
    assert "CurrentRangeIds" not in curve
    assert "CurrentStatusBits" not in curve
    assert [
        (r["C"], r["S"]) for r in curve["YAxisDataArray"]["DataValues"]
    ] == [(3, 0), (3, 0)]

    block = EngineAdapter._summarize(result, config)  # noqa: SLF001
    assert block["range_status"]["3"] == {
        "points": 2,
        "points_with_range": 0,
        "points_with_status": 0,
    }
    assert "sent none" in block["range_status_note"]
