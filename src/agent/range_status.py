"""Current range and status of every point of a CA run, for the run result.

The instrument sends, with each measured current, the range it measured it
on and a status. With autoranging on, the range can change between two
points, and a change can put a small step in the trace. The tool result
holds no raw trace, so this block tells the reader what happened: which
ranges were used, where each switch was and how large the step across it
was, and how many points carried each status flag.

Every point is covered, in a short form: ``range_runs`` and ``status_runs``
list ``[value, number of consecutive points]`` in time order, so the value
of any point can be read back without one entry per point.
"""

from __future__ import annotations

from typing import Any, Optional

from src.comms.reading_metadata import (
    STATUS_BITS,
    STATUS_LEGEND,
    range_info,
)

#: Longest run list and switch list put into a result. A range that hunts
#: could otherwise fill the model's context; the counts stay exact.
MAX_RUNS = 40
MAX_SWITCHES = 20

RANGE_STATUS_NOTE = (
    "Per channel, for the points that carry a current. range_runs and "
    "status_runs list [value, consecutive points] in time order: the range "
    "index and the status bits the instrument sent with each point (status "
    f"bits: {STATUS_LEGEND}); null means it sent none. ranges_seen names "
    "each range index. range_switches lists each change of range: index "
    "and t_s of the first point on the new range (index counts from 0), "
    "and the current just before and at that point, so step_a is the jump "
    "across the switch. When points with no range lie between the two "
    "ranges, the switch is listed once, at the first point on the new range, "
    "and unknown_points_before gives how many points in between had no "
    "range. A step at a switch comes from the instrument, not "
    "from the cell; say so when you report such a trace. underload means "
    "the current was under 4% of the range's converter span: the value is "
    "probably fine, but a smaller range would resolve it better. overload "
    "and timing_not_met mean the point is unreliable. With range_mode "
    "'fixed' the range cannot switch; with 'auto' it can."
)


def _runs(values: list[Any]) -> list[list[Any]]:
    """Run-length encode *values* as ``[value, count]`` pairs."""
    runs: list[list[Any]] = []
    for value in values:
        if runs and runs[-1][0] == value:
            runs[-1][1] += 1
        else:
            runs.append([value, 1])
    return runs


def _capped(runs: list[list[Any]]) -> tuple[list[list[Any]], bool]:
    return runs[:MAX_RUNS], len(runs) > MAX_RUNS


def _channel_entry(points: list[Any]) -> dict[str, Any]:
    """Build one channel's block from its current-carrying points."""
    ranges: list[Optional[int]] = [
        getattr(dp, "current_range", None) for dp in points
    ]
    statuses: list[Optional[int]] = [
        getattr(dp, "current_status", None) for dp in points
    ]
    entry: dict[str, Any] = {
        "points": len(points),
        "points_with_range": sum(1 for r in ranges if r is not None),
        "points_with_status": sum(1 for s in statuses if s is not None),
    }
    if entry["points_with_range"] == 0 and entry["points_with_status"] == 0:
        return entry

    seen: dict[int, int] = {}
    for range_id in ranges:
        if range_id is not None:
            seen[range_id] = seen.get(range_id, 0) + 1
    ranges_seen = []
    for range_id in sorted(seen):
        info = range_info(range_id)
        ranges_seen.append({
            "range_id": range_id,
            "range": info.name if info is not None else None,
            "underload_below_a": (
                info.underload_a if info is not None else None
            ),
            "maximum_a": info.maximum_a if info is not None else None,
            "points": seen[range_id],
        })
    entry["ranges_seen"] = ranges_seen

    range_runs, cut = _capped(_runs(ranges))
    entry["range_runs"] = range_runs
    if cut:
        entry["range_runs_truncated"] = True

    # Each range is compared with the last KNOWN one, so a switch across
    # points that sent no range (an averaged visit across a switch) still
    # counts once, at the first point on the new range.
    switches = []
    last_known: Optional[int] = None
    unknown_since = 0
    for idx, after in enumerate(ranges):
        if after is None:
            if last_known is not None:
                unknown_since += 1
            continue
        before, gap = last_known, unknown_since
        last_known, unknown_since = after, 0
        if before is None or before == after:
            continue
        i_before = points[idx - 1].variables.get("current")
        i_after = points[idx].variables.get("current")
        step = None
        if isinstance(i_before, (int, float)) and isinstance(
            i_after, (int, float)
        ):
            step = i_after - i_before
        switch: dict[str, Any] = {
            "index": idx,
            "t_s": points[idx].timestamp,
            "from_range_id": before,
            "to_range_id": after,
            "current_before_a": i_before,
            "current_at_a": i_after,
            "step_a": step,
        }
        if gap:
            switch["unknown_points_before"] = gap
        switches.append(switch)
    entry["range_switch_count"] = len(switches)
    entry["range_switches"] = switches[:MAX_SWITCHES]
    if len(switches) > MAX_SWITCHES:
        entry["range_switches_truncated"] = True

    counts = {"ok": 0}
    counts.update({name: 0 for _, name in STATUS_BITS})
    for status in statuses:
        if status is None:
            continue
        if status == 0:
            counts["ok"] += 1
        for bit, name in STATUS_BITS:
            if status & bit:
                counts[name] += 1
    entry["status_counts"] = counts
    status_runs, cut = _capped(_runs(statuses))
    entry["status_runs"] = status_runs
    if cut:
        entry["status_runs_truncated"] = True
    return entry


def ca_range_status(
    result: Any,
    channels_requested: list[int],
) -> dict[str, Any]:
    """Summarise the range and status the instrument sent with each point.

    Args:
        result: The finished ``MeasurementResult``.
        channels_requested: Channels the run asked for, so a requested
            channel without data is reported, not omitted.

    Returns:
        ``{"per_channel": {ch: {...}}, "note": str}``. A channel whose
        points carry no metadata (the mock engine, for one) has only
        ``points``, ``points_with_range`` and ``points_with_status``, the
        last two zero, and the note says that nothing was sent.
    """
    by_channel: dict[int, list[Any]] = {}
    for dp in result.data_points:
        if "current" not in dp.variables:
            continue
        by_channel.setdefault(int(dp.channel), []).append(dp)

    per_channel: dict[str, dict[str, Any]] = {}
    channels = sorted(
        set(int(c) for c in channels_requested) | set(by_channel)
    )
    any_metadata = False
    for ch in channels:
        entry = _channel_entry(by_channel.get(ch, []))
        if entry["points_with_range"] or entry["points_with_status"]:
            any_metadata = True
        per_channel[str(ch)] = entry

    note = RANGE_STATUS_NOTE
    if not any_metadata:
        note = (
            "No point of this run carries a range or a status: the "
            "instrument (or the mock engine) sent none. Which range each "
            "point was measured on is not known; do not state one."
        )
    return {"per_channel": per_channel, "note": note}
