"""A DPV through the real engine, from the script to the peak in the file.

The connection answers as the instrument does for ``meas_loop_dpv``
(technique number 1: ``M0001``), with a made-up peak on a flat current.
"""

from __future__ import annotations

import math
import os
import sys

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

PyQt6 = pytest.importorskip("PyQt6")

from PyQt6.QtWidgets import QApplication  # noqa: E402

from src.agent.engine_adapter import swv_quality  # noqa: E402
from src.agent.swv_analysis import build_swv_analysis_tools  # noqa: E402
from src.data.exporters import PsSessionExporter  # noqa: E402
from src.data.models import TechniqueConfig  # noqa: E402
from src.engine.measurement_engine import MeasurementEngine  # noqa: E402

_PARAMS = {
    "t_eq": 5.0, "e_begin": -0.2, "e_end": 0.35, "e_step": 0.005,
    "e_pulse": 0.05, "t_pulse": 0.05, "scan_rate": 0.04, "cr": "8u",
    "bw_hz": 400,
}
_PEAK_V, _PEAK_A, _FLAT_A = 0.055, 0.6e-6, 0.3e-6


@pytest.fixture(scope="module")
def qapp():
    yield QApplication.instance() or QApplication(sys.argv)


def _packet(volts: float, overload: bool = False) -> str:
    amps = _FLAT_A + _PEAK_A / math.cosh(19.46 * (volts - _PEAK_V)) ** 2
    e = 2**27 + round(volts * 1e6)
    i = 2**27 + round(amps * 1e12)
    return f"Pda{e:07X}u;ba{i:07X}p,1{2 if overload else 0},205"


class _Connection:
    is_connected = True
    firmware_version = "espico1601"
    serial_number = "TESTUNIT"
    port_name = "TEST"

    def __init__(self, overloads: int = 0) -> None:
        volts = [-0.2 + 0.005 * n for n in range(111)]
        self._lines = [
            "e", "M0001",
            *(_packet(v, 40 <= n < 40 + overloads) for n, v in enumerate(volts)),
            "*", "+",
        ]
        self.script: list[str] = []

    def send_script(self, lines, save_to=None) -> None:
        self.script = list(lines)

    def read_response(self, timeout=None) -> str:
        return self._lines.pop(0) if self._lines else ""

    def abort(self) -> None:
        pass


def _run(connection: _Connection) -> tuple[MeasurementEngine, list[str]]:
    engine = MeasurementEngine()
    engine._connection = connection  # noqa: SLF001
    engine._config = TechniqueConfig(  # noqa: SLF001
        technique="dpv", params=dict(_PARAMS), channels=[5], re_ce_channels=[5]
    )
    errors: list[str] = []
    engine.measurement_error.connect(errors.append)
    engine._run_measurement()  # noqa: SLF001
    return engine, errors


def test_every_point_is_kept_and_the_peak_is_read_from_the_file(
    qapp, tmp_path
) -> None:
    connection = _Connection()
    engine, errors = _run(connection)
    result = engine.result

    assert errors == []
    assert "meas_loop_dpv p c -200m 350m 5m 50m 50m 40m" in connection.script
    assert len(result.data_points) == 111
    assert {p.channel for p in result.data_points} == {5}

    path = tmp_path / "dpv.pssession"
    PsSessionExporter().export_pssession(result, str(path))
    ((_, analyze),) = build_swv_analysis_tools(figure_sink=None)
    peak = analyze({"path": str(path)})

    assert peak["verdict"] == "ok"
    assert peak["peak_potential_v"] == pytest.approx(_PEAK_V, abs=0.003)


@pytest.mark.parametrize(("overloads", "ok"), [(0, True), (5, False)])
def test_a_railed_peak_is_called_out(qapp, overloads: int, ok: bool) -> None:
    engine, _ = _run(_Connection(overloads))
    quality = swv_quality(engine.result, [5], "8u")

    assert quality["quality_ok"] is ok
    if ok:
        assert quality["note"].startswith("DPV acquisition looks clean")
    else:
        assert quality["suggested_cr"]
