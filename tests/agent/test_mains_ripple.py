"""Mains hum folded to a slow wave is found in a CV, and only there.

The curves are made here: a sweep with the point rate of the instrument, a
gold-like shape (a charging current, an oxidation rise and one sharp
reduction peak), and a hum that is added at the time of every point, so the
sampling folds it as it does on the bench.
"""

from __future__ import annotations

import math

import numpy as np
import pytest

from src.agent.engine_adapter import cv_noise
from src.agent.mains_ripple import cv_mains_ripple
from src.data.models import DataPoint, MeasurementResult
from src.techniques.mains import cv_point_interval, real_cv_step


def _cv(
    hum_a: float = 0.0,
    hum_hz: float = 60.0,
    e_step: float = 0.005,
    scan_rate: float = 0.1,
    vertex: float = 1.2,
    n_scans: int = 3,
    channel: int = 1,
    noise_a: float = 2e-10,
    arrival: float = 1.0,
    status: int = 0,
    samples: int | None = None,
) -> MeasurementResult:
    """A CV from 0 V to *vertex* and back, with hum of half-height *hum_a*."""
    params = {
        "e_begin": 0.0, "e_vertex1": vertex, "e_vertex2": 0.0,
        "e_step": e_step, "scan_rate": scan_rate, "n_scans": n_scans,
        "cr": "63u", "bw_hz": 10,
    }
    step, interval = real_cv_step(e_step), cv_point_interval(params)
    if samples is not None:
        params.update(samples_per_point=samples, bw_hz=400)
    up = np.arange(0.0, vertex + step / 2, step)
    sweep = np.concatenate([up, up[-2::-1]])
    direction = np.concatenate([np.ones(len(up)), -np.ones(len(up) - 1)])
    shape = (
        0.4e-6 * direction
        + 8e-6 * np.exp((sweep - vertex) / 0.06) * (direction > 0)
        - 6e-6 * np.exp(-(((sweep - 0.55) / 0.04) ** 2)) * (direction < 0)
    )
    rng = np.random.default_rng(1)
    points, k = [], 0
    for _ in range(n_scans):
        for e, i in zip(sweep, shape):
            hum = hum_a * math.sin(2 * math.pi * hum_hz * k * interval + 0.7)
            points.append(
                DataPoint(
                    timestamp=k * interval * arrival,
                    channel=channel,
                    variables={
                        "set_potential": float(e),
                        "current": float(i + hum + noise_a * rng.normal()),
                    },
                    current_status=status,
                )
            )
            k += 1
    return MeasurementResult(
        technique="cv", params=params, channels=[channel], data_points=points
    )


def _line(result: MeasurementResult, hz: int = 60) -> dict:
    return cv_mains_ripple(result)["per_channel"]["1"][str(hz)]


@pytest.mark.parametrize("hum_na", [40, 80, 130])
def test_sixty_hertz_hum_is_found_with_its_size(hum_na: float) -> None:
    line = _line(_cv(hum_a=hum_na * 1e-9))

    assert line["verdict"] == "elevated"
    assert line["ripple_a"] == pytest.approx(hum_na * 1e-9, rel=0.1)
    assert line["background_a"] < line["ripple_a"] / 3


def test_the_old_index_calls_the_same_curve_clean() -> None:
    """Why this check exists: the wave is too slow for ripple_ratio."""
    channel = cv_noise(_cv(hum_a=100e-9), [1])["per_channel"]["1"]

    assert channel["ripple_ratio"] < 0.02
    assert channel["verdict"] == "elevated"
    assert channel["mains"]["60"]["verdict"] == "elevated"


def test_a_curve_without_hum_has_no_line() -> None:
    result = cv_mains_ripple(_cv())

    assert result["per_channel"]["1"]["60"]["verdict"] == "not_found"
    assert result["per_channel"]["1"]["50"]["verdict"] == "not_found"


def test_fifty_hertz_is_told_from_sixty() -> None:
    lines = cv_mains_ripple(_cv(hum_a=80e-9, hum_hz=50.0))["per_channel"]["1"]

    assert lines["50"]["verdict"] == "elevated"
    assert lines["60"]["verdict"] == "not_found"


@pytest.mark.parametrize("off", [-0.03, 0.03])
def test_a_mains_frequency_a_little_off_is_still_found(off: float) -> None:
    line = _line(_cv(hum_a=80e-9, hum_hz=60.0 + off))

    assert line["verdict"] == "elevated"
    assert line["ripple_a"] == pytest.approx(80e-9, rel=0.1)


def test_hum_below_a_thousandth_of_the_span_is_small() -> None:
    line = _line(_cv(hum_a=8e-9))

    assert line["verdict"] == "small"
    assert line["ripple_a"] == pytest.approx(8e-9, rel=0.3)


def test_a_slow_wave_that_is_not_mains_is_not_called_mains() -> None:
    # 3.5 Hz: neither 60 Hz (2.05 Hz here) nor 50 Hz (8.64 Hz).
    lines = cv_mains_ripple(_cv(hum_a=80e-9, hum_hz=3.5))["per_channel"]["1"]

    assert lines["60"]["verdict"] == "not_found"
    assert lines["50"]["verdict"] == "not_found"


def test_the_folding_says_where_each_mains_frequency_shows() -> None:
    folding = cv_mains_ripple(_cv())["folding"]

    assert folding["point_interval_s"] == pytest.approx(0.048352, abs=1e-6)
    assert folding["60"] == pytest.approx(2.05, abs=0.01)
    assert folding["50"] == pytest.approx(8.64, abs=0.01)


def test_at_the_default_step_the_two_frequencies_fold_together() -> None:
    """10 mV at 100 mV/s: 1.22 and 1.02 Hz. The line goes to one of them."""
    lines = cv_mains_ripple(_cv(hum_a=80e-9, e_step=0.01))["per_channel"]["1"]

    assert lines["60"]["verdict"] == "elevated"
    assert lines["50"]["verdict"] == "not_separable"


def test_a_wave_too_slow_to_see_is_called_hidden_not_clean() -> None:
    # 9.13 mV real step at 182.6 mV/s: a point every 50.0 ms, three cycles.
    result = _cv(hum_a=80e-9, e_step=0.00913, scan_rate=0.18266)
    noise = cv_noise(result, [1])

    assert noise["per_channel"]["1"]["mains"]["60"] == {"verdict": "hidden"}
    assert "cannot be told from the curve" in noise["note"]


def test_a_small_window_is_not_judged() -> None:
    line = _line(_cv(hum_a=80e-9, vertex=0.1))

    assert line == {"verdict": "not_judged", "reason": "short_sweeps"}


@pytest.mark.parametrize("change", [{"arrival": 1.6}, {"status": 1}])
def test_late_points_are_not_judged(change: dict) -> None:
    result = _cv(hum_a=80e-9, **change)

    assert _line(result) == {"verdict": "not_judged", "reason": "point_rate"}


def test_other_status_bits_do_not_matter() -> None:
    assert _line(_cv(hum_a=80e-9, status=4))["verdict"] == "elevated"


def test_a_trace_without_potentials_is_not_judged() -> None:
    result = _cv(hum_a=80e-9)
    for point in result.data_points:
        del point.variables["set_potential"]

    assert _line(result) == {"verdict": "not_judged", "reason": "no_potential"}


def test_unusable_readings_are_left_out() -> None:
    result = _cv(hum_a=80e-9)
    for point in result.data_points[100:110]:
        point.variables["current"] = float("nan")

    line = _line(result)
    assert line["verdict"] == "elevated"
    assert line["ripple_a"] == pytest.approx(80e-9, rel=0.1)


def test_each_channel_is_judged_by_itself() -> None:
    noisy, quiet = _cv(hum_a=80e-9), _cv(channel=2)
    noisy.data_points += quiet.data_points
    noise = cv_noise(noisy, [1, 2])

    assert noise["noise_ok"] is False
    assert noise["per_channel"]["1"]["verdict"] == "elevated"
    assert noise["per_channel"]["2"]["verdict"] == "clean"


def test_the_note_names_the_remedy() -> None:
    noise = cv_noise(_cv(hum_a=100e-9), [1])

    assert noise["noise_ok"] is False
    note = noise["note"]
    assert "60 Hz mains" in note
    assert "2.05 Hz" in note
    assert "mains_hz=60" in note
    assert "9 fast samples over 3 whole mains cycle(s)" in note
    assert "scan_rate 0.096703" in note
    assert "charger" in note


def test_samples_that_miss_whole_cycles_are_named_as_the_cause() -> None:
    """9 samples at exactly 100 mV/s: 2.90 cycles, which leaves about 4%."""
    note = cv_noise(_cv(hum_a=100e-9, samples=9), [1])["note"]

    assert "The run's 9 samples per point cover 2.90 mains cycles" in note
    assert "mains_hz=60" in note


def test_the_note_names_a_step_when_no_samples_fit() -> None:
    # A point every 21.5 ms: no whole 60 Hz cycle is near it.
    note = cv_noise(_cv(hum_a=100e-9, e_step=0.002), [1])["note"]

    assert "mains_hz=60" not in note
    assert "Use an e_step of" in note


def test_a_run_over_whole_cycles_is_called_averaged_out() -> None:
    result = _cv(scan_rate=0.096703, samples=9)
    noise = cv_noise(result, [1])

    assert noise["per_channel"]["1"]["mains"]["60"] == {"verdict": "averaged_out"}
    # 3 cycles of 60 Hz are 2.5 of 50 Hz: that one is still looked for.
    assert noise["per_channel"]["1"]["mains"]["50"]["verdict"] == "not_found"
    assert noise["noise_ok"] is True
    assert "averaged out in channel(s) ['1']" in noise["note"]


def test_a_ca_result_has_no_mains_lines() -> None:
    result = _cv(hum_a=100e-9)
    result.technique = "ca"
    noise = cv_noise(result, [1])

    assert "mains" not in noise["per_channel"]["1"]
    assert noise["mains_folding"] is None
