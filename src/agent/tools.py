"""Anthropic tool definitions and dispatch for the embedded agent.

Single source of truth for the agent tool surface: the JSON-schema tool
definitions sent to the Anthropic API, the registry mapping tool names
to async handlers bound to an :class:`src.agent.engine_adapter.
EngineAdapter`, and the :func:`dispatch_tool` entry point the agent
loop calls to execute a tool.

Design rules (blueprint constraints):

* Importable with NO API key and NO network access -- this module never
  imports ``anthropic`` and performs no I/O at import time.
* Tool results are compact JSON strings; raw data arrays are never
  serialized (the adapter already returns small summary dicts).
* Handler failures NEVER raise into the agent loop: :func:`dispatch_tool`
  converts unknown tools and handler exceptions into
  ``(error_json, is_error=True)`` pairs.
* Batch 3 seam: analysis tools register through
  :meth:`ToolRegistry.register` (or the ``extra_tools`` argument of
  :func:`build_registry`) without touching this file.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
from typing import Any, Awaitable, Callable, Iterable, Optional, Union

from src.agent.analysis_names import ANALYSIS_TOOLS
from src.agent.engine_adapter import EngineAdapter
from src.agent.setup_wiring import (
    SETUP_ARG,
    SetupProvider,
    default_setup_provider,
    list_setups,
    resolve_setup,
    setup_prop,
)
from src.techniques.mains import MAINS_FREQUENCIES
from src.techniques.mains_cancel import (
    CANCEL_TECHNIQUES,
    CANCELS,
    NOT_POSSIBLE,
    NOT_USED,
    cancel_mains,
)
from src.techniques.scripts import (
    ACQUISITION_FRAC_KEY,
    EIS_CURRENT_RANGES,
    EIS_RANGE_MODES,
    RANGE_MODES,
    SAMPLES_PER_POINT_KEY,
    refuse_run_only_params,
    technique_params,
)

logger = logging.getLogger(__name__)

__all__ = [
    "MEASUREMENT_TECHNIQUES",
    "ToolHandler",
    "ToolRegistry",
    "build_registry",
    "build_tool_defs",
    "dispatch_tool",
]

#: Handlers may be plain callables or coroutine functions; both receive
#: the model-supplied input dict and return a JSON-serializable result.
ToolHandler = Callable[[dict[str, Any]], Union[Any, Awaitable[Any]]]

#: Techniques exposed as run_* tools (each maps to EngineAdapter.run_*).
#: Two were retired from the tool surface on 2026-07-28: GEIS (not a
#: measurement this lab runs) and CP (the EmStat Pico has no galvanostat, so
#: a real call can only return "e!4001 unknown command").  Their generators
#: and ``EngineAdapter`` methods remain for programmatic callers and for a
#: future EmStat4/Nexus; re-adding the name here plus its tool def in
#: :func:`build_tool_defs` brings the tool back.
#:
#: SWV joined on 2026-07-29 (Req 15).  It was NOT a technique port: SWV was
#: already hardware-verified in the script generator, the GUI dropdown and
#: the .pssession exporter, and this tuple was the single place it was
#: missing.  Adding a name here is only HALF the change -- ``build_tool_defs``
#: returns a hand-written list, and ``build_registry`` looks up
#: ``defs[f"run_{technique}"]``, so a name without a matching tool def raises
#: ``KeyError`` at registry-build time.
MEASUREMENT_TECHNIQUES = ("cv", "ca", "swv", "dpv", "eis")


# ---------------------------------------------------------------------------
# Schema building blocks
# ---------------------------------------------------------------------------

def _channels_prop() -> dict[str, Any]:
    """Schema for the 1-indexed MUX channel list."""
    return {
        "type": "array",
        "items": {"type": "integer", "minimum": 1, "maximum": 16},
        "minItems": 1,
        "description": (
            "1-indexed MUX16 working-electrode channels to measure, "
            "integers 1-16, e.g. [1, 2]. The channels are visited in "
            "order. Give channels, an electrode_setup, or both (then "
            "channels picks some of the setup's working electrodes)."
        ),
    }


def _mode_prop() -> dict[str, Any]:
    """Schema for the internal wiring label (older callers only)."""
    return {
        "type": "string",
        "enum": ["external", "on_board", "manual"],
        "description": (
            "Internal label kept for older requests; leave it out. The "
            "electrode_setup sets it from the setup; without one it stays "
            "as older requests had it."
        ),
    }


def _re_ce_prop() -> dict[str, Any]:
    """Schema for the per-electrode RE/CE list."""
    return {
        "type": "array",
        "items": {"type": "integer", "minimum": 1, "maximum": 16},
        "description": (
            "Per-electrode RE/CE: one RE/CE position (1-16) per entry in "
            "channels. Left out (and no electrode_setup), every channel "
            "uses the shared reference and counter at position 15. "
            "Every entry 15 or every entry 16 means one shared RE/CE; "
            "otherwise each position must be in 1-14, and the same "
            "list as channels pairs each working electrode with the "
            "RE/CE at its own position. Do not combine with "
            "electrode_setup."
        ),
    }


def _num(description: str) -> dict[str, Any]:
    """Number property with a description."""
    return {"type": "number", "description": description}


def _int(description: str) -> dict[str, Any]:
    """Integer property with a description."""
    return {"type": "integer", "description": description}


def _cr_prop(technique: str | None = None) -> dict[str, Any]:
    """Schema for the current-range SI string.

    EIS runs high-speed pgstat mode 3, whose current-range ladder differs
    from the low-speed (mode-2) one: mode-2 values like 2u/10u/63u are invalid
    in mode 3 and the device returns NO data. So EIS advertises only the
    mode-3 ranges.
    """
    if (technique or "").lower() == "eis":
        ladder = ", ".join(f"'{r}'" for r in EIS_CURRENT_RANGES)
        return {
            "type": "string",
            "description": (
                "Current range (SI-prefixed). In 'static' mode (default) it is "
                "pinned for the whole sweep; in 'auto' mode it is the maximum "
                "(ceiling) range the autoranger steps down from. EIS runs "
                "mode 3 -- use ONLY: "
                f"{ladder} (default '100u'). Mode-2 values such as "
                "'2u'/'10u'/'63u' return no data. The range must exceed the "
                "highest-frequency current or the sweep under-ranges, and a "
                "range far above the current cannot resolve it; the run "
                "result reports per-channel quality and a 'suggested_cr', "
                "which can be LARGER or SMALLER than the range you used. "
                "If unsure of the cell's impedance, start low (e.g. '1u') "
                "and follow 'suggested_cr'."
            ),
        }
    return {
        "type": "string",
        "description": (
            "Maximum current range as an SI-prefixed string, e.g. "
            "'100n', '2u', '8u', '100u', '1m' (default '100u')."
        ),
    }


def _range_mode_prop() -> dict[str, Any]:
    """Schema for the CA current-range mode."""
    return {
        "type": "string",
        "enum": list(RANGE_MODES),
        "description": (
            "Current-range mode. 'auto' (default): the run starts on the "
            "range cr selects and the instrument autoranges between 100 nA "
            "and cr, so the range can change between two points. 'fixed': "
            "the range cr selects is held for the whole run. Use 'fixed' "
            "when a step in the trace at a range switch would hurt, and "
            "set cr at or above the largest current expected: with a "
            "fixed range a larger current overloads instead of moving to "
            "a larger range. Change it only when the user asks, or to "
            "check whether a step in a trace comes from a range switch."
        ),
    }


def _acquisition_frac_prop() -> dict[str, Any]:
    """Schema for the CA acquisition fraction."""
    return {
        "type": "number",
        "description": (
            "Share of each sampling interval in which the instrument "
            "measures: a number greater than 0 and less than 1 "
            "(MethodSCRIPT set_acquisition_frac). Left out, nothing is "
            "sent and the instrument uses its default, 0.25. Mains pickup "
            "averages out when the instrument measures over whole mains "
            "cycles. Measured on an EmStat Pico (2026-12-27, t_interval "
            "0.099 and 0.1): the real measuring time is about 0.893 of "
            "t_interval times this share. So for 60 Hz mains at "
            "t_interval 0.1, 0.373 gives two whole cycles and 0.1866 "
            "gives one cycle; 0.3333 gives 29.8 ms and the default 0.25 "
            "gives 22.3 ms, neither a whole number of cycles. For other "
            "cases: share = cycles / (mains frequency x t_interval x "
            "0.893). On a dry strip 0.373 left under 1 nA of slow wave "
            "where the default left 24 to 57 nA; in buffer at t_interval "
            "0.04835, 0.386 left 1 nA where the default left 46 nA. In a "
            "CV it was checked with points 24 to 97 ms apart. It has not "
            "been measured with 50 Hz mains. A "
            "large share leaves less time for the rest of each "
            "interval and can make the instrument miss its sample times: "
            "after a run with this set, look in range_status for points "
            "with the status timing_not_met. Given without "
            "samples_per_point, it is kept as it is: mains noise cancelling "
            "then adds no fast samples. Set it only when the user asks."
        ),
    }


#: Argument of the run tools that keeps mains hum out. It is worked out here
#: and never becomes a parameter of the run: the run, its files and a saved
#: preset carry the settings it gives.
MAINS_ARG = "mains_hz"

#: What tells the mains frequency the window's switch cancels (None: off).
MainsSwitchReader = Callable[[], Optional[int]]

_MAINS_HOW = {
    "cv": (
        "The instrument then measures over a whole number of mains cycles in "
        "every potential step. How long that is follows from e_step, "
        "scan_rate and the mains frequency, so there is nothing else to "
        "set; e_step, scan_rate and the current range stay as asked, and "
        "'measuring_share' in the result names the time that was used. A "
        "point must last long enough for one "
        "cycle (23.3 ms at 60 Hz, 28 ms at 50 Hz). Every point is then "
        "measured for longer and from earlier in its step than by default, "
        "so more of the charging current can be in it: compare peak "
        "currents, charges and capacitances only between CVs with the same "
        "share. On the instrument, in plain buffer with 60 Hz mains, CVs "
        "from 0.05 to 0.2 V/s at e_step 0.005 and at 0.4 V/s at e_step "
        "0.01 went from 12 to 46 nA of hum to under 1 nA."
    ),
    "ca": (
        "Every stored point is then the mean of many fast samples over a "
        "whole number of mains cycles. It sets samples_per_point and raises "
        "a bw_hz under 400 to 400, which the fast samples need. A request "
        "with its own acquisition_frac keeps that instead, and is refused "
        "when the share does not cover whole mains cycles."
    ),
    "swv": (
        "The hum cancels between the two halves of a pulse when half a "
        "pulse lasts whole mains cycles: at a frequency of 30, 15 or 10 Hz "
        "for 60 Hz mains, and 25 or 12.5 Hz for 50 Hz. A frequency within "
        "5% of one of these is moved to it; any other, such as 25 Hz with "
        "60 Hz mains, is refused, because the peak height changes with the "
        "frequency. On the instrument, with 60 Hz mains and plain buffer, "
        "30 and 10 Hz were free of the hum that 25 Hz showed."
    ),
    "dpv": (
        "The hum cancels between the reading just before the pulse and the "
        "one at its end when the pulse lasts whole mains cycles: t_pulse "
        "0.05 (3 cycles) or 0.0333333 for 60 Hz mains, 0.04 or 0.06 for 50 "
        "Hz. Any other t_pulse is refused, because the peak height changes "
        "with it. On the instrument, with 60 Hz mains, plain buffer and a "
        "t_pulse of 0.05, hum of about 2% of the current was left (4 nA at "
        "150 to 200 nA); SWV at 10 Hz showed under 1 nA there."
    ),
}


def _mains_prop(technique: str) -> dict[str, Any]:
    """Schema for the option that keeps mains hum out of a run."""
    return {
        "type": "integer",
        "enum": [0, *sorted(MAINS_FREQUENCIES)],
        "description": (
            "Mains noise cancelling: the mains frequency, 60 (North America) "
            f"or 50. {_MAINS_HOW[technique]} The result's "
            "'mains_cancelling' says what was changed: always tell the user "
            "the settings that were used. Left out, the window's own Mains "
            "noise cancelling switch decides (60 Hz unless the user or an "
            "earlier mains_hz set something else), and when it is off, "
            "'mains_cancelling' says so; 0 runs without it. Give it when the "
            "user asks for a run without hum or ripple. The run is refused "
            "when no settings near the asked ones do it; the message says "
            "which would. The switch in the window then shows what you gave "
            "here and stays there for every later run, the user's own "
            "included, until it is changed. That holds for 0 too: after a "
            "comparison run with 0, give the next run 60 (or 50) again."
        ),
    }


#: The parameter ``mains_hz`` sets, which a request may not give as well.
_MAINS_SETS = {"ca": SAMPLES_PER_POINT_KEY}


def _apply_mains(
    technique: str, args: dict[str, Any], switch: Optional[int]
) -> tuple[dict[str, Any], Optional[dict[str, Any]]]:
    """Give a run the settings that keep mains hum out, when that is asked.

    ``mains_hz`` in the request wins over the window's switch. Asked for by
    the request, a run that cannot be kept free of hum is refused. Asked for
    by the switch, it runs as requested and the result says so.

    Returns:
        ``(arguments, what was done)``; the second is ``None`` when the
        request says 0, and for a technique it does nothing for.

    Raises:
        ValueError: If ``mains_hz`` is not a frequency offered, comes with
            the parameter it sets, or no settings near the asked ones work;
            or if the request gives a parameter only the run may have.
    """
    args = dict(args)
    refuse_run_only_params(technique, args)
    asked = args.pop(MAINS_ARG, None)
    if asked is None:
        mains_hz = switch
    elif isinstance(asked, bool) or asked not in (0, *MAINS_FREQUENCIES):
        raise ValueError(
            f"{MAINS_ARG} must be one of {[0, *sorted(MAINS_FREQUENCIES)]}; "
            f"got {asked!r}. Nothing was run."
        )
    else:
        mains_hz = asked
        sets = _MAINS_SETS.get(technique)
        if asked and args.get(sets) is not None:
            raise ValueError(
                f"Give {MAINS_ARG} or {sets}, not both: {MAINS_ARG} works it "
                "out. Nothing was run."
            )
    if not mains_hz:
        if asked is not None or technique not in CANCEL_TECHNIQUES:
            return args, None
        return args, {
            MAINS_ARG: 0,
            "set_by": "the window's switch",
            "cancelled": False,
            "changed": {},
            "note": (
                "Mains noise cancelling is off: nothing was changed to keep "
                "mains hum out of this run."
            ),
        }
    settings = cancel_mains(technique, args, mains_hz)
    if settings.state == NOT_USED:
        return args, None
    if asked and settings.state == NOT_POSSIBLE:
        raise ValueError(f"{settings.message} Nothing was run.")
    was = {**technique_params(technique), **args}
    return settings.params, {
        MAINS_ARG: mains_hz,
        "set_by": MAINS_ARG if asked else "the window's switch",
        "cancelled": settings.state == CANCELS,
        "changed": {
            name: {"asked": was.get(name), "used": value}
            for name, value in settings.changed.items()
        },
        "note": settings.message,
    }


def _samples_per_point_prop() -> dict[str, Any]:
    """Schema for the CA samples averaged into one stored point."""
    return {
        "type": "integer",
        "minimum": 2,
        "description": (
            "Number of fast samples the instrument measures for every "
            "stored point: an integer of 2 or more. The mean of each "
            "samples_per_point samples is stored as one point. t_interval "
            "stays the spacing of the stored points and t_run the length "
            "of the run; the instrument is given the interval t_interval / "
            "samples_per_point. Left out, every sample is stored and the "
            "script is unchanged. With t_interval 0.1 and "
            "samples_per_point 50 the instrument samples every 0.002 s and "
            "each stored point is the mean of 100 ms, a whole number of "
            "mains cycles at both 50 Hz (5) and 60 Hz (6), so mains pickup "
            "averages out. Measured on an EmStat Pico on 2026-12-27 with a "
            "dry electrode: a read at 500 samples a second, averaged in "
            "100 ms blocks, left 0.10 nA of scatter on battery power and "
            "0.33 nA with a laptop charger plugged in, where a default "
            "read left 5 to 12 nA. That averaging was done afterwards on "
            "saved fast reads. This setting itself ran on the instrument "
            "the same day with the electrode in liquid (three runs of 60 s, "
            "0.1 s, 50 samples, bw_hz 400, charger in): no sample was late, "
            "and over 40 s the current moved by 1 to 2 nA where a default "
            "read moved by 18 to 21 nA. "
            "Limit: t_interval / samples_per_point >= 0.002 "
            "(500 samples a second arrive on time; at 1000 a second nearly "
            "every sample is late), and samples_per_point must divide "
            "t_interval exactly in whole microseconds. A stored point is "
            "flagged overloaded and carries the status bits "
            "(timing_not_met too) if any of its samples did; its range is "
            "null when its samples were not all on one range. Samples "
            "left over at the end of a run are dropped; 'samples_left_out' "
            "in the result counts them per channel. A t_run that is a "
            "whole number of t_interval leaves none. acquisition_frac, "
            "when also given, applies to each fast sample. It removes "
            "mains pickup only, not slow changes of the cell's own "
            "current. Set it only when the user asks."
        ),
    }


def _bw_prop() -> dict[str, Any]:
    """Schema for the potentiostat bandwidth."""
    return _num("Potentiostat bandwidth in Hz (default 400).")


def _measurement_schema(specific: dict[str, Any]) -> dict[str, Any]:
    """Common measurement schema (channels + wiring) plus *specific* params.

    ``channels`` is not required by the schema because an
    ``electrode_setup`` can supply it; the handler refuses a request that
    gives neither.
    """
    properties: dict[str, Any] = {
        "channels": _channels_prop(),
        SETUP_ARG: setup_prop(),
        "re_ce_channels": _re_ce_prop(),
        "electrode_config_mode": _mode_prop(),
    }
    properties.update(specific)
    return {
        "type": "object",
        "properties": properties,
        "additionalProperties": False,
    }


_RUN_RULES = (
    " The device must be connected and idle: call device_status first "
    "if unsure, and never start while another measurement is running "
    "(call abort_measurement first if the user wants to interrupt). "
    "Waits for completion and returns a compact summary (point counts "
    "per channel, variable names); raw data stays inside the app."
)


# ---------------------------------------------------------------------------
# Tool definitions
# ---------------------------------------------------------------------------

def build_tool_defs() -> list[dict[str, Any]]:
    """Build the Anthropic JSON-schema tool definitions.

    Returns:
        A fresh list of tool definition dicts in the order they are
        presented to the model.  Descriptions are deliberately
        prescriptive about WHEN to call each tool.
    """
    return [
        {
            "name": "run_cv",
            "description": (
                "Run a cyclic voltammetry (CV) measurement on the "
                "EmStat Pico + MUX16. Call this whenever the user asks "
                "to run, start, record, or repeat a CV, voltammogram, "
                "or cyclic potential sweep on one or more channels "
                "(1-16). The potential sweeps e_begin -> e_vertex1 -> "
                "e_vertex2 -> e_begin (all in volts) at scan_rate "
                "(V/s) in e_step (V) increments, repeated n_scans "
                "times. IMPORTANT: the device requires a closed "
                "cycle, so e_vertex2 must equal e_begin; an open "
                "cycle is rejected at script generation on real "
                "hardware. NOISE SCOPE: the result carries a per-channel "
                "'noise' block with a 'ripple_ratio' and 'noise_ok'. To find "
                "clean acquisition settings before the full scan, run a quick "
                "CV over a SMALL potential window (e.g. e_begin=-0.1, "
                "e_vertex1=0.1, e_vertex2=-0.1) and read ripple_ratio; if "
                "it is high (0.02 or more -- usually 50/60 Hz mains "
                "pickup), lower bw_hz (e.g. 400 -> 40) and re-run, driving "
                "ripple_ratio down, then use that bandwidth for the full CV. "
                "MAINS HUM: a CV has only some 10 to 50 points a second, so "
                "hum shows as a SLOW wave ('mains_folding' says at how many "
                "Hz) that ripple_ratio cannot see. 'mains' in each channel's "
                "noise block measures it there: verdict 'elevated' with "
                "ripple_a, its half-height in amperes, makes noise_ok false. "
                "Re-run with mains_hz=60 (or 50), which averages it out; a "
                "low bw_hz only makes it smaller. The verdict of that run "
                "says what is left. 'hidden' and 'not_judged' mean "
                "it could not be looked for, not that it is absent; a sweep "
                "of fewer than about 45 points is not judged."
                + _RUN_RULES
            ),
            "input_schema": _measurement_schema({
                "e_begin": _num(
                    "Start potential in volts (default -0.5). Must "
                    "equal e_vertex2 (closed cycle)."
                ),
                "e_vertex1": _num(
                    "First vertex potential in volts (default 0.5)."
                ),
                "e_vertex2": _num(
                    "Second vertex potential in volts (default -0.5). "
                    "Must equal e_begin (closed cycle)."
                ),
                "e_step": _num(
                    "Potential step in volts (default 0.01)."
                ),
                "scan_rate": _num(
                    "Scan rate in volts per second (default 0.1)."
                ),
                "n_scans": _int(
                    "Number of consecutive scans (default 1)."
                ),
                "t_eq": _num(
                    "Hold at e_begin in seconds on each channel before "
                    "its sweep, nothing recorded (default 0; adds t_eq "
                    "per channel). Use 2 on multichannel runs so a "
                    "freshly connected pad does not spike the first "
                    "point."
                ),
                "cr": _cr_prop(),
                "bw_hz": _bw_prop(),
                MAINS_ARG: _mains_prop("cv"),
            }),
        },
        {
            "name": "run_ca",
            "description": (
                "Run a chronoamperometry (CA) measurement: hold a "
                "fixed potential e_dc (volts) and record current for "
                "t_run seconds, sampling every t_interval seconds. "
                "Call this whenever the user asks for CA, "
                "amperometry, an i-t curve, or to hold a potential "
                "while logging current on channels 1-16. The result "
                "carries 'steady_state': the settled current of every "
                "measured channel (mean over the last half of the "
                "hold). Read steady currents from it; do not export "
                "and analyse each channel just to get them. Each "
                "entry also has overload_points, drift_pct and "
                "near_zero. near_zero true (current under 0.5% of "
                "the range) means no current in this wiring: never "
                "turn it into a resistance; run the wiring check. "
                "The result also carries 'range_status': for every "
                "channel, the current range and the status the "
                "instrument sent with each point, as runs of "
                "[value, consecutive points], with every range switch "
                "and the current step across it. With range_mode "
                "'auto' (default) the instrument may switch range "
                "during the hold, and a switch can put a small step "
                "in the trace; range_mode 'fixed' holds the range "
                "that cr selects, so there is no switch. "
                "'samples_late' is in the result only when the instrument "
                "could not keep t_interval: it counts the late samples per "
                "channel. The times and any charge from the first one on "
                "are then estimates; say so, and use a longer t_interval "
                "or a higher bw_hz. "
                "acquisition_frac (optional) sets the share of each "
                "interval in which the instrument measures; the value "
                "used comes back in 'params', and it is absent there "
                "when the run used the instrument's default. "
                "samples_per_point (optional) makes the instrument take "
                "that many fast samples for every stored point and "
                "stores their mean, which averages mains pickup out; "
                "every count and value in the result is then of the "
                "stored points, t_interval apart."
                + _RUN_RULES
            ),
            "input_schema": _measurement_schema({
                "e_dc": _num(
                    "Applied DC potential in volts (default 0.2)."
                ),
                "t_run": _num(
                    "Total run time in seconds (default 10)."
                ),
                "t_interval": _num(
                    "Sampling interval in seconds (default 0.1): the "
                    "spacing of the stored points, with or without "
                    "samples_per_point."
                ),
                "t_eq": _num(
                    "Equilibration time in seconds (default 0)."
                ),
                "cr": _cr_prop(),
                "bw_hz": _bw_prop(),
                "range_mode": _range_mode_prop(),
                MAINS_ARG: _mains_prop("ca"),
                ACQUISITION_FRAC_KEY: _acquisition_frac_prop(),
                SAMPLES_PER_POINT_KEY: _samples_per_point_prop(),
            }),
        },
        {
            "name": "run_swv",
            "description": (
                "Run a square-wave voltammetry (SWV) measurement on the "
                "EmStat Pico + MUX16. Call this whenever the user asks to "
                "run, start, or repeat an SWV, square-wave scan, or "
                "square-wave voltammogram on one or more channels (1-16), "
                "and PREFER it over run_cv whenever the goal is to detect "
                "or quantify a faradaic peak -- SWV suppresses the "
                "capacitive background that buries small peaks in a CV, so "
                "it is the technique for aptamer / E-AB sensors, trace "
                "analyte detection, and any 'how big is the peak' "
                "question. The potential steps from e_begin to e_end "
                "(volts) in e_step increments, with a square-wave pulse of "
                "half-peak amplitude (volts) applied at frequency (hertz) "
                "on each step; the reported current is the NET current "
                "(forward pulse minus reverse pulse). Use run_cv instead "
                "for redox reversibility, scan-rate studies, surface "
                "cleaning, or electrode characterization. AUTO-RANGE: the "
                "result carries a per-channel 'quality' block plus "
                "'quality_ok' and, when a channel rails the current range "
                "(overload or NaN), a 'suggested_cr' one rung up the "
                "low-speed ladder. If quality_ok is false the peak height "
                "is CLIPPED and must not be reported: re-run the affected "
                "channel(s) at 'suggested_cr' until quality_ok, and STOP "
                "re-ranging when 'rerange_exhausted' is true (still bad at "
                "the largest range -> the fault is the cell or wiring). "
                "After a clean run, chain export_session -> analyze_swv to "
                "get peak potential, peak current and peak SNR -- do not "
                "eyeball a peak from the summary, which carries no raw "
                "data."
                + _RUN_RULES
            ),
            "input_schema": _measurement_schema({
                "e_begin": _num(
                    "Start potential in volts (default -0.5). SWV sweeps "
                    "in ONE direction, so e_begin and e_end may differ "
                    "freely (unlike CV, which needs a closed cycle)."
                ),
                "e_end": _num(
                    "End potential in volts (default 0.5). Keep the "
                    "expected peak well inside [e_begin, e_end]: a peak "
                    "landing on the first or last point cannot be "
                    "measured, only bounded."
                ),
                "e_step": _num(
                    "Potential step in volts (default 0.005). Smaller "
                    "steps resolve the peak better but lengthen the scan."
                ),
                "amplitude": _num(
                    "Square-wave HALF-peak amplitude in volts (default "
                    "0.025, i.e. 25 mV). Larger amplitude raises the peak "
                    "current but broadens the peak."
                ),
                "frequency": _num(
                    "Square-wave frequency in Hz (default 25). Higher "
                    "frequency scans faster and shifts the kinetic "
                    "window; for E-AB / aptamer work the frequency is "
                    "itself the variable being probed."
                ),
                "t_eq": _num(
                    "Hold at e_begin in seconds on each channel before "
                    "its sweep, nothing recorded (default 0; adds t_eq "
                    "per channel). Use 2 on multichannel runs so a "
                    "freshly connected pad does not spike the first "
                    "point."
                ),
                "cr": _cr_prop(),
                "bw_hz": _bw_prop(),
                MAINS_ARG: _mains_prop("swv"),
            }),
        },
        {
            "name": "run_dpv",
            "description": (
                "Run a differential pulse voltammetry (DPV) measurement on "
                "the EmStat Pico + MUX16. Call this when the user asks for "
                "a DPV or a differential pulse scan on one or more channels "
                "(1-16); for a peak without a technique named, use run_swv. "
                "The potential steps from e_begin to e_end (volts) in "
                "e_step increments at scan_rate; at the end of every step a "
                "pulse of e_pulse (volts) is added for t_pulse (seconds). "
                "The reported current is the one at the end of the pulse "
                "minus the one just before it. The pulse must take less "
                "than half of a step: scan_rate below e_step / t_pulse / 2, "
                "or the run is refused before it starts. The result "
                "carries the same 'quality' block as run_swv: if quality_ok "
                "is false the peak is CLIPPED and must not be reported; "
                "re-run at 'suggested_cr' until it is true, and stop when "
                "'rerange_exhausted' is true. After a clean run, chain "
                "export_session -> analyze_swv, which reads a DPV scan the "
                "same way."
                + _RUN_RULES
            ),
            "input_schema": _measurement_schema({
                "e_begin": _num(
                    "Start potential in volts (default -0.5). DPV sweeps in "
                    "ONE direction."
                ),
                "e_end": _num(
                    "End potential in volts (default 0.5). The pulse is "
                    "added on top: the electrode reaches e_end + e_pulse."
                ),
                "e_step": _num("Potential step in volts (default 0.005)."),
                "e_pulse": _num(
                    "Height of the pulse in volts (default 0.05), without a "
                    "sign: it goes in the direction of the scan. Compare it "
                    "with twice the amplitude of an SWV."
                ),
                "t_pulse": _num(
                    "Length of the pulse in seconds (default 0.05)."
                ),
                "scan_rate": _num(
                    "Scan rate in V/s (default 0.04). With e_step it sets "
                    "the time of a step."
                ),
                "t_eq": _num(
                    "Hold at e_begin in seconds on each channel before its "
                    "sweep, nothing recorded (default 0)."
                ),
                "cr": _cr_prop(),
                "bw_hz": _bw_prop(),
                MAINS_ARG: _mains_prop("dpv"),
            }),
        },
        # run_cp was retired from the tool surface on 2026-07-28.  The EmStat
        # Pico has no galvanostat: MethodSCRIPT v1.6 marks meas_loop_cp and
        # set_i unavailable on the Pico, and the device answers
        # "e!4001 unknown command" (bench-confirmed 2026-05-20, the CP task
        # was cancelled on this finding).  Advertising a tool that can only fail
        # invites the agent to burn a turn discovering that.  scripts._gen_cp
        # and EngineAdapter.run_cp are untouched for a future EmStat4/Nexus;
        # restoring the tool means re-adding this definition and "cp" to
        # MEASUREMENT_TECHNIQUES.
        {
            "name": "run_eis",
            "description": (
                "Run a potentiostatic electrochemical impedance "
                "spectroscopy (EIS) measurement: a sinusoidal "
                "perturbation of amplitude e_ac (volts) around DC "
                "bias e_dc (volts), swept from freq_start down to "
                "freq_end (hertz) over n_freq points. Call this "
                "whenever the user asks for EIS, impedance, a "
                "Nyquist or Bode plot, or a frequency sweep on "
                "channels 1-16. RE-RANGING: the result carries a "
                "per-channel 'quality' block plus 'quality_ok'. Each "
                "channel's 'verdict' says what to do when quality_ok is "
                "false. 'underranged' (current railed the range -> overload "
                "or NaN): re-run at 'suggested_cr', a LARGER range (jump "
                "several rungs up if most points are bad). 'range_too_large' "
                "(steady readings, but the AC current is under 0.5% of the "
                "range): the cell is connected; re-run at 'suggested_cr', a "
                "SMALLER range, or with eis_range_mode 'auto'. 'no_current' "
                "(noise, or only a few pF of stray capacitance): the channel "
                "is open in this wiring; there is no 'suggested_cr'; do the "
                "wiring check and do not change the range. STOP re-ranging "
                "when 'rerange_exhausted' is true (still bad at the largest "
                "range -> the fault is the cell/wiring, not the range). "
                "EARLY STOP: a sweep on ONE channel with a pinned range is "
                "stopped after a few points when it cannot give data. The "
                "result is then ok=false with 'stopped_early': true, the "
                "same 'verdict' values, 'median_impedance_ohm' and, for an "
                "open channel, 'stray_capacitance_pf'. This is not a device "
                "error: act on the verdict as above. Sweeps on several "
                "channels and autorange sweeps are not stopped early. If a "
                "run returns ok=false with a device error and you used a "
                "small range, the range was likely far too small: re-run at "
                "the 'suggested_cr' on the error before giving up. Report "
                "only the good sweep."
                + _RUN_RULES
            ),
            "input_schema": _measurement_schema({
                "e_dc": _num(
                    "DC bias potential in volts (default 0)."
                ),
                "e_ac": _num(
                    "AC amplitude in volts (default 0.01)."
                ),
                "freq_start": _num(
                    "Start (highest) frequency in Hz (default 1e5)."
                ),
                "freq_end": _num(
                    "End (lowest) frequency in Hz (default 0.1). The "
                    "low end sets the run time: each point needs "
                    "several periods, so a sweep down to 0.1 Hz takes "
                    "minutes per channel. Raise it when the question "
                    "does not need low frequencies."
                ),
                "n_freq": _int(
                    "Number of frequency points (default 50)."
                ),
                "t_eq": _num(
                    "Equilibration time in seconds (default 0)."
                ),
                "cr": _cr_prop("eis"),
                "eis_range_mode": {
                    "type": "string",
                    "enum": list(EIS_RANGE_MODES),
                    "description": (
                        "Current-range mode for the sweep. 'static' (default) "
                        "PINS 'cr' for the whole sweep -- safer against the "
                        "in-loop range-switch corruption seen on some "
                        "3-electrode cells. 'auto' autoranges from the "
                        "most-sensitive floor UP TO 'cr' as a CEILING (not a "
                        "starting point -- it only steps down from 'cr' as the "
                        "low-frequency current falls), needed for "
                        "high-impedance 2-electrode IDE cells whose "
                        "low-frequency current is far below 'cr' (otherwise a "
                        "scattered/negative -Z'' tail). Prefer 'static' unless "
                        "the low-frequency points come back noisy."
                    ),
                },
            }),
        },
        # run_geis was retired from the tool surface on 2026-07-28 (GEIS is
        # not a measurement this lab runs).  EngineAdapter.run_geis and
        # scripts._gen_geis are untouched, so restoring the tool means
        # re-adding this definition and "geis" to MEASUREMENT_TECHNIQUES.
        {
            "name": "list_ports",
            "description": (
                "Enumerate the serial ports visible on this machine "
                "(device name, description, hardware id). Call this "
                "FIRST whenever the user wants to connect to the "
                "instrument and the port is not already known, or "
                "when a connection attempt failed and you need to "
                "show what is available. Read-only and always safe."
            ),
            "input_schema": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        },
        {
            "name": "connect_device",
            "description": (
                "Open the serial connection to the EmStat Pico on "
                "the given port. Call this when device_status shows "
                "the instrument is not connected and the user wants "
                "to connect or to run a measurement; pick the port "
                "from list_ports if the user did not name one. "
                "Refused while a measurement is running."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "port": {
                        "type": "string",
                        "description": (
                            "Serial port name, e.g. 'COM6' on "
                            "Windows or '/dev/ttyUSB0' on Linux."
                        ),
                    },
                },
                "required": ["port"],
                "additionalProperties": False,
            },
        },
        {
            "name": "disconnect_device",
            "description": (
                "Close the serial connection to the EmStat Pico. "
                "Call this ONLY when the user explicitly asks to "
                "disconnect, release the port, or power down the "
                "setup. Refused while a measurement is running "
                "(abort_measurement first)."
            ),
            "input_schema": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        },
        {
            "name": "device_status",
            "description": (
                "Report the instrument state: connected flag, port, "
                "firmware version, serial number, and whether a "
                "measurement is currently running. It also lists the "
                "electrode setups the person can pick by name "
                "('electrode_setups': key, name and wiring of each), "
                "which the run tools take as electrode_setup. Call this BEFORE "
                "starting any measurement or connect/disconnect, "
                "after finishing one, and whenever the user asks "
                "about the device. Read-only, instant, never "
                "disturbs a running measurement."
            ),
            "input_schema": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        },
        {
            "name": "abort_measurement",
            "description": (
                "Abort the currently running measurement "
                "immediately (cell is switched off safely). Call "
                "this when the user asks to stop, cancel, halt, or "
                "abort a run, or before starting a new measurement "
                "when device_status reports one is still running. "
                "Returns ok=false if nothing was running."
            ),
            "input_schema": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        },
        {
            "name": "export_session",
            "description": (
                "Save the most recent FINISHED measurement to a "
                "PSTrace-compatible .pssession file and return its "
                "absolute path. Call this after a run completes "
                "whenever the user wants the data saved, and as the "
                "FIRST step of characterization: the analyze_* tools "
                "only read .pssession files, so chain run_* -> "
                "export_session -> analyze_* (pass the returned "
                "path). Fails cleanly if a measurement is still "
                "running or none has finished yet."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": (
                            "Optional output file or directory. A "
                            "directory gets an auto-generated "
                            "<technique>_<timestamp>.pssession name; "
                            "omitted entirely, the file goes to "
                            "./agent_exports/."
                        ),
                    },
                },
                "additionalProperties": False,
            },
        },
    ]


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------

class ToolRegistry:
    """Ordered mapping of Anthropic tool definitions to async handlers.

    This is the single source of truth consumed by the agent loop
    (``tools=registry.tool_defs`` on every request, handler lookup in
    :func:`dispatch_tool`).

    Batch 3 seam: analysis tools plug in via :meth:`register` -- either
    directly on a built registry or through the ``extra_tools``
    parameter of :func:`build_registry`.
    """

    def __init__(self) -> None:
        self._defs: list[dict[str, Any]] = []
        self._handlers: dict[str, ToolHandler] = {}

    def register(
        self, tool_def: dict[str, Any], handler: ToolHandler
    ) -> None:
        """Register one tool definition with its handler.

        Args:
            tool_def: Anthropic tool dict with ``name``,
                ``description`` and an object-typed ``input_schema``.
            handler: Callable (sync or async) taking the tool input
                dict and returning a JSON-serializable result.

        Raises:
            ValueError: On a malformed definition, duplicate name, or
                non-callable handler.
        """
        name = tool_def.get("name")
        if not isinstance(name, str) or not name:
            raise ValueError("tool_def requires a non-empty string 'name'.")
        if name in self._handlers:
            raise ValueError(f"Duplicate tool name: {name!r}.")
        if not tool_def.get("description"):
            raise ValueError(f"Tool {name!r} requires a description.")
        schema = tool_def.get("input_schema")
        if not isinstance(schema, dict) or schema.get("type") != "object":
            raise ValueError(
                f"Tool {name!r} input_schema must be a JSON schema "
                "with type 'object'."
            )
        if not callable(handler):
            raise ValueError(f"Handler for tool {name!r} must be callable.")
        self._defs.append(tool_def)
        self._handlers[name] = handler

    @property
    def tool_defs(self) -> list[dict[str, Any]]:
        """Tool definitions in registration order (shallow copy)."""
        return list(self._defs)

    def get(self, name: str) -> Optional[ToolHandler]:
        """Return the handler for *name*, or None when unknown."""
        return self._handlers.get(name)

    def names(self) -> list[str]:
        """Sorted registered tool names."""
        return sorted(self._handlers)

    def __contains__(self, name: object) -> bool:
        return name in self._handlers

    def __len__(self) -> int:
        return len(self._handlers)


def _make_measurement_handler(
    adapter: EngineAdapter,
    technique: str,
    setups: SetupProvider = default_setup_provider,
    mains_switch: MainsSwitchReader = lambda: None,
) -> ToolHandler:
    """Build the async handler for one run_* measurement tool.

    An ``electrode_setup`` name is first replaced by that setup's wiring
    (:func:`src.agent.setup_wiring.resolve_setup`). The flat tool input is
    then split into config keys (``channels``, ``electrode_config_mode``,
    ``re_ce_channels``) and technique parameters, and forwarded to the
    matching ``EngineAdapter.run_*`` coroutine. A request without the
    setup argument is forwarded exactly as before.
    """
    runner = getattr(adapter, f"run_{technique}")

    async def handler(tool_input: dict[str, Any]) -> dict[str, Any]:
        args = dict(tool_input or {})
        if SETUP_ARG in args:
            try:
                args = resolve_setup(args, setups())
            except ValueError as exc:
                return {"ok": False, "technique": technique, "error": str(exc)}
        if args.get("channels") is None:
            return {
                "ok": False,
                "technique": technique,
                "error": (
                    "Give 'channels' (the working electrodes to measure) "
                    f"or '{SETUP_ARG}' (a setup name from device_status); "
                    "nothing was run."
                ),
            }
        channels = args.pop("channels", None)
        mode = args.pop("electrode_config_mode", None)
        re_ce = args.pop("re_ce_channels", None)
        # A model may send null for an option it does not use; that is
        # "not given" (the default), as for electrode_setup. Any other
        # wrong value is refused where the run is built.
        for option in (
            "range_mode", ACQUISITION_FRAC_KEY, SAMPLES_PER_POINT_KEY
        ):
            if option in args and args[option] is None:
                del args[option]
        # What the request itself says about hum goes along with the run, so
        # the window's switch can show it. Left out, the switch stays.
        asked = args.get(MAINS_ARG)
        shown = {} if asked is None else {MAINS_ARG: asked}
        requested = {k: v for k, v in args.items() if k != MAINS_ARG}
        try:
            args, mains = _apply_mains(technique, args, mains_switch())
        except ValueError as exc:
            return {"ok": False, "technique": technique, "error": str(exc)}
        if args != requested:
            shown["asked_params"] = requested
        result = await runner(
            args,
            channels=channels,
            electrode_config_mode=mode,
            re_ce_channels=re_ce,
            **shown,
        )
        if mains is not None and result.get("ok"):
            result = {**result, "mains_cancelling": mains}
        return result

    return handler


def build_registry(
    adapter: EngineAdapter,
    extra_tools: Optional[
        Iterable[tuple[dict[str, Any], ToolHandler]]
    ] = None,
    setups: SetupProvider = default_setup_provider,
    mains_switch: MainsSwitchReader = lambda: None,
) -> ToolRegistry:
    """Build the standard registry bound to *adapter*.

    Args:
        adapter: The :class:`EngineAdapter` the handlers close over
            (real or mock engine behind it).
        extra_tools: Optional ``(tool_def, handler)`` pairs appended
            after the built-in tools -- the Batch 3 analysis tools
            plug in here (or call ``registry.register`` later).
        mains_switch: Returns the mains frequency the window's Mains noise
            cancelling switch is set to, or None for off. Read for every
            run, on the agent's thread.
        setups: Returns the electrode setups that can be picked by name
            (``{key: ElectrodePreset}``), read on every call. The GUI
            passes its own store (built-ins plus the person's saved
            setups); the default is the built-ins only.

    Returns:
        A :class:`ToolRegistry` with the ten built-in tools (plus any
        extras) registered: one ``run_*`` per entry in
        :data:`MEASUREMENT_TECHNIQUES` (currently four), plus
        ``list_ports``, ``connect_device``, ``disconnect_device``,
        ``device_status``, ``abort_measurement`` and ``export_session``.
    """
    defs = {d["name"]: d for d in build_tool_defs()}
    registry = ToolRegistry()

    for technique in MEASUREMENT_TECHNIQUES:
        registry.register(
            defs[f"run_{technique}"],
            _make_measurement_handler(
                adapter, technique, setups, mains_switch
            ),
        )

    async def _list_ports(_tool_input: dict[str, Any]) -> dict[str, Any]:
        return adapter.list_ports()

    async def _connect(tool_input: dict[str, Any]) -> dict[str, Any]:
        port = (tool_input or {}).get("port")
        if not port:
            return {
                "ok": False,
                "error": (
                    "connect_device requires a 'port' string; call "
                    "list_ports to discover available ports."
                ),
            }
        return await adapter.connect_device(str(port))

    async def _disconnect(_tool_input: dict[str, Any]) -> dict[str, Any]:
        return await adapter.disconnect_device()

    async def _status(_tool_input: dict[str, Any]) -> dict[str, Any]:
        status = adapter.device_status()
        try:
            status["electrode_setups"] = list_setups(setups())
        except Exception as exc:  # noqa: BLE001 - status must still answer
            logger.warning("Could not list the electrode setups: %s", exc)
            status["electrode_setups_error"] = str(exc)
        return status

    async def _abort(_tool_input: dict[str, Any]) -> dict[str, Any]:
        return adapter.abort_measurement()

    async def _export(tool_input: dict[str, Any]) -> dict[str, Any]:
        return adapter.export_session((tool_input or {}).get("path"))

    registry.register(defs["list_ports"], _list_ports)
    registry.register(defs["connect_device"], _connect)
    registry.register(defs["disconnect_device"], _disconnect)
    registry.register(defs["device_status"], _status)
    registry.register(defs["abort_measurement"], _abort)
    registry.register(defs["export_session"], _export)

    for tool_def, handler in extra_tools or ():
        registry.register(tool_def, handler)
    return registry


# ---------------------------------------------------------------------------
# Dispatch
# ---------------------------------------------------------------------------

def _dumps(obj: Any) -> str:
    """Compact, deterministic JSON serialization for tool results."""
    return json.dumps(
        obj, separators=(",", ":"), sort_keys=True, default=str
    )


async def dispatch_tool(
    registry: ToolRegistry, name: str, tool_input: Any
) -> tuple[str, bool]:
    """Execute one tool call and return ``(result_json, is_error)``.

    Never raises into the caller: unknown tools and handler exceptions
    are converted into structured error JSON with ``is_error=True``.
    Handlers returning structured failures (``{"ok": false, ...}``)
    also carry ``is_error=True`` so the agent loop emits
    tool_call_error and the model sees an explicit error result
    (engine busy, invalid parameters, ...).

    Args:
        registry: The registry to resolve *name* in.
        name: Tool name from the model's tool_use block.
        tool_input: Tool input dict from the model (None tolerated).

    Returns:
        Tuple of the compact JSON result string and the error flag.
    """
    handler = registry.get(name)
    if handler is None:
        message = (
            f"Unknown tool {name!r}. Available tools: "
            f"{', '.join(registry.names())}."
        )
        logger.warning("dispatch_tool: %s", message)
        return _dumps({"ok": False, "error": message}), True

    if not isinstance(tool_input, dict):
        tool_input = {} if tool_input is None else {"value": tool_input}

    try:
        if name in ANALYSIS_TOOLS:
            # File analysis can plot for seconds and may run during a
            # measurement; on a worker thread it never stalls this loop
            # (progress, Stop, the run's own wait). The handler holds
            # vendor_analysis.PYPLOT_LOCK, so two callers never draw at once.
            result = await asyncio.to_thread(handler, tool_input)
        else:
            result = handler(tool_input)
        if inspect.isawaitable(result):
            result = await result
    except Exception as exc:  # noqa: BLE001 - must not reach the agent loop
        logger.exception("Tool %r raised", name)
        return (
            _dumps({
                "ok": False,
                "error": f"Tool {name!r} failed: "
                         f"{type(exc).__name__}: {exc}",
            }),
            True,
        )

    try:
        # Structured failures from the adapter ({"ok": False, ...}) are
        # flagged as errors so tool cards and the model both see them
        # as failures rather than successful results.
        failed = isinstance(result, dict) and result.get("ok") is False
        return _dumps(result), failed
    except (TypeError, ValueError) as exc:
        logger.exception("Tool %r returned unserializable result", name)
        return (
            _dumps({
                "ok": False,
                "error": (
                    f"Tool {name!r} returned a non-JSON-serializable "
                    f"result: {exc}"
                ),
            }),
            True,
        )
