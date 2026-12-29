"""The timing of a CV point and the samples that average mains hum out."""

from __future__ import annotations

import math
import re

import pytest

from src.techniques.mains import (
    averages_out,
    cv_mains_samples,
    cv_point_interval,
    describe_cv_samples,
    folded_frequency,
    hum_left,
    real_cv_step,
)
from src.techniques.scripts import SAMPLES_PER_POINT_KEY as KEY


@pytest.mark.parametrize(
    ("asked_mv", "real_mv"),
    # Read from the set potentials of saved CVs.
    [(2, 2.149), (5, 4.835), (10, 10.2075), (25, 25.2503), (100, 99.9265)],
)
def test_the_step_is_rounded_to_what_the_instrument_can_make(
    asked_mv: float, real_mv: float
) -> None:
    assert real_cv_step(asked_mv / 1e3) * 1e3 == pytest.approx(real_mv, abs=1e-3)


def test_a_step_below_the_smallest_one_is_one_step() -> None:
    assert real_cv_step(1e-5) == pytest.approx(0.53724e-3)


@pytest.mark.parametrize(
    ("e_step", "scan_rate", "measured_ms"),
    # Mean time between arriving points in saved CVs.
    [
        (0.005, 0.1, 48.36),
        (0.005, 0.05, 96.69),
        (0.005, 0.02, 241.75),
        (0.010, 0.1, 102.08),
        (0.010, 0.02, 510.39),
        (0.002, 0.05, 42.96),
        (0.002, 0.1, 21.51),
    ],
)
def test_the_point_time_is_the_real_step_over_the_scan_rate(
    e_step: float, scan_rate: float, measured_ms: float
) -> None:
    interval = cv_point_interval({"e_step": e_step, "scan_rate": scan_rate})
    assert interval * 1e3 == pytest.approx(measured_ms, rel=2e-3)


def test_missing_parameters_are_the_cv_defaults() -> None:
    assert cv_point_interval({}) == cv_point_interval(
        {"e_step": 0.01, "scan_rate": 0.1}
    )


@pytest.mark.parametrize("bad", [0, -0.1, float("nan"), float("inf"), "x", True])
@pytest.mark.parametrize("name", ["e_step", "scan_rate"])
def test_a_wrong_step_or_scan_rate_is_refused(name: str, bad) -> None:
    with pytest.raises(ValueError, match=name):
        cv_point_interval({name: bad})


def test_sixty_hertz_shows_at_two_hertz_at_5_mv_and_100_mv_per_s() -> None:
    interval = cv_point_interval({"e_step": 0.005, "scan_rate": 0.1})
    assert folded_frequency(60, interval) == pytest.approx(2.05, abs=0.01)
    assert folded_frequency(50, interval) == pytest.approx(8.64, abs=0.01)


def test_hum_folds_to_nothing_at_a_whole_number_of_cycles() -> None:
    assert folded_frequency(60, 0.05) == pytest.approx(0.0, abs=1e-9)
    assert folded_frequency(60, 0.001) == pytest.approx(60.0)


def _mean_of_hum(
    samples: int, interval: float, hz: float, phase: float
) -> float:
    """A stored point of pure hum, worked out sample by sample."""
    return sum(
        math.sin(2 * math.pi * hz * k * interval + phase)
        for k in range(samples)
    ) / samples


@pytest.mark.parametrize(
    ("samples", "interval"), [(9, 0.0053724), (4, 0.0042979), (19, 0.0263)]
)
def test_what_a_mean_leaves_is_the_largest_point_over_all_phases(
    samples: int, interval: float
) -> None:
    largest = max(
        abs(_mean_of_hum(samples, interval, 60.0, k * math.pi / 500))
        for k in range(1000)
    )

    assert hum_left(samples, interval, 60.0) == pytest.approx(largest, rel=1e-3)


def test_samples_at_the_same_place_of_every_cycle_remove_nothing() -> None:
    assert hum_left(3, 1 / 60, 60.0) == 1.0


def test_five_millivolts_at_100_mv_per_s() -> None:
    """9 steps of 0.537 mV; three cycles when the scan rate is 96.7 mV/s."""
    fit = cv_mains_samples({"e_step": 0.005, "scan_rate": 0.1}, 60)

    assert (fit.samples, fit.scan_rate, fit.cycles) == (9, 0.096703, 3)
    assert fit.point_interval_s == pytest.approx(0.05, rel=1e-5)
    assert fit.point_step_v == pytest.approx(0.0048352, abs=1e-7)


def test_the_default_cv_removes_both_mains_frequencies() -> None:
    fit = cv_mains_samples({}, 60)

    assert (fit.samples, fit.scan_rate, fit.cycles) == (19, 0.102076, 6)
    assert cv_mains_samples({}, 50).samples == 19
    params = {KEY: fit.samples, "scan_rate": fit.scan_rate}
    assert averages_out(params, 60) and averages_out(params, 50)


@pytest.mark.parametrize("mains_hz", [60, 50])
@pytest.mark.parametrize("scan_rate", [0.001, 0.005, 0.02, 0.05, 0.1, 0.2, 0.5])
@pytest.mark.parametrize("e_step", [0.001, 0.002, 0.005, 0.01, 0.025, 0.1])
def test_what_is_picked_removes_the_hum_and_can_be_run(
    e_step: float, scan_rate: float, mains_hz: int
) -> None:
    asked = {"e_step": e_step, "scan_rate": scan_rate}
    try:
        fit = cv_mains_samples(asked, mains_hz)
    except ValueError as exc:
        steps = re.findall(r"(0\.\d+) V", str(exc).split("Use ")[1])
        assert steps, exc
        # Each step the message names works, typed as it stands there.
        for step in steps:
            assert cv_mains_samples(
                {"e_step": float(step), "scan_rate": scan_rate}, mains_hz
            )
        return
    assert fit.scan_rate == pytest.approx(scan_rate, rel=0.05)
    assert fit.point_step_v == pytest.approx(e_step, rel=0.10)
    params = {**asked, KEY: fit.samples, "scan_rate": fit.scan_rate}
    assert averages_out(params, mains_hz)
    told = describe_cv_samples(params)
    assert told["sample_interval_s"] >= 0.002
    assert told["mains_cycles"][str(mains_hz)] == pytest.approx(
        fit.cycles, abs=0.02, rel=1e-3
    )
    left = max(
        abs(
            _mean_of_hum(
                fit.samples, told["point_interval_s"] / fit.samples,
                mains_hz, phase / 10,
            )
        )
        for phase in range(63)
    )
    assert left < 0.04


def test_a_step_that_does_not_fit_is_refused_with_ones_that_do() -> None:
    with pytest.raises(ValueError, match="Use an e_step of 0.0032 V or 0.0059 V"):
        cv_mains_samples({"e_step": 0.005, "scan_rate": 0.2}, 60)


def test_the_point_time_with_samples_is_that_of_all_of_them() -> None:
    interval = cv_point_interval(
        {"e_step": 0.005, "scan_rate": 0.096703, KEY: 9}
    )
    assert interval == pytest.approx(0.05, rel=1e-5)


def test_a_cv_without_samples_averages_nothing() -> None:
    assert averages_out({"e_step": 0.005}, 60) is None
    assert describe_cv_samples({"e_step": 0.005}) is None


def test_the_description_is_in_numbers() -> None:
    told = describe_cv_samples({"e_step": 0.005, "scan_rate": 0.1, KEY: 9})

    assert told["samples_per_point"] == 9
    assert told["sample_interval_s"] == pytest.approx(0.005372, abs=1e-6)
    assert told["mains_cycles"] == {"60": 2.901, "50": 2.418}
    assert told["hum_left"]["60"] == pytest.approx(0.04, abs=0.001)
