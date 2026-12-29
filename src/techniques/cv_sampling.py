"""Fast samples of a cyclic voltammogram that are averaged into one point.

A CV point is measured once per potential step. With ``samples_per_point`` =
N the instrument makes steps N times smaller, so it sends N samples in the
time of one point, and the engine stores their mean. How long a point is
measured then follows from a count of samples, not from how long the
instrument really measures inside each one.

The instrument makes only whole steps of :data:`CV_POTENTIAL_STEP_V`, so the
small steps are planned in those. This module holds that plan and imports
nothing from ``scripts``, which builds the script from it.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Mapping, Optional

#: One step of the EmStat Pico's potential in low-speed mode, in volts. The
#: instrument rounds ``e_step`` to a whole number of these and keeps the
#: scan rate, so a point takes longer or shorter than e_step / scan_rate: 5
#: mV is measured as 4.835 mV (9 steps), 2 mV as 2.149 mV, 10 mV as 10.208
#: mV. Read from the set potentials of saved CVs at five step sizes from 2
#: to 100 mV; the arrival times of the points agree.
CV_POTENTIAL_STEP_V = 0.53724e-3

#: The shortest interval the instrument is given when samples are averaged,
#: in microseconds (0.002 s). Measured on an EmStat Pico: 500 samples a
#: second arrive on time; at 1000 a second nearly every sample carries the
#: status "timing not met".
MIN_SAMPLE_INTERVAL_US = 2000

#: At a bandwidth of 10 Hz the instrument took one sample every 10.4 ms,
#: however short the interval asked for (chronoamperometry).
_SLOW_BANDWIDTH_HZ = 10.0
_SLOW_SAMPLE_S = 0.0104

#: How far the spacing of the stored points may be from ``e_step``, as a
#: part of it.
SPACING_TOLERANCE = 0.10


@dataclass(frozen=True)
class CvSamplePlan:
    """How the instrument samples a CV whose samples are averaged.

    Attributes:
        samples: Samples averaged into one stored point.
        sample_step_v: The potential step between two samples, in V.
        sample_interval_s: The time between two samples, in seconds.
    """

    samples: int
    sample_step_v: float
    sample_interval_s: float

    @property
    def point_step_v(self) -> float:
        """The potential between two stored points, in V."""
        return self.samples * self.sample_step_v

    @property
    def point_interval_s(self) -> float:
        """The time one stored point is the mean of, in seconds."""
        return self.samples * self.sample_interval_s


class TurnDetector:
    """Says when the potential of a sweep changes direction."""

    def __init__(self) -> None:
        self._last: Optional[float] = None
        self._direction = 0

    def turned(self, potential: Optional[float]) -> bool:
        """Take the next sample's potential; return whether the sweep turned.

        A sample without a potential (a damaged line) or at the potential
        of the one before says nothing about the direction.
        """
        if potential is None or not math.isfinite(potential):
            return False
        last, self._last = self._last, potential
        if last is None or potential == last:
            return False
        direction = 1 if potential > last else -1
        before, self._direction = self._direction, direction
        return before not in (0, direction)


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


def real_cv_step(e_step: float) -> float:
    """Return the potential step the instrument makes for *e_step*, in V."""
    return max(1, round(e_step / CV_POTENTIAL_STEP_V)) * CV_POTENTIAL_STEP_V


def _fits(samples: int, e_step: float) -> bool:
    """Whether *samples* whole steps make points about *e_step* apart."""
    spacing = samples * real_cv_step(e_step / samples)
    return abs(spacing - e_step) <= SPACING_TOLERANCE * e_step


def plan_cv_samples(samples: int, params: Mapping[str, Any]) -> CvSamplePlan:
    """Plan a CV that averages *samples* samples into every stored point.

    Args:
        samples: A whole number of 2 or more.
        params: Complete CV parameters; ``e_step``, ``scan_rate`` and
            ``bw_hz`` are read.

    Raises:
        ValueError: If a step or a scan rate is not a number greater than
            0, if that many whole steps do not make points about ``e_step``
            apart, or if the instrument cannot sample that fast. The
            message says what would do.
    """
    e_step = positive_number(params, "e_step")
    scan_rate = positive_number(params, "scan_rate")
    asked = f"samples_per_point {samples} with e_step {e_step:g} V"
    if not _fits(samples, e_step):
        most = round(e_step * (1 + SPACING_TOLERANCE) / CV_POTENTIAL_STEP_V)
        near = [
            next((n for n in counts if _fits(n, e_step)), None)
            for counts in (
                range(min(samples, most + 1) - 1, 1, -1),
                range(samples + 1, most + 1),
            )
        ]
        hint = " or ".join(str(n) for n in near if n is not None)
        spacing = samples * real_cv_step(e_step / samples)
        raise ValueError(
            f"{asked} cannot be run: the instrument moves in whole steps of "
            f"{CV_POTENTIAL_STEP_V * 1e3:.3f} mV, so {samples} samples make a "
            f"point every {spacing * 1e3:.2f} mV. Use "
            + (f"samples_per_point {hint}, or " if hint else "")
            + f"an e_step of about {spacing:.4f} V."
        )
    step = real_cv_step(e_step / samples)
    interval = step / scan_rate
    least = MIN_SAMPLE_INTERVAL_US / 1e6
    if interval < least * (1 - 1e-9):
        raise ValueError(
            f"{asked} at {scan_rate:g} V/s gives the instrument "
            f"{interval * 1e3:.2f} ms between samples, and it needs at least "
            f"{least:g} s (500 samples a second, the fastest it keeps time "
            "at). Use fewer samples per point or a lower scan_rate."
        )
    bandwidth = params.get("bw_hz")
    if (
        isinstance(bandwidth, (int, float))
        and bandwidth <= _SLOW_BANDWIDTH_HZ
        and interval < _SLOW_SAMPLE_S
    ):
        raise ValueError(
            f"{asked} at {scan_rate:g} V/s needs a sample every "
            f"{interval * 1e3:.2f} ms, and at a bandwidth of 10 Hz the "
            f"instrument takes {_SLOW_SAMPLE_S * 1e3:.1f} ms for one. Use "
            "bw_hz 400; the averaging does the smoothing."
        )
    return CvSamplePlan(samples, step, interval)
