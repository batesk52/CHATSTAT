"""The timing of a CV point and the measuring share that averages hum out."""

from __future__ import annotations

import math
import re

import pytest

from src.techniques.mains import (
    LARGEST_SUGGESTED_SHARE,
    REAL_ACQUISITION_SHARE,
    cv_mains_share,
    cv_point_interval,
    describe_cv_share,
    folded_frequency,
    hum_left,
    hum_left_in_mean,
    mains_cycles,
    real_cv_step,
    whole_cycle_share,
)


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


def test_the_share_for_5_mv_and_100_mv_per_s() -> None:
    params = {"e_step": 0.005, "scan_rate": 0.1}

    sixty = cv_mains_share(params, 60)
    fifty = cv_mains_share(params, 50)

    assert (sixty.share, sixty.cycles) == (0.386, 1)
    assert (fifty.share, fifty.cycles) == (0.4632, 1)
    assert sixty.averaging_s == pytest.approx(1 / 60)


def test_it_gives_the_share_that_was_measured_for_ca() -> None:
    """0.373 at 0.1 s removed the hum on the instrument (two cycles)."""
    fit = whole_cycle_share(0.1, 60)
    assert fit.share == pytest.approx(0.373, abs=5e-4)
    assert fit.cycles == 2


@pytest.mark.parametrize("mains_hz", [50, 60])
@pytest.mark.parametrize("scan_rate", [0.01, 0.02, 0.05, 0.08, 0.1, 0.12])
@pytest.mark.parametrize("e_step", [0.004, 0.005, 0.0075, 0.01, 0.02])
def test_a_suggested_share_covers_whole_cycles(
    e_step: float, scan_rate: float, mains_hz: int
) -> None:
    params = {"e_step": e_step, "scan_rate": scan_rate}
    interval = cv_point_interval(params)
    fit = cv_mains_share(params, mains_hz)

    cycles = mains_cycles(fit.share, interval, mains_hz)
    assert cycles == pytest.approx(fit.cycles, rel=1e-3)
    assert hum_left(cycles) < 0.001
    # Never a shorter measurement than the instrument's default.
    assert 0.25 <= fit.share <= LARGEST_SUGGESTED_SHARE
    # And the fewest cycles that keep to that.
    assert fit.cycles == 1 or fit.share * (1 - 1 / fit.cycles) < 0.25


def test_a_point_shorter_than_a_cycle_is_refused_with_what_would_do() -> None:
    params = {"e_step": 0.002, "scan_rate": 0.1}

    with pytest.raises(ValueError) as caught:
        cv_mains_share(params, 60)

    message = str(caught.value)
    assert "60 Hz mains cannot be averaged out here" in message
    assert "21.5 ms" in message
    assert "23.3 ms" in message
    # The step and the scan rate it names do work.
    step = float(re.search(r"e_step ([\d.]+) V or more", message)[1])
    rate = float(re.search(r"([\d.]+) V/s or less", message)[1])
    assert cv_mains_share({**params, "e_step": step}, 60).cycles == 1
    assert cv_mains_share({**params, "scan_rate": rate}, 60).cycles == 1


def test_hum_left() -> None:
    assert hum_left(0) == 1.0
    assert hum_left(1) == pytest.approx(0.0, abs=1e-12)
    assert hum_left(2) == pytest.approx(0.0, abs=1e-12)
    # The default share at 5 mV and 100 mV/s leaves nearly half of it.
    default = mains_cycles(0.25, 0.048352, 60)
    assert hum_left(default) == pytest.approx(0.44, abs=0.01)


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

    left = hum_left_in_mean(samples, interval, 60.0)
    assert left == pytest.approx(largest, rel=1e-3)


def test_samples_at_the_same_place_of_every_cycle_remove_nothing() -> None:
    assert hum_left_in_mean(3, 1 / 60, 60.0) == 1.0


@pytest.mark.parametrize(
    ("share", "measured_na"),
    # Hum left on the instrument (half-height) in a hold sampled every
    # 48.35 ms, the time of a CV point at 5 mV and 100 mV/s, 60 Hz mains.
    [(0.25, 45.7), (0.34, 14.6), (0.386, 1.0), (0.415, 6.8), (0.443, 12.0)],
)
def test_the_hum_left_agrees_with_the_instrument(
    share: float, measured_na: float
) -> None:
    unshared = 45.7 / hum_left(mains_cycles(0.25, 0.04835, 60))
    left = unshared * hum_left(mains_cycles(share, 0.04835, 60))

    assert left == pytest.approx(measured_na, abs=2.0)


def test_describe_says_what_a_share_does() -> None:
    text = describe_cv_share({"e_step": 0.005, "scan_rate": 0.1}, 0.386)

    assert text["point_interval_s"] == pytest.approx(0.048352, abs=1e-6)
    assert text["measuring_time_s"] == pytest.approx(
        0.386 * REAL_ACQUISITION_SHARE * 0.048352, abs=1e-6
    )
    assert text["mains_cycles"]["60"] == pytest.approx(1.0, abs=0.001)
    assert text["mains_cycles"]["50"] == pytest.approx(0.833, abs=0.001)
