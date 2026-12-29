"""Say in sentences what the mains check of a CV found, and what to do.

The numbers come from :func:`src.agent.mains_ripple.cv_mains_ripple`.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional

from src.techniques.mains import (
    MAINS_FREQUENCIES,
    cv_mains_samples,
    describe_cv_samples,
)
from src.techniques.scripts import SAMPLES_PER_POINT_KEY


def _remedy(params: Mapping[str, Any], mains_hz: int) -> str:
    """What to do about hum of *mains_hz* in a run with these parameters."""
    try:
        fit = cv_mains_samples(params, mains_hz)
    except ValueError as exc:
        return str(exc)
    whole = (
        f"mains_hz={mains_hz} (every point is then the mean of "
        f"{fit.samples} fast samples over {fit.cycles} whole mains cycle(s), "
        f"at scan_rate {fit.scan_rate:g})"
    )
    used = params.get(SAMPLES_PER_POINT_KEY)
    if used is None:
        return f"To average it out, repeat the run with {whole}."
    cycles = describe_cv_samples(params)["mains_cycles"][str(mains_hz)]
    return (
        f"The run's {used} samples per point cover {cycles:.2f} mains "
        f"cycles, not a whole number: repeat it with {whole}."
    )


def _channels_with(
    per_channel: Mapping[str, Mapping[str, Mapping[str, Any]]],
    mains_hz: int,
    verdict: str,
    reason: Optional[str] = None,
) -> list[str]:
    return [
        channel
        for channel, lines in per_channel.items()
        if lines[str(mains_hz)]["verdict"] == verdict
        and lines[str(mains_hz)].get("reason") == reason
    ]


def mains_note(ripple: Mapping[str, Any], params: Mapping[str, Any]) -> str:
    """Put the result of the mains check into sentences.

    Args:
        ripple: What ``cv_mains_ripple`` returned.
        params: The parameters of the run, for the remedy.
    """
    per_channel, folding = ripple["per_channel"], ripple["folding"]
    if not per_channel or folding is None:
        return ""
    parts = []
    hidden = []
    clean = set(per_channel)
    for hz in MAINS_FREQUENCIES:
        shows = folding[str(hz)]
        for verdict in ("elevated", "small"):
            channels = _channels_with(per_channel, hz, verdict)
            if not channels:
                continue
            clean -= set(channels)
            most = max(per_channel[c][str(hz)]["ripple_a"] for c in channels)
            if verdict == "small":
                parts.append(
                    f"Channel(s) {channels} carry a little {hz} Hz mains "
                    f"pickup, a wave at {shows:g} Hz of at most {most:.2g} A "
                    "half-height, under 0.1% of the current span."
                )
                continue
            parts.append(
                f"Channel(s) {channels} carry {hz} Hz mains pickup. With a "
                f"point every {folding['point_interval_s'] * 1e3:.1f} ms it "
                f"shows as a slow wave at {shows:g} Hz, of up to {most:.2g} "
                "A half-height; it is not the cell's own current. "
                f"{_remedy(params, hz)} Unplug the laptop's charger where "
                "possible. A lower bw_hz makes it smaller but does not "
                "remove it."
            )
        averaged = _channels_with(per_channel, hz, "averaged_out")
        if averaged:
            parts.append(
                f"{hz} Hz mains pickup is averaged out in channel(s) "
                f"{averaged}: every point is the mean of samples over whole "
                "mains cycles."
            )
        if _channels_with(per_channel, hz, "hidden"):
            hidden.append(f"{hz} Hz (at {shows:g} Hz)")
    if hidden:
        parts.append(
            f"At this point rate {' and '.join(hidden)} would show as so "
            "slow a wave that it cannot be told from the curve: no verdict "
            "on it. Another e_step or more points per sweep changes that."
        )
    reasons = {
        "short_sweeps": (
            "too few points per sweep to look for mains pickup (about 45 "
            "are needed)"
        ),
        "point_rate": (
            "the points did not come at the rate asked for, so mains pickup "
            "cannot be looked for"
        ),
        "no_potential": "no potentials, so mains pickup cannot be looked for",
    }
    first = MAINS_FREQUENCIES[0]
    for reason, text in reasons.items():
        channels = _channels_with(per_channel, first, "not_judged", reason)
        if channels:
            clean -= set(channels)
            parts.append(f"Channel(s) {channels}: {text}.")
    clean = [
        c for c in per_channel
        if c in clean
        and any(v["verdict"] == "not_found" for v in per_channel[c].values())
    ]
    if clean:
        looked = " and ".join(
            f"{hz} Hz (at {folding[str(hz)]:g} Hz)"
            for hz in MAINS_FREQUENCIES
            if _channels_with(per_channel, hz, "not_found")
        )
        if looked:
            parts.append(
                f"No mains pickup found in channel(s) {clean}; looked for "
                f"{looked}."
            )
    return " ".join(parts)
