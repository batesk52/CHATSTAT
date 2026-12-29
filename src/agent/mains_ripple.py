"""Find mains hum in a cyclic voltammogram, where sampling has folded it.

A CV point is measured 10 to 50 times a second, so 60 Hz pickup shows as a
slow wave of a few hertz (``src/techniques/mains.py``). The ripple index in
``engine_adapter.cv_noise`` looks at the scatter from point to point and
takes such a wave for part of the curve. This check knows where the wave has
to be: it works out where 60 Hz and 50 Hz fold to for the real point rate
and measures the ripple there.

The curve itself has slow content too, most of it at the current peaks. So
the ripple is measured in short windows inside single sweeps, after a smooth
curve is taken off, and the median over the windows is used: a peak spoils a
few windows, hum is in all of them. The same is measured a little below and
a little above the mains position. Hum is a line and stands out from those
two; the curve's own content does not.
"""

from __future__ import annotations

import math
from typing import Any, Optional

import numpy as np

from src.techniques.mains import (
    MAINS_FREQUENCIES,
    averages_out,
    folded_frequency,
)
from src.techniques.scripts import technique_params

#: Points per window: the preferred, the longest (for a slow wave) and the
#: shortest that still separates a line from its surroundings.
_WINDOW = 64
_LONGEST_WINDOW = 128
_SHORTEST_WINDOW = 32

#: Fewest windows a median is taken over.
_MIN_WINDOWS = 4

#: Degree of the smooth curve taken off each window.
_DEGREE = 4

#: Points left out after each turn of the sweep (the charging current of a
#: reversal is not a smooth curve).
_SKIP_AFTER_TURN = 2

#: How far the folded line may be from where it is expected, as a part of
#: the mains frequency: the mains wanders and the instrument's clock is not
#: exact. In saved CVs the difference was 0.0004.
_FREQUENCY_TOLERANCE = 7e-4

#: Distance of the two comparison frequencies from the line, in turns per
#: window. A line reaches 2 turns to each side with the window used here.
_GUARD = 3.0

#: Slowest wave, in turns per window, that is left whole when the smooth
#: curve is taken off. The lower comparison frequency must not be slower:
#: the surroundings would look too quiet and the curve itself like a line.
_SLOWEST = 2.5

#: A line is there when it is this many times its surroundings. Tried at
#: made-up frequencies, away from the mains and its overtones, in 280 saved
#: CV files: of the 212 places that could be judged none was "elevated", and
#: the 46 called "small" were waves of about 1 nA in CVs at one setting.
_LINE_FACTOR = 3.0

#: Half-height of the ripple, as a part of the current span, from which the
#: trace is called noisy: 0.1%, a wave of about one pixel from top to bottom
#: on a plot 500 pixels high.
_ELEVATED_PART_OF_SPAN = 1e-3

#: The point rate is trusted when the points arrived within this part of
#: the expected interval, and no more than this part of them was flagged
#: "timing not met".
_ARRIVAL_TOLERANCE = 0.10
_LATE_PART = 0.01
_TIMING_NOT_MET = 0x1


def _round(value: float) -> float:
    """Three significant digits: this is an estimate."""
    return float(f"{value:.3g}")


def _split_sweeps(potential: np.ndarray) -> list[slice]:
    """Split a trace where the sweep turns, repeats a point or jumps."""
    step = np.diff(potential)
    size = np.median(np.abs(step[step != 0])) if np.any(step) else 0.0
    regular = (np.abs(step) > 0.5 * size) & (np.abs(step) < 1.5 * size)
    direction = np.where(regular, np.sign(step), 0)
    starts = [0]
    for k in range(1, len(step)):
        if direction[k] != direction[k - 1]:
            starts.append(k if direction[k] != 0 else k + 1)
    ends = [*starts[1:], len(potential)]
    return [slice(a, b) for a, b in zip(starts, ends) if b - a > 1]


def _windows(
    current: np.ndarray, sweeps: list[slice], length: int
) -> np.ndarray:
    """Overlapping windows inside single sweeps, one per row."""
    rows = []
    for sweep in sweeps:
        part = current[sweep][_SKIP_AFTER_TURN:]
        for start in range(0, len(part) - length + 1, max(1, length // 4)):
            window = part[start:start + length]
            if np.isfinite(window).all():
                rows.append(window)
    return np.array(rows).reshape(len(rows), length)


def _amplitudes(windows: np.ndarray, turns: np.ndarray) -> np.ndarray:
    """Median half-height of the ripple at each frequency (turns per point)."""
    length = windows.shape[1]
    k = np.arange(length)
    x = 2.0 * k / (length - 1) - 1.0
    basis, _ = np.linalg.qr(np.vander(x, _DEGREE + 1))
    ripple = windows - (windows @ basis) @ basis.T
    taper = np.hanning(length + 2)[1:-1]
    waves = np.exp(-2j * np.pi * np.outer(k, turns))
    return np.median(
        np.abs((ripple * taper) @ waves) * 2.0 / taper.sum(), axis=0
    )


def _line(
    current: np.ndarray,
    sweeps: list[slice],
    interval: float,
    mains_hz: float,
) -> dict[str, Any]:
    """Measure the ripple where *mains_hz* folds to, and beside it."""
    turns = folded_frequency(mains_hz, interval) * interval
    slack = mains_hz * interval * _FREQUENCY_TOLERANCE
    longest = max(s.stop - s.start for s in sweeps) - _SKIP_AFTER_TURN
    wanted = max(_WINDOW, math.ceil((_GUARD + _SLOWEST + 0.5) / max(turns, 1e-3)))
    length = min(wanted, _LONGEST_WINDOW)
    if longest < length * 4 / 3:
        # Two windows a sweep at least, so that one peak does not decide.
        length = max(_SHORTEST_WINDOW, 3 * longest // 4)
    if longest < length:
        return {"verdict": "not_judged", "reason": "short_sweeps"}
    if turns < slack + (_GUARD + _SLOWEST) / length:
        return {"verdict": "hidden"}
    windows = _windows(current, sweeps, length)
    if len(windows) < _MIN_WINDOWS:
        return {"verdict": "not_judged", "reason": "short_sweeps"}
    count = 2 * math.ceil(slack * length * 4) + 1
    near = turns + np.linspace(-slack, slack, count)
    beside = np.array([-1.0, 1.0]) * (slack + _GUARD / length) + turns
    found = _amplitudes(windows, np.concatenate([near, beside]))
    ripple = float(found[:-2].max())
    background = float(np.sqrt(found[-2] * found[-1]))
    span = float(np.nanmax(current) - np.nanmin(current))
    if ripple < _LINE_FACTOR * background or ripple <= 1e-6 * span:
        verdict = "not_found"
    elif ripple < _ELEVATED_PART_OF_SPAN * span:
        verdict = "small"
    else:
        verdict = "elevated"
    return {
        "verdict": verdict,
        "ripple_a": _round(ripple),
        "background_a": _round(background),
        "separation": _GUARD / length,
    }


def _channel_lines(
    points: list[Any], scan_rate: float, removed: dict[int, bool]
) -> tuple[Optional[float], dict[str, dict[str, Any]]]:
    """Return ``(point interval, {"60": line, "50": line})`` of one channel.

    ``removed`` says for each mains frequency whether every point is a mean
    over whole cycles of it.
    """

    def refused(reason: str) -> dict[str, dict[str, Any]]:
        return {
            str(hz): {"verdict": "not_judged", "reason": reason}
            for hz in MAINS_FREQUENCIES
        }

    potential = np.array(
        [float(p.variables.get("set_potential", math.nan)) for p in points]
    )
    current = np.array([float(p.variables["current"]) for p in points])
    arrival = np.array([float(p.timestamp) for p in points])
    if len(points) < 3 or not np.isfinite(potential).all():
        return None, refused("no_potential")
    moves = np.abs(np.diff(potential))
    if not np.any(moves):
        return None, refused("no_potential")
    interval = float(np.median(moves[moves > 0])) / scan_rate
    sweeps = _split_sweeps(potential)
    late = sum(
        bool((getattr(p, "current_status", None) or 0) & _TIMING_NOT_MET)
        for p in points
    )
    measured = float(
        np.median(
            [
                (arrival[s.stop - 1] - arrival[s.start])
                / (s.stop - s.start - 1)
                for s in sweeps
            ]
        )
    )
    if (
        late > _LATE_PART * len(points)
        or abs(measured - interval) > _ARRIVAL_TOLERANCE * interval
    ):
        return interval, refused("point_rate")

    lines = {
        str(hz): (
            {"verdict": "averaged_out"}
            if removed[hz]
            else _line(current, sweeps, interval, hz)
        )
        for hz in MAINS_FREQUENCIES
    }
    # Two mains frequencies that fold to nearly the same place both see the
    # one line that is there; it belongs to the stronger.
    places = [folded_frequency(hz, interval) * interval for hz in MAINS_FREQUENCIES]
    pair = list(lines.values())
    if all("ripple_a" in line for line in pair) and abs(
        places[0] - places[1]
    ) < max(line["separation"] for line in pair):
        weaker = min(pair, key=lambda line: line["ripple_a"])
        if weaker["verdict"] in ("elevated", "small"):
            weaker["verdict"] = "not_separable"
    for line in pair:
        line.pop("separation", None)
    return interval, lines


def cv_mains_ripple(result: Any) -> dict[str, Any]:
    """Measure folded 60 Hz and 50 Hz pickup in every channel of a CV.

    Args:
        result: The finished ``MeasurementResult`` of a CV.

    Returns:
        ``{"folding": {"point_interval_s", "60": hz, "50": hz} or None,
        "per_channel": {ch: {"60": line, "50": line}}}``. The two numbers
        in ``folding`` are where each mains frequency shows in the curve. A
        line has a ``verdict``:

        * ``"elevated"`` - hum, 0.1% of the current span or more;
        * ``"small"`` - hum, but smaller than that;
        * ``"not_found"`` - nothing there that stands out;
        * ``"averaged_out"`` - every point is the mean of samples over a
          whole number of cycles (``samples_per_point``), which removes it.
          What is left folds to 0 Hz, so this is worked out, not measured;
        * ``"hidden"`` - it folds to so slow a wave that it cannot be told
          from the curve;
        * ``"not_separable"`` - 60 Hz and 50 Hz fold to the same place and
          the other one fits better;
        * ``"not_judged"`` - see ``reason``: ``short_sweeps``,
          ``point_rate`` (the points did not come at the expected rate) or
          ``no_potential``.

        ``ripple_a`` is the half-height of the wave in amperes and
        ``background_a`` the same measured beside it; both are left out
        when nothing was measured.
    """
    params = getattr(result, "params", None) or {}
    try:
        scan_rate = float(
            params.get("scan_rate", technique_params("cv")["scan_rate"])
        )
    except (TypeError, ValueError):
        scan_rate = 0.0
    if not math.isfinite(scan_rate) or scan_rate <= 0:
        return {"folding": None, "per_channel": {}}
    try:
        removed = {hz: bool(averages_out(params, hz)) for hz in MAINS_FREQUENCIES}
    except ValueError:  # settings no run can have
        removed = dict.fromkeys(MAINS_FREQUENCIES, False)

    by_channel: dict[int, list[Any]] = {}
    for point in result.data_points:
        if point.variables.get("current") is not None:
            by_channel.setdefault(int(point.channel), []).append(point)

    folding: Optional[dict[str, float]] = None
    per_channel: dict[str, dict[str, dict[str, Any]]] = {}
    for channel in sorted(by_channel):
        interval, lines = _channel_lines(
            by_channel[channel], scan_rate, removed
        )
        per_channel[str(channel)] = lines
        if folding is None and interval is not None:
            folding = {
                "point_interval_s": round(interval, 6),
                **{
                    str(hz): round(folded_frequency(hz, interval), 2)
                    for hz in MAINS_FREQUENCIES
                },
            }
    return {"folding": folding, "per_channel": per_channel}
