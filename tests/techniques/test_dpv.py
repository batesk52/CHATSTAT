"""DPV: the script the instrument gets, the pulse check and the mains rule."""

from __future__ import annotations

import math

import pytest

from src.agent.request_limits import RequestLimits, check_request
from src.techniques.mains_cancel import CANCELS, NOT_POSSIBLE, cancel_mains
from src.techniques.scripts import generate, supported_techniques, technique_params

_SCAN = {
    "t_eq": 5.0, "e_begin": -0.2, "e_end": 0.35, "e_step": 0.005,
    "e_pulse": 0.05, "t_pulse": 0.05, "scan_rate": 0.04, "cr": "8u",
}


def _lines(params: dict) -> list[str]:
    script = generate("dpv", params, [5], re_ce_channels=[5])
    return script.splitlines() if isinstance(script, str) else list(script)


def test_dpv_is_offered() -> None:
    assert "dpv" in supported_techniques()


def test_arguments_are_in_the_order_of_the_manual() -> None:
    """Section 14.35: begin, end, step, pulse height, pulse time, scan rate."""
    lines = _lines(_SCAN)
    assert "meas_loop_dpv p c -200m 350m 5m 50m 50m 40m" in lines
    assert lines.index("set_e -200m") < lines.index("wait 5")
    assert all(line.strip() for line in lines)


def test_the_defaults_make_a_script_the_instrument_takes() -> None:
    p = technique_params("dpv")
    assert p["scan_rate"] < p["e_step"] / p["t_pulse"] / 2
    assert _lines({})


@pytest.mark.parametrize("scan_rate", [0.05, 0.0484, 0.1])
def test_a_pulse_over_half_a_step_is_refused(scan_rate: float) -> None:
    with pytest.raises(ValueError, match="pulse is too long"):
        _lines({**_SCAN, "scan_rate": scan_rate})


@pytest.mark.parametrize("name", ["e_step", "t_pulse", "scan_rate"])
def test_a_value_of_zero_is_refused(name: str) -> None:
    with pytest.raises(ValueError, match="larger than 0"):
        _lines({**_SCAN, name: 0.0})


@pytest.mark.parametrize(
    ("t_pulse", "mains_hz"),
    [(0.05, 60), (0.0333333, 60), (0.1, 60), (0.04, 50), (0.1, 50)],
)
def test_a_pulse_of_whole_mains_cycles_cancels(
    t_pulse: float, mains_hz: int
) -> None:
    settings = cancel_mains("dpv", {**_SCAN, "t_pulse": t_pulse}, mains_hz)
    assert settings.state == CANCELS
    assert settings.changed == {}
    # Two readings this far apart differ by at most this part of the hum.
    assert abs(2 * math.sin(math.pi * mains_hz * t_pulse)) < 0.07


def test_any_other_pulse_is_named_and_left_alone() -> None:
    settings = cancel_mains("dpv", _SCAN, 50)
    assert settings.state == NOT_POSSIBLE
    assert settings.params == _SCAN
    assert "40 ms or 60 ms" in settings.message


def test_a_time_limit_sees_how_long_a_scan_takes() -> None:
    """5 s at the start, then 0.55 V at 0.04 V/s: 18.75 s."""
    asked = {**technique_params("dpv"), **_SCAN}
    assert check_request("dpv", asked, [5], RequestLimits(1.0, 19.0)) == []
    (violation,) = check_request("dpv", asked, [5], RequestLimits(1.0, 18.0))
    assert violation.kind == "duration"


@pytest.mark.parametrize("name", ["e_step", "e_pulse"])
@pytest.mark.parametrize("value", [-0.05, 0.0])
def test_the_step_and_the_pulse_have_no_sign(name: str, value: float) -> None:
    """Section 14.35: both follow the direction of the scan."""
    with pytest.raises(ValueError, match="E pulse.*without a sign"):
        _lines({**_SCAN, name: value})
    # A scan downwards takes the same two numbers.
    down = {**_SCAN, "e_begin": 0.35, "e_end": -0.2}
    assert "meas_loop_dpv p c 350m -200m 5m 50m 50m 40m" in _lines(down)
