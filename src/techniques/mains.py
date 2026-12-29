"""Mains pickup and the sampling of a cyclic voltammogram.

A CV point is measured once per potential step, some 10 to 50 times a
second. Mains hum (60 Hz or 50 Hz) is far faster than that, so in the saved
curve it does not show as 60 Hz: it folds to a slow wave. At 5 mV and
100 mV/s, 60 Hz shows at about 2 Hz.

Two things follow, and both need the time one point really takes:

- where the hum shows (:func:`folded_frequency`), which the noise check of
  the agent uses (``src/agent/mains_ripple.py``);
- how to average it out (:func:`cv_mains_samples`): the instrument takes
  several fast samples for every point (``samples_per_point``,
  ``cv_sampling``) and the mean over a whole number of mains cycles is
  stored. A count of samples sets that time, so it does not matter how long
  the instrument measures inside each sample.

The time of a point comes in steps, because the potential does, so the scan
rate is moved by a few percent to make it a whole number of cycles.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Mapping, Optional

from src.techniques.cv_sampling import (
    CV_POTENTIAL_STEP_V,
    MIN_SAMPLE_INTERVAL_US,
    SPACING_TOLERANCE,
    positive_number,
    real_cv_step,
)
from src.techniques.scripts import cv_sample_plan, technique_params

#: Mains frequencies offered, in Hz.
MAINS_FREQUENCIES = (60, 50)

#: The most the scan rate is moved to fit whole cycles, as a part of it.
_RATE_TOLERANCE = 0.05

#: Samples must not fall at nearly the same place of every mains cycle: the
#: hum would be the same in all of them and no mean would remove it. Least
#: distance from that, in turns per sample.
_LEAST_TURN = 0.1

#: Part of the hum an average may leave and still count as removing it.
REMOVED = 0.03


@dataclass(frozen=True)
class MainsSamples:
    """The settings of a CV that average mains hum out.

    Attributes:
        samples: The value for ``samples_per_point``.
        scan_rate: The scan rate to use, in V/s.
        cycles: Mains cycles every stored point is the mean of.
        point_interval_s: The time of one stored point, in seconds.
        point_step_v: The potential between stored points, in V.
    """

    samples: int
    scan_rate: float
    cycles: int
    point_interval_s: float
    point_step_v: float


def _with_defaults(params: Mapping[str, Any]) -> dict[str, Any]:
    return {**technique_params("cv"), **params}


def cv_point_interval(params: Mapping[str, Any]) -> float:
    """Return the time one stored point of a CV takes, in seconds.

    Args:
        params: CV parameters, with the CV defaults for a missing one.

    Raises:
        ValueError: If the step or the scan rate is not a number greater
            than 0, or the samples per point cannot be run.
    """
    full = _with_defaults(params)
    plan = cv_sample_plan(full)
    if plan is not None:
        return plan.point_interval_s
    return real_cv_step(positive_number(full, "e_step")) / positive_number(
        full, "scan_rate"
    )


def folded_frequency(mains_hz: float, interval_s: float) -> float:
    """Return where mains hum shows in data sampled every *interval_s*.

    Returns:
        A frequency in Hz between 0 and half the sampling rate.
    """
    turns = (mains_hz * interval_s) % 1.0
    return min(turns, 1.0 - turns) / interval_s


def hum_left(samples: int, sample_interval_s: float, mains_hz: float) -> float:
    """Return the part of the hum a mean of samples leaves (0 to 1).

    Compared with the hum in a single sample.
    """
    half_turn = math.pi * mains_hz * sample_interval_s
    if abs(math.sin(half_turn)) < 1e-9:
        return 1.0
    return abs(
        math.sin(samples * half_turn) / (samples * math.sin(half_turn))
    )


def averages_out(params: Mapping[str, Any], mains_hz: float) -> Optional[bool]:
    """Whether a CV's samples per point remove hum of *mains_hz*.

    Returns:
        ``None`` for a CV that averages nothing.
    """
    plan = cv_sample_plan(_with_defaults(params))
    if plan is None:
        return None
    left = hum_left(plan.samples, plan.sample_interval_s, mains_hz)
    return left <= REMOVED


def _most_samples(
    total: int, point_interval_s: float, mains_hz: float
) -> Optional[int]:
    """The most samples of whole steps that remove the hum from a point.

    Args:
        total: Whole potential steps in one stored point.
        point_interval_s: The time of the point.
        mains_hz: The mains frequency.
    """
    for samples in range(total, 1, -1):
        if total % samples:
            continue
        interval = point_interval_s / samples
        turns = (mains_hz * interval) % 1.0
        if (
            interval * 1e6 >= MIN_SAMPLE_INTERVAL_US
            and min(turns, 1.0 - turns) >= _LEAST_TURN
            and hum_left(samples, interval, mains_hz) <= REMOVED
        ):
            return samples
    return None


def _best_fit(
    e_step: float, scan_rate: float, mains_hz: float
) -> Optional[MainsSamples]:
    """Search the whole steps for the settings nearest to what was asked."""
    best: Optional[tuple[float, MainsSamples]] = None
    most = math.floor(e_step * (1 + SPACING_TOLERANCE) / CV_POTENTIAL_STEP_V)
    least = math.ceil(e_step * (1 - SPACING_TOLERANCE) / CV_POTENTIAL_STEP_V)
    for total in range(max(2, least), most + 1):
        spacing = total * CV_POTENTIAL_STEP_V
        near = mains_hz * spacing / scan_rate
        for cycles in range(
            max(1, math.ceil(near * (1 - _RATE_TOLERANCE))),
            math.floor(near * (1 + _RATE_TOLERANCE)) + 1,
        ):
            rate = round(mains_hz * spacing / cycles, 6)
            if rate <= 0:
                continue
            cost = abs(rate / scan_rate - 1) + abs(spacing / e_step - 1)
            if best is not None and cost >= best[0]:
                continue
            samples = _most_samples(total, spacing / rate, mains_hz)
            if samples is not None:
                best = (
                    cost,
                    MainsSamples(
                        samples, rate, cycles, spacing / rate, spacing
                    ),
                )
    return None if best is None else best[1]


def cv_mains_samples(params: Mapping[str, Any], mains_hz: float) -> MainsSamples:
    """Pick samples per point and scan rate that average mains hum out.

    The settings nearest to the asked step and scan rate are taken: the
    scan rate moves by 5% at most and the spacing of the stored points by
    10%, so that every point is the mean of a whole number of mains cycles.
    A ``samples_per_point`` in *params* is not looked at.

    Raises:
        ValueError: If the step or the scan rate is not a number greater
            than 0, or no settings that near do it. The message then names
            the nearest steps that work.
    """
    full = _with_defaults(params)
    e_step = positive_number(full, "e_step")
    scan_rate = positive_number(full, "scan_rate")
    fit = _best_fit(e_step, scan_rate, mains_hz)
    if fit is not None:
        return fit
    asked = round(e_step / CV_POTENTIAL_STEP_V)
    near = [
        next(
            (
                f"{step} V"
                for step in (f"{n * CV_POTENTIAL_STEP_V:.4f}" for n in counts)
                if _best_fit(float(step), scan_rate, mains_hz)
            ),
            None,
        )
        for counts in (range(asked - 1, 1, -1), range(asked + 1, asked + 200))
    ]
    steps = " or ".join(step for step in near if step)
    remedy = f"Use an e_step of {steps}" if steps else "Use a lower scan_rate"
    raise ValueError(
        f"{mains_hz:g} Hz mains cannot be averaged out at e_step {e_step:g} V "
        f"and {scan_rate:g} V/s: no whole number of mains cycles is near the "
        f"time of a point. {remedy}."
    )


def describe_cv_samples(params: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """Say in numbers what the samples per point of a CV come to.

    Returns:
        ``None`` for a CV that averages nothing, else ``{"samples_per_point",
        "sample_interval_s", "point_interval_s", "point_step_v",
        "mains_cycles": {"60", "50"}, "hum_left": {"60", "50"}}``.
        ``hum_left`` is worked out, not measured.
    """
    plan = cv_sample_plan(_with_defaults(params))
    if plan is None:
        return None
    return {
        "samples_per_point": plan.samples,
        "sample_interval_s": round(plan.sample_interval_s, 6),
        "point_interval_s": round(plan.point_interval_s, 6),
        "point_step_v": round(plan.point_step_v, 6),
        "mains_cycles": {
            str(hz): round(hz * plan.point_interval_s, 3)
            for hz in MAINS_FREQUENCIES
        },
        "hum_left": {
            str(hz): round(
                hum_left(plan.samples, plan.sample_interval_s, hz), 3
            )
            for hz in MAINS_FREQUENCIES
        },
    }
