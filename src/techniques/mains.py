"""Mains pickup and the sampling of a cyclic voltammogram.

A CV point is measured once per potential step, some 10 to 50 times a
second. Mains hum (60 Hz or 50 Hz) is far faster than that, so in the saved
curve it does not show as 60 Hz: it folds to a slow wave. At 5 mV and
100 mV/s, 60 Hz shows at about 2 Hz.

Two things follow, and both need the time one point really takes:

- where the hum shows (:func:`folded_frequency`), which the noise check of
  the agent uses (``src/agent/mains_ripple.py``);
- which measuring share averages it out (:func:`whole_cycle_share`): the
  hum cancels when the instrument measures over a whole number of mains
  cycles in every step. The step and the scan rate stay as they are.

Averaging many small, fast steps into one point (as CA does with
``samples_per_point``) was tried for CV and dropped. It removed the hum, but
the curve then had a ripple of its own, most likely charging current: it
repeated every 34 mV and changed with the current range.

The share is ``acquisition_frac`` (``scripts.ACQUISITION_FRAC_KEY``). It is
a share of the iteration time, and the iteration time of ``meas_loop_cv``
follows from its own arguments, step and scan rate (MethodSCRIPT manual
v1.10, sections 14.16.1 and 14.13.6).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Mapping

from src.techniques.scripts import technique_params

#: Mains frequencies offered, in Hz.
MAINS_FREQUENCIES = (60, 50)

#: One step of the EmStat Pico's potential in low-speed mode, in volts. The
#: instrument rounds ``e_step`` to a whole number of these and keeps the
#: scan rate, so a point takes longer or shorter than e_step / scan_rate: 5
#: mV is measured as 4.835 mV (9 steps), 2 mV as 2.149 mV, 10 mV as 10.208
#: mV. Read from the set potentials of saved CVs at five step sizes from 2
#: to 100 mV; the arrival times of the points agree.
CV_POTENTIAL_STEP_V = 0.53724e-3

#: The part of the asked measuring time the instrument really measures.
#: Found with chronoamperometry on an EmStat Pico: 0.893 at intervals of
#: 0.099 and 0.1 s (twelve shares), and 0.886 at 48.35 ms, the time of a CV
#: point at 5 mV and 100 mV/s (five shares; there the share worked out from
#: 0.893 left 1 nA of hum where the default left 46 nA). Not measured in a
#: CV itself yet: ``docs/mains_check.md`` is the bench check.
REAL_ACQUISITION_SHARE = 0.893

#: The share the instrument uses when none is given.
DEFAULT_ACQUISITION_FRAC = 0.25

#: The largest share that is suggested. A larger one leaves the instrument
#: little time for the rest of each step (the data packet, for one).
LARGEST_SUGGESTED_SHARE = 0.8

#: Part of the hum an average may leave and still count as removing it.
REMOVED = 0.03


@dataclass(frozen=True)
class MainsShare:
    """A measuring share that covers whole mains cycles.

    Attributes:
        share: The value for ``acquisition_frac``.
        cycles: Mains cycles the instrument then measures over.
        averaging_s: The real measuring time, in seconds.
    """

    share: float
    cycles: int
    averaging_s: float


def positive_number(params: Mapping[str, Any], name: str) -> float:
    """Return a parameter that must be a number greater than 0.

    Raises:
        ValueError: If it is not; the message names it.
    """
    value = params[name]
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value <= 0
    ):
        raise ValueError(f"{name} must be a number greater than 0; got {value!r}")
    return float(value)


def _positive(params: Mapping[str, Any], name: str) -> float:
    """:func:`positive_number` of a CV, with its default when missing."""
    return positive_number({**technique_params("cv"), **params}, name)


def real_cv_step(e_step: float) -> float:
    """Return the potential step the instrument makes for *e_step*, in V."""
    return max(1, round(e_step / CV_POTENTIAL_STEP_V)) * CV_POTENTIAL_STEP_V


def cv_point_interval(params: Mapping[str, Any]) -> float:
    """Return the time one point of a CV takes, in seconds.

    Args:
        params: CV parameters; ``e_step`` and ``scan_rate`` are read, with
            the CV defaults for a missing one.

    Raises:
        ValueError: If one of them is not a number greater than 0.
    """
    return real_cv_step(_positive(params, "e_step")) / _positive(
        params, "scan_rate"
    )


def folded_frequency(mains_hz: float, interval_s: float) -> float:
    """Return where mains hum shows in data sampled every *interval_s*.

    Returns:
        A frequency in Hz between 0 and half the sampling rate.
    """
    turns = (mains_hz * interval_s) % 1.0
    return min(turns, 1.0 - turns) / interval_s


def mains_cycles(share: float, interval_s: float, mains_hz: float) -> float:
    """Return how many mains cycles a measuring share covers."""
    return share * REAL_ACQUISITION_SHARE * interval_s * mains_hz


def hum_left(cycles: float) -> float:
    """Return the part of the hum an average over *cycles* leaves (0 to 1)."""
    if cycles <= 0:
        return 1.0
    return abs(math.sin(math.pi * cycles) / (math.pi * cycles))


def hum_left_in_mean(
    samples: int, sample_interval_s: float, mains_hz: float
) -> float:
    """Return the part of the hum a mean of samples leaves (0 to 1).

    Compared with the hum in a single sample.
    """
    half_turn = math.pi * mains_hz * sample_interval_s
    if abs(math.sin(half_turn)) < 1e-9:
        return 1.0
    return abs(
        math.sin(samples * half_turn) / (samples * math.sin(half_turn))
    )


def covers_whole_cycles(cycles: float) -> bool:
    """Return whether *cycles* is near enough to a whole number of them."""
    return hum_left(cycles) <= REMOVED


def _least_interval(mains_hz: float) -> float:
    """The shortest point, in s, that one whole mains cycle fits in."""
    return 1.0 / (mains_hz * REAL_ACQUISITION_SHARE * LARGEST_SUGGESTED_SHARE)


def whole_cycle_share(interval_s: float, mains_hz: float) -> MainsShare:
    """Pick the measuring share that averages mains hum out.

    The smallest whole number of cycles is taken that is not shorter than
    the instrument's default share of 0.25, so the noise from other sources
    is averaged at least as long as before, and the current is still
    measured late in the step.

    Args:
        interval_s: The time one point takes (:func:`cv_point_interval`).
        mains_hz: The mains frequency.

    Raises:
        ValueError: If a point is too short for one whole cycle.
    """
    one_cycle = 1.0 / (mains_hz * interval_s * REAL_ACQUISITION_SHARE)
    if one_cycle > LARGEST_SUGGESTED_SHARE:
        needed = _least_interval(mains_hz)
        raise ValueError(
            f"{mains_hz:g} Hz mains cannot be averaged out here: a point "
            f"takes {interval_s * 1e3:.1f} ms and must take at least "
            f"{needed * 1e3:.1f} ms for one whole mains cycle to fit in it. "
            "Use a larger e_step or a lower scan_rate"
        )
    cycles = max(1, math.ceil(DEFAULT_ACQUISITION_FRAC / one_cycle - 1e-9))
    cycles = min(cycles, math.floor(LARGEST_SUGGESTED_SHARE / one_cycle))
    return MainsShare(
        share=round(cycles * one_cycle, 4),
        cycles=cycles,
        averaging_s=cycles / mains_hz,
    )


def cv_mains_share(params: Mapping[str, Any], mains_hz: float) -> MainsShare:
    """:func:`whole_cycle_share` for the step and scan rate of a CV.

    Raises:
        ValueError: As :func:`whole_cycle_share`, with the step and the
            scan rate that would do.
    """
    interval = cv_point_interval(params)
    try:
        return whole_cycle_share(interval, mains_hz)
    except ValueError as exc:
        rate = _positive(params, "scan_rate")
        step = real_cv_step(_positive(params, "e_step"))
        needed = _least_interval(mains_hz)
        least_step = (
            math.ceil(needed * rate / CV_POTENTIAL_STEP_V)
            * CV_POTENTIAL_STEP_V
        )
        raise ValueError(
            f"{exc}: e_step {math.ceil(least_step * 1e4) / 1e4:g} V or more "
            f"at {rate:g} V/s, or {math.floor(step / needed * 1e4) / 1e4:g} "
            "V/s or less at this e_step."
        ) from None


def describe_cv_share(params: Mapping[str, Any], share: float) -> dict[str, Any]:
    """Say what a measuring share means for a CV, in numbers.

    Returns:
        ``{"point_interval_s", "measuring_time_s", "mains_cycles": {"60":
        .., "50": ..}}``.
    """
    interval = cv_point_interval(params)
    return {
        "point_interval_s": round(interval, 6),
        "measuring_time_s": round(share * REAL_ACQUISITION_SHARE * interval, 6),
        "mains_cycles": {
            str(hz): round(mains_cycles(share, interval, hz), 3)
            for hz in MAINS_FREQUENCIES
        },
    }
