"""A CA run with ``acquisition_frac``: what is sent, and what is saved.

The engine is fed the lines an instrument would send, as in
``test_ca_range_and_status.py``. The test reads the script the engine sent
to the connection, and then every place that keeps the settings of a run:
the result, both CSV writers, the ``.pssession`` method block and the
summary the agent tools return. A run without the parameter must leave no
trace of it anywhere.

The instrument is simulated. Whether the fraction changes the mains pickup
of a real read is not tested here.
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


# Applied potential 0.25 V, as the instrument sends it (250000 uV).
_E = f"da{2**27 + 250000:07X}u"

# Currents in pA; the second point carries the "timing not met" status.
_ROWS = [(150000, ",10,202"), (149000, ",11,202"), (148000, ",10,202")]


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


def _stream() -> list[str]:
    lines = ["e", "M0007"]
    lines += [
        f"P{_E};ba{2**27 + pa:07X}p{meta}" for pa, meta in _ROWS
    ]
    lines += ["*", "+"]
    return lines


def _run(qapp, params=None, auto_save_dir=None):
    config = TechniqueConfig(
        technique="ca",
        params={
            "e_dc": 0.25,
            "t_run": 0.3,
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
    connection = _ScriptedConnection(_stream())
    finished: list = []
    auto_dirs: list[str] = []
    engine.measurement_finished.connect(finished.append)
    engine.auto_save_completed.connect(auto_dirs.append)
    engine._connection = connection  # noqa: SLF001 - run without the thread
    engine._config = config  # noqa: SLF001
    engine._run_measurement()  # noqa: SLF001
    assert len(finished) == 1, "the run did not finish"
    return finished[0], config, connection, auto_dirs


def _comments(path: str) -> list[str]:
    with open(path, newline="", encoding="utf-8") as handle:
        rows = list(csv.reader(handle))
    return [",".join(r) for r in rows if r and r[0].startswith("#")]


def _parameters_line(path: str) -> str:
    (line,) = [c for c in _comments(path) if c.startswith("# Parameters:")]
    return line


def _method_block(path: str) -> list[str]:
    with open(path, "rb") as handle:
        text = handle.read().decode("utf-16").replace("\ufeff", "")
    session = json.loads(text)
    return session["MethodForMeasurement"].split("\r\n")


def test_the_engine_sends_the_line_after_the_mode(qapp) -> None:
    _, _, plain, _ = _run(qapp)
    _, _, with_frac, _ = _run(qapp, params={"acquisition_frac": 0.3333})

    (plain_script,) = plain.scripts
    (frac_script,) = with_frac.scripts
    line = "set_acquisition_frac 333300u"
    assert not [text for text in plain_script if "acquisition" in text]
    assert frac_script.count(line) == 1
    assert frac_script.index(line) == frac_script.index("set_pgstat_mode 2") + 1
    assert [text for text in frac_script if text != line] == plain_script


def test_the_result_keeps_the_value_that_was_sent(qapp) -> None:
    plain, _, _, _ = _run(qapp)
    third, _, connection, _ = _run(qapp, params={"acquisition_frac": 1 / 3})

    assert "acquisition_frac" not in plain.params
    # One third is written as 333333u, and that value is the one kept.
    assert third.params["acquisition_frac"] == 0.333333
    assert "set_acquisition_frac 333333u" in connection.scripts[0]


def test_exported_csv_names_the_fraction_only_when_set(qapp, tmp_path) -> None:
    plain, _, _, _ = _run(qapp)
    with_frac, _, _, _ = _run(qapp, params={"acquisition_frac": 0.3333})

    (plain_path,) = CSVExporter().export_csv(plain, str(tmp_path / "plain"))
    (frac_path,) = CSVExporter().export_csv(with_frac, str(tmp_path / "frac"))

    assert "acquisition_frac" not in _parameters_line(plain_path)
    assert "acquisition_frac=0.3333" in _parameters_line(frac_path).split(", ")
    # The setting is one more entry on the parameters line, nothing else.
    assert _parameters_line(frac_path) == (
        _parameters_line(plain_path) + ", acquisition_frac=0.3333"
    )


def test_auto_saved_csv_names_the_fraction_only_when_set(qapp, tmp_path) -> None:
    _, _, _, plain_dirs = _run(qapp, auto_save_dir=str(tmp_path / "plain"))
    _, _, _, frac_dirs = _run(
        qapp,
        params={"acquisition_frac": 0.1667},
        auto_save_dir=str(tmp_path / "frac"),
    )

    plain_line = _parameters_line(os.path.join(plain_dirs[0], "ch03.csv"))
    frac_line = _parameters_line(os.path.join(frac_dirs[0], "ch03.csv"))
    assert "acquisition_frac" not in plain_line
    assert "acquisition_frac=0.1667" in frac_line.split(", ")


def test_session_method_block_names_the_fraction_only_when_set(
    qapp, tmp_path
) -> None:
    plain, _, _, _ = _run(qapp)
    with_frac, _, _, _ = _run(qapp, params={"acquisition_frac": 0.3333})

    plain_path = PsSessionExporter().export_pssession(
        plain, str(tmp_path / "plain.pssession")
    )
    frac_path = PsSessionExporter().export_pssession(
        with_frac, str(tmp_path / "frac.pssession")
    )

    plain_block = _method_block(plain_path)
    frac_block = _method_block(frac_path)
    assert not [line for line in plain_block if "ACQUISITION" in line]
    # The application's own key, written like its other settings (BW_HZ,
    # RANGE_MODE). It is not a key PSTrace reads.
    assert "ACQUISITION_FRAC=3.3330000E-01" in frac_block
    # The keys PSTrace does read are untouched.
    for key in ("E=", "T_RUN=", "T_INTERVAL=", "TECHNIQUE=7"):
        assert [line for line in frac_block if line.startswith(key)] == [
            line for line in plain_block if line.startswith(key)
        ]
    # Apart from the header's time stamp, the block gained one line.
    assert [
        line for line in frac_block[2:] if not line.startswith("ACQUISITION")
    ] == plain_block[2:]


def test_agent_summary_echoes_the_fraction_and_the_timing_status(qapp) -> None:
    plain, plain_config, _, _ = _run(qapp)
    with_frac, frac_config, _, _ = _run(
        qapp, params={"acquisition_frac": 0.3333}
    )

    plain_summary = EngineAdapter._summarize(  # noqa: SLF001
        plain, plain_config
    )
    summary = EngineAdapter._summarize(with_frac, frac_config)  # noqa: SLF001

    assert "acquisition_frac" not in plain_summary["params"]
    assert summary["params"]["acquisition_frac"] == 0.3333
    # The check the manual asks for after raising the fraction: the status
    # sent with each point shows a sample time that was missed.
    assert summary["range_status"]["3"]["status_counts"]["timing_not_met"] == 1
    json.dumps(summary)  # the tools send it as JSON
