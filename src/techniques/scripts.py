"""MethodSCRIPT generator for all electrochemical techniques.

Generates parameterised MethodSCRIPT programs for the EmStat Pico.
Each script follows the template:

    preamble  (pgstat config, current range, cell_on)
    technique (measurement loop with pck_start/pck_add/pck_end)
    postamble (on_finished: cell_off)

Values are formatted with MethodSCRIPT SI prefix notation (e.g.,
``500m`` for 0.5 V). Integer values are suffixed with ``i``.

The public API consists of three functions:

- ``generate(technique, params, channels)`` -- full script lines
- ``supported_techniques()`` -- list of technique keys
- ``technique_params(technique)`` -- default parameters for a technique
"""

from __future__ import annotations

import logging
import math
from fractions import Fraction
from typing import Any

from src.comms.mux import MuxController

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# SI prefix formatting
# ---------------------------------------------------------------------------

# Ordered from largest to smallest magnitude.
_SI_TABLE: list[tuple[str, int]] = [
    ("E", 18),
    ("P", 15),
    ("T", 12),
    ("G", 9),
    ("M", 6),
    ("k", 3),
    (" ", 0),
    ("m", -3),
    ("u", -6),
    ("n", -9),
    ("p", -12),
    ("f", -15),
    ("a", -18),
]


def _format_si(value: float) -> str:
    """Format a float using MethodSCRIPT SI prefix notation.

    MethodSCRIPT values are an INTEGER mantissa followed by an SI prefix
    (``'2565'``, ``'100k'``, ``'500m'``); a decimal point in the mantissa is a
    device syntax error (``'2.565k'`` is rejected with ``e!4004``). This selects
    the most compact prefix that yields a whole-number mantissa, rounding to
    integer units when the value cannot be represented exactly.

    Args:
        value: The numeric value to format.

    Returns:
        String such as ``'500m'``, ``'1'``, ``'2565'``, or ``'-200u'``.

    Examples:
        >>> _format_si(0.5)
        '500m'
        >>> _format_si(0.001)
        '1m'
        >>> _format_si(-0.0002)
        '-200u'
        >>> _format_si(0.0)
        '0m'
        >>> _format_si(2565.0)
        '2565'
        >>> _format_si(100000.0)
        '100k'

    A non-round value keeps full precision via a smaller prefix rather than a
    rejected decimal (``2565.02`` -> ``'2565020m'``).
    """
    if value == 0.0:
        return "0m"

    abs_val = abs(value)

    # Walk prefixes largest -> smallest. Prefer the most compact prefix whose
    # mantissa is a whole number: '2565' (unity) not '2.565k', because the
    # device rejects a decimal point in the mantissa.
    natural_mantissa = None
    natural_pfx = None
    for prefix, exp in _SI_TABLE:
        scaled = abs_val / (10**exp)
        if scaled < 1.0 and exp != -18:
            continue  # prefix too large; mantissa would be < 1
        mantissa = value / (10**exp)
        # Unity prefix: use bare number (no trailing space)
        pfx = "" if prefix == " " else prefix
        if natural_mantissa is None:
            natural_mantissa, natural_pfx = mantissa, pfx
        if abs(mantissa - round(mantissa)) < 1e-9:
            return f"{int(round(mantissa))}{pfx}"

    # No prefix yields an exact integer mantissa. Round rather than emit a
    # device-rejected decimal: for |value| >= 1 round to whole units and
    # re-format (2565.02 -> 2565 -> '2565'); for sub-unit values round the
    # natural 1..1000 mantissa (0.523 -> '523m').
    if abs_val >= 1.0:
        rounded = float(round(value))
        if rounded != value:
            return _format_si(rounded)
    return f"{int(round(natural_mantissa))}{natural_pfx}"


def _indent(lines: list[str]) -> list[str]:
    """Indent MethodSCRIPT lines with two spaces for loop body."""
    return [f"  {line}" for line in lines]


def _format_int(value: int) -> str:
    """Format an integer with the MethodSCRIPT ``i`` suffix.

    Args:
        value: Integer value.

    Returns:
        String like ``'10i'`` or ``'0i'``.
    """
    return f"{value}i"


# ---------------------------------------------------------------------------
# EIS/GEIS current-range ladder (high-speed pgstat mode 3)
# ---------------------------------------------------------------------------

# EIS and GEIS run the potentiostat in HIGH-SPEED mode 3, which exposes a
# DIFFERENT current-range ladder from the low-speed (mode-2) techniques.
# Mode-2 values such as 2u/63u are INVALID in mode 3 and the device returns
# no data, while valid mode-3 ranges (1u/6u/13u/50u/200u/5m) are absent from
# the mode-2 ladder. This is the single source of truth for the mode-3 ranges:
# the GUI dropdown (parameter_form), the agent tool schema (tools), and the
# agent's quality/auto-range summary (engine_adapter) all import it from here
# so they cannot drift. Ordered smallest -> largest (ascending full-scale).
EIS_CURRENT_RANGES: list[str] = [
    "100n", "1u", "6u", "13u", "25u", "50u", "100u", "200u", "1m", "5m",
]

# Low-speed (pgstat mode 2) current-range ladder — CV, CA, SWV and every
# other non-EIS technique. Ordered smallest -> largest (ascending full
# scale). It lived only in the GUI (`parameter_form.CURRENT_RANGES`) until
# 2026-07-29, which put it out of reach of the agent layer; it now sits
# beside the mode-3 ladder in the module that owns mode/range knowledge, and
# the GUI imports it from here. Do NOT re-inline a copy: mode-2 and mode-3
# ladders are genuinely different (2u/63u are mode-2-only, 6u/200u/5m are
# mode-3-only), and two copies of either is how they drift apart.
CURRENT_RANGES: list[str] = [
    "100n", "2u", "4u", "8u", "16u",
    "32u", "63u", "100u", "1m", "10m", "100m",
]

# EIS current-range selection modes (GUI dropdown + agent tool enum). Single
# source of truth so the GUI and agent cannot drift. "static" pins the chosen
# `cr` for the whole sweep; "auto" autoranges from the most-sensitive floor
# (1n) UP TO `cr` as a ceiling, stepping DOWN as the low-frequency current
# falls. Default is "static" (first entry). See `_preamble_eis`.
EIS_RANGE_MODES: list[str] = ["static", "auto"]

# Current-range modes of chronoamperometry (GUI dropdown + agent tool enum),
# the ``range_mode`` parameter. "auto" (first entry, the default) is what
# every low-speed technique has always done: start on `cr` and autorange
# between 100 nA and `cr`. "fixed" holds the range that `cr` selects for the
# whole measurement, so no range switch can put a step in the trace. See
# `_preamble`.
RANGE_MODES: list[str] = ["auto", "fixed"]

#: Techniques that offer ``range_mode``. Only these accept "fixed"; the
#: other low-speed techniques share the preamble but have not been run with
#: a fixed range.
RANGE_MODE_TECHNIQUES = ("ca",)


def validate_range_mode(technique: str, params: Any) -> str:
    """Check the ``range_mode`` parameter and return the mode in effect.

    Called where every run is built (``TechniqueConfig``) and again by
    :func:`generate`, so a wrong value is refused before any script exists
    and never falls back to autoranging without saying so.

    Args:
        technique: Technique identifier (any case).
        params: The technique parameters; a missing key means "auto".

    Returns:
        ``"auto"`` or ``"fixed"``.

    Raises:
        ValueError: If the value is not in :data:`RANGE_MODES`, or is
            "fixed" for a technique outside
            :data:`RANGE_MODE_TECHNIQUES`.
    """
    if not isinstance(params, dict) or "range_mode" not in params:
        return "auto"
    mode = params["range_mode"]
    if not isinstance(mode, str) or mode not in RANGE_MODES:
        raise ValueError(
            f"range_mode must be one of {RANGE_MODES}; got {mode!r}"
        )
    if mode == "fixed" and str(technique).lower() not in RANGE_MODE_TECHNIQUES:
        raise ValueError(
            "range_mode 'fixed' is offered for "
            f"{list(RANGE_MODE_TECHNIQUES)} only; got technique "
            f"{technique!r}"
        )
    return mode


#: The parameter of CA and CV that sets the acquisition fraction:
#: the share of each iteration of the measurement loop in which the
#: converter measures (``set_acquisition_frac``, MethodSCRIPT manual v1.10
#: section 14.16.1; EmStat Pico, MethodSCRIPT 1.3 and later). The manual
#: gives it for measurement loops in general and takes the iteration time
#: from the arguments of the loop: ``t_interval`` for CA, the step over the
#: scan rate for CV (``src/techniques/mains.py``). The key is not in
#: ``_DEFAULTS``: left out, no line is written and the instrument keeps the
#: 0.25 that ``set_pgstat_mode`` sets, so the script is the one the
#: technique has always sent. For CA a person or an agent may give it; for
#: CV only mains noise cancelling sets it (:data:`_RUN_ONLY_PARAMS`).
ACQUISITION_FRAC_KEY = "acquisition_frac"

#: Techniques that accept :data:`ACQUISITION_FRAC_KEY`. The preamble is
#: shared by every low-speed technique, but only these two have a reason to
#: change the fraction so far. Both have been run with it on the instrument
#: (``docs/mains_check.md``).
ACQUISITION_FRAC_TECHNIQUES = ("ca", "cv")

#: Decimal places kept when the fraction is written. The literal is an
#: integer and an SI prefix (``250m`` in the manual's example). The manual
#: gives no limit for the number of digits of such a literal; its integer
#: variables are 32-bit. Six places (``u``) keep the integer to six digits
#: at most, far inside that. One step is then 0.1 microseconds of a 0.1 s
#: interval.
_ACQUISITION_FRAC_DECIMALS = 6

#: The optional CA parameter that averages fast samples into stored points.
#: With ``samples_per_point`` = N the instrument is given the interval
#: ``t_interval / N`` (the only change to the script) and the engine stores
#: the mean of every N samples as one point, so ``t_interval`` stays the
#: spacing of the stored points and ``t_run`` the length of the run. With
#: ``t_interval`` 0.1 and N 50 a stored point is the mean of 100 ms: six
#: mains cycles at 60 Hz and five at 50 Hz, so mains pickup averages out
#: whatever the instrument's own measuring time is. The key is not in
#: ``_DEFAULTS``: left out, the script is the one CA has always sent and
#: nothing is averaged.
SAMPLES_PER_POINT_KEY = "samples_per_point"

#: Techniques that accept :data:`SAMPLES_PER_POINT_KEY`. ``ca_alt_mux`` is
#: not one of them: it has its own ``samples_per_visit``.
SAMPLES_PER_POINT_TECHNIQUES = ("ca",)

#: The shortest interval the instrument is given when samples are averaged,
#: in microseconds (0.002 s). Measured on an EmStat Pico: 500 samples a
#: second arrive on time; at 1000 a second nearly every sample carries the
#: status "timing not met".
MIN_SAMPLE_INTERVAL_US = 2000

#: The optional parameters, in the order the forms show them, each with
#: the techniques that accept it.
_OPTIONAL_PARAMS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (ACQUISITION_FRAC_KEY, ("ca",)),
    (SAMPLES_PER_POINT_KEY, SAMPLES_PER_POINT_TECHNIQUES),
)

#: Parameters a run may carry that nobody is asked for. The share of a CV
#: follows from the mains frequency, the step and the scan rate, so
#: ``mains_cancel.cancel_mains`` works it out when a run starts. No form
#: shows it, no preset keeps it and no tool takes it; the result and the
#: files of the run name the value that was used.
_RUN_ONLY_PARAMS: dict[str, tuple[str, ...]] = {
    "cv": (ACQUISITION_FRAC_KEY,),
}


def optional_params(technique: str) -> tuple[str, ...]:
    """Parameter names a technique accepts that have no default value.

    :func:`technique_params` lists the parameters that are always present
    (the GUI builds one field for each). The names here may be given or
    left out; left out, the script does not change. The GUI builds a field
    for each of these too, one that may be left empty: empty, the key is
    left out (``src/gui/parameter_form.py``).

    Args:
        technique: Technique identifier (any case).

    Returns:
        The optional parameter names; empty for most techniques.
    """
    name = str(technique).lower()
    return tuple(key for key, offered in _OPTIONAL_PARAMS if name in offered)


def run_only_params(technique: str) -> tuple[str, ...]:
    """Parameter names only the application itself adds to a run."""
    return _RUN_ONLY_PARAMS.get(str(technique).lower(), ())


def refuse_run_only_params(technique: str, params: Any) -> None:
    """Refuse a request or a preset that gives such a parameter itself.

    Raises:
        ValueError: Naming the parameter and what to use instead.
    """
    given = [name for name in run_only_params(technique) if name in params]
    if given:
        raise ValueError(
            f"Unknown parameter(s) for technique {technique!r}: {given}. "
            "Mains noise cancelling works that out when a run starts; to "
            "keep mains hum out give the run mains_hz (60 or 50)."
        )


def validate_acquisition_frac(technique: str, params: Any) -> float | None:
    """Check ``acquisition_frac`` and return the fraction that is written.

    Called where every run is built (``TechniqueConfig``) and again by
    :func:`generate`, so a wrong value is refused before any script exists
    and is never replaced by the default without saying so.

    The manual requires a fraction greater than 0 and smaller than 1. The
    value is rounded to six decimal places, the precision of the literal
    in the script, and the rounded value is the one returned.

    Args:
        technique: Technique identifier (any case).
        params: The technique parameters; a missing key means "not set".

    Returns:
        The rounded fraction, or ``None`` when the key is missing (the
        instrument then uses its default, 0.25).

    Raises:
        ValueError: If the value is not a number greater than 0 and less
            than 1 (after rounding), or the technique is outside
            :data:`ACQUISITION_FRAC_TECHNIQUES`.
    """
    if not isinstance(params, dict) or ACQUISITION_FRAC_KEY not in params:
        return None
    value = params[ACQUISITION_FRAC_KEY]
    if str(technique).lower() not in ACQUISITION_FRAC_TECHNIQUES:
        raise ValueError(
            f"{ACQUISITION_FRAC_KEY} is offered for "
            f"{list(ACQUISITION_FRAC_TECHNIQUES)} only; got technique "
            f"{technique!r}"
        )
    refusal = (
        f"{ACQUISITION_FRAC_KEY} must be a number greater than 0 and less "
        f"than 1 (the share of each interval in which the instrument "
        f"measures); got {value!r}. Leave it out for the instrument's "
        "default, 0.25."
    )
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(refusal)
    if not math.isfinite(value):
        raise ValueError(refusal)
    rounded = round(float(value), _ACQUISITION_FRAC_DECIMALS)
    if not 0.0 < rounded < 1.0:
        raise ValueError(refusal)
    return rounded


def format_acquisition_frac(value: float) -> str:
    """Write an acquisition fraction as a MethodSCRIPT literal.

    One third is ``333333u`` and one sixth is ``166667u``; a quarter is
    ``250m``, as in the manual's example. The value is rounded to six
    decimal places first: :func:`_format_si` alone would write one third
    with an 18-digit integer (``333333333333333312a``).

    Args:
        value: A fraction greater than 0 and less than 1.

    Returns:
        The literal, an integer of at most six digits and ``m`` or ``u``.

    Raises:
        ValueError: If *value* is not a usable fraction.
    """
    rounded = validate_acquisition_frac(
        ACQUISITION_FRAC_TECHNIQUES[0], {ACQUISITION_FRAC_KEY: value}
    )
    return _format_si(rounded)


def _si_literal_microseconds(literal: str) -> Fraction:
    """Return the time a ``_format_si`` literal stands for, in microseconds."""
    exponents = {prefix: exp for prefix, exp in _SI_TABLE if prefix != " "}
    exponent = exponents.get(literal[-1:])
    mantissa = literal if exponent is None else literal[:-1]
    return Fraction(int(mantissa)) * Fraction(10) ** ((exponent or 0) + 6)


def _nearest_divisors(total: int, count: int, most: int) -> list[int]:
    """Return the divisors of *total* next below and next above *count*.

    Only values from 2 to *most* count, and the search stops a few
    thousand steps from *count*: the result is a hint in a message.
    """
    reach = 5000
    below = next(
        (
            n
            for n in range(count - 1, max(1, count - reach), -1)
            if total % n == 0
        ),
        None,
    )
    above = next(
        (
            n
            for n in range(count + 1, min(most, count + reach) + 1)
            if total % n == 0
        ),
        None,
    )
    return [n for n in (below, above) if n is not None]


def _sample_plan(technique: str, params: Any) -> tuple[int, int] | None:
    """Check ``samples_per_point``; return ``(N, sample interval in us)``.

    The rule behind :func:`validate_samples_per_point` and
    :func:`sample_interval`; see the first for what is refused.
    """
    key = SAMPLES_PER_POINT_KEY
    if not isinstance(params, dict) or key not in params:
        return None
    value = params[key]
    if str(technique).lower() not in SAMPLES_PER_POINT_TECHNIQUES:
        raise ValueError(
            f"{key} is offered for {list(SAMPLES_PER_POINT_TECHNIQUES)} "
            f"only; got technique {technique!r}"
        )
    whole = isinstance(value, int) or (
        isinstance(value, float) and math.isfinite(value) and value == int(value)
    )
    if isinstance(value, bool) or not whole or value < 2:
        raise ValueError(
            f"{key} must be a whole number of 2 or more (the fast samples "
            f"that are averaged into one stored point); got {value!r}."
        )
    count = int(value)

    default = _DEFAULTS[SAMPLES_PER_POINT_TECHNIQUES[0]]["t_interval"]
    t_interval = params.get("t_interval", default)
    usable = (
        not isinstance(t_interval, bool)
        and isinstance(t_interval, (int, float))
        and math.isfinite(t_interval)
        and t_interval > 0
    )
    if not usable:
        raise ValueError(
            f"{key} needs t_interval to be a number above zero; got "
            f"t_interval {t_interval!r}."
        )
    interval_s = float(t_interval)
    interval_us = round(interval_s * 1e6)
    if not math.isclose(
        interval_s * 1e6, interval_us, rel_tol=1e-9, abs_tol=1e-6
    ):
        raise ValueError(
            f"{key} needs t_interval in whole microseconds; got t_interval "
            f"{interval_s!r} s."
        )

    most = interval_us // MIN_SAMPLE_INTERVAL_US
    if count > most:
        asked = f"{key} {count} with t_interval {interval_s!r} s"
        limit = (
            f"at least {MIN_SAMPLE_INTERVAL_US / 1e6:g} s between samples "
            "(500 samples a second, the fastest the instrument keeps time at)"
        )
        if most < 2:
            raise ValueError(
                f"{asked} cannot be run: averaging needs {limit}, so "
                f"t_interval must be {2 * MIN_SAMPLE_INTERVAL_US / 1e6:g} s "
                "or more."
            )
        raise ValueError(
            f"{asked} gives the instrument {interval_s / count:g} s between "
            f"samples, and it needs {limit}, so the largest {key} for this "
            f"t_interval is {most}."
        )

    if interval_us % count:
        near = _nearest_divisors(interval_us, count, most)
        hint = (
            f"use one that does, for example {' or '.join(map(str, near))}"
            if near
            else "use another t_interval"
        )
        raise ValueError(
            f"{key} {count} does not divide t_interval {interval_s!r} s "
            f"({interval_us} microseconds) into a sample interval of whole "
            f"microseconds; {hint}."
        )
    sample_us = interval_us // count
    if _si_literal_microseconds(_format_si(sample_us / 1e6)) != sample_us:
        # _format_si works on a float: a sample interval of some fourteen
        # digits (months) is not written exactly. No read is that slow;
        # the check keeps the script from ever carrying another interval.
        raise ValueError(
            f"{key} {count} with t_interval {interval_s!r} s gives a sample "
            f"interval of {sample_us} microseconds, which the script cannot "
            "carry exactly; use a t_interval with fewer digits."
        )
    return count, sample_us


def validate_samples_per_point(technique: str, params: Any) -> int | None:
    """Check ``samples_per_point`` and return the number of samples.

    Called where every run is built (``TechniqueConfig``) and again by
    :func:`generate`, so a wrong value is refused before any script exists.

    The value must be an integer of 2 or more; a float is taken only when
    it has no fractional part (``50.0``, as JSON may carry it). The
    instrument is then given ``t_interval / N``, which must be at least
    0.002 s, and ``t_interval`` in whole microseconds must be divisible by
    N, so that the sample interval in the script is exact and N samples
    span ``t_interval`` exactly. ``t_interval`` is read from *params*; a
    missing one is the CA default.

    Args:
        technique: Technique identifier (any case).
        params: The technique parameters; a missing key means "not set".

    Returns:
        N as an ``int``, or ``None`` when the key is missing (every sample
        is then stored, as before).

    Raises:
        ValueError: If the value or its ``t_interval`` breaks a rule above,
            or the technique is outside
            :data:`SAMPLES_PER_POINT_TECHNIQUES`. The message names the
            numbers.
    """
    plan = _sample_plan(technique, params)
    return None if plan is None else plan[0]


def expected_left_over(technique: str, params: Any) -> tuple[int, int] | None:
    """Stored points and left-over samples a whole CA run should give.

    With ``samples_per_point`` a stored point needs N samples. The
    instrument takes one sample per interval for as long as ``t_run``
    lasts; what is left after the last full N is measured but not stored.
    The counts are per channel and come from the two times the script
    carries. A run that is stopped or paused leaves out other numbers.

    Args:
        technique: Technique identifier (any case).
        params: The technique parameters.

    Returns:
        ``(points, left_over)``, or ``None`` without ``samples_per_point``
        or with a ``t_run`` that is not a number (no script can carry it).

    Raises:
        ValueError: As :func:`validate_samples_per_point`.
    """
    plan = _sample_plan(technique, params)
    if plan is None:
        return None
    count, sample_us = plan
    t_run = params.get("t_run", _DEFAULTS[str(technique).lower()]["t_run"])
    if not isinstance(t_run, (int, float)) or not math.isfinite(t_run):
        return None
    # Whole microseconds: a long time can carry its float error into the
    # literal (8388.96 is written 8388959999999999p).
    run_us = round(_si_literal_microseconds(_format_si(t_run)))
    return divmod(max(0, run_us // sample_us), count)


def sample_interval(technique: str, params: Any) -> float:
    """Seconds between two samples the instrument takes in a timed loop.

    This is the interval the script gives the instrument: ``t_interval``,
    or ``t_interval / samples_per_point`` when a CA run averages samples.
    ``_format_si`` rounds some values with many digits (1/300 is written
    ``3m``); the value returned is the one the script carries. Code that
    needs the instrument's rate (not the spacing of the stored points) asks
    here.

    Args:
        technique: Technique identifier (any case).
        params: The technique parameters.

    Raises:
        ValueError: As :func:`validate_samples_per_point`.
    """
    plan = _sample_plan(technique, params)
    if plan is not None:
        return plan[1] / 1e6
    defaults = _DEFAULTS.get(str(technique).lower(), {})
    source = params if isinstance(params, dict) else {}
    t_interval = float(
        source.get("t_interval", defaults.get("t_interval", 0.1))
    )
    return float(_si_literal_microseconds(_format_si(t_interval)) / 10**6)


def next_larger_eis_range(cr: str) -> str | None:
    """Return the next-larger EIS current range above ``cr``, or None.

    Used by the agent layer to suggest a re-range after an under-ranged
    EIS sweep (current railed the pinned range). Steps one rung up the
    mode-3 ladder (:data:`EIS_CURRENT_RANGES`).

    Args:
        cr: The current range that was used (an SI string like ``'1u'``).
            Matching is exact against the mode-3 ladder.

    Returns:
        The next range string up the ladder (e.g. ``'1u'`` -> ``'6u'``),
        or ``None`` when ``cr`` is already the largest range (``'5m'``)
        or is not a recognised mode-3 range (caller should fall back to a
        sensible mid-ladder default such as ``'100u'``).
    """
    try:
        idx = EIS_CURRENT_RANGES.index(str(cr))
    except ValueError:
        return None
    if idx + 1 < len(EIS_CURRENT_RANGES):
        return EIS_CURRENT_RANGES[idx + 1]
    return None


def next_larger_current_range(cr: str) -> str | None:
    """Return the next-larger mode-2 current range above ``cr``, or None.

    The low-speed counterpart of :func:`next_larger_eis_range`, used by the
    agent layer to suggest a re-range after an under-ranged CV/CA/SWV run
    (the current railed the range). Steps one rung up
    :data:`CURRENT_RANGES`.

    Args:
        cr: The current range that was used (an SI string like ``'8u'``).
            Matching is exact against the mode-2 ladder, so a mode-3-only
            value such as ``'6u'`` deliberately does NOT match.

    Returns:
        The next range string up the ladder (e.g. ``'8u'`` -> ``'16u'``),
        or ``None`` when ``cr`` is at or above
        :data:`LARGEST_SUGGESTED_RANGE` (``'1m'``; the list's ``'10m'`` and
        ``'100m'`` are not suggested until measured on the instrument) or
        is not a recognised mode-2 range (caller should fall back to a
        sensible mid-ladder default such as ``'100u'``).
    """
    try:
        idx = CURRENT_RANGES.index(str(cr))
    except ValueError:
        return None
    if idx >= CURRENT_RANGES.index(LARGEST_SUGGESTED_RANGE):
        return None
    if idx + 1 < len(CURRENT_RANGES):
        return CURRENT_RANGES[idx + 1]
    return None


#: The largest low-speed range a re-range hint suggests, for every mode-2
#: technique (CV, CA, SWV). The list goes on to 10m and 100m, but the
#: instrument's top range is 5 mA and what it does with a 10m request in
#: low-speed mode has not been measured, so no hint points past 1m. Raise
#: this here, in one place, only after measuring 10m on the instrument.
LARGEST_SUGGESTED_RANGE = "1m"


def at_top_of_suggested_ranges(cr: str) -> bool:
    """True when *cr* is at or above :data:`LARGEST_SUGGESTED_RANGE`.

    A run there that still overloads has no next range to try, so the
    re-range hint must say stop (``rerange_exhausted``).
    """
    text = str(cr)
    if text not in CURRENT_RANGES:
        return False
    return CURRENT_RANGES.index(text) >= CURRENT_RANGES.index(
        LARGEST_SUGGESTED_RANGE
    )


# ---------------------------------------------------------------------------
# Default parameters per technique
# ---------------------------------------------------------------------------

_DEFAULTS: dict[str, dict[str, Any]] = {
    "lsv": {
        "t_eq": 0.0,
        "e_begin": -0.5,
        "e_end": 0.5,
        "e_step": 0.01,
        "scan_rate": 0.1,
        "cr": "100u",
        "bw_hz": 400,
    },
    "dpv": {
        "t_eq": 0.0,
        "e_begin": -0.5,
        "e_end": 0.5,
        "e_step": 0.005,
        "e_pulse": 0.05,
        "t_pulse": 0.05,
        "scan_rate": 0.04,
        "cr": "100u",
        "bw_hz": 400,
    },
    "swv": {
        "t_eq": 0.0,
        "e_begin": -0.5,
        "e_end": 0.5,
        "e_step": 0.005,
        "amplitude": 0.025,
        "frequency": 25.0,
        "cr": "100u",
        "bw_hz": 400,
    },
    "npv": {
        "t_eq": 0.0,
        "e_begin": -0.5,
        "e_end": 0.5,
        "e_step": 0.01,
        "e_pulse": 0.05,
        "t_pulse": 0.05,
        "t_base": 0.5,
        "cr": "100u",
        "bw_hz": 400,
    },
    "acv": {
        "t_eq": 0.0,
        "e_begin": -0.5,
        "e_end": 0.5,
        "e_step": 0.005,
        "amplitude": 0.01,
        "frequency": 50.0,
        "cr": "100u",
        "bw_hz": 400,
    },
    "cv": {
        "t_eq": 0.0,
        "e_begin": -0.5,
        "e_vertex1": 0.5,
        "e_vertex2": -0.5,
        "e_step": 0.01,
        "scan_rate": 0.1,
        "n_scans": 1,
        "cr": "100u",
        "bw_hz": 400,
    },
    "ca": {
        "t_eq": 0.0,
        "e_dc": 0.2,
        "t_run": 10.0,
        "t_interval": 0.1,
        "cr": "100u",
        "bw_hz": 400,
        "range_mode": "auto",
    },
    "fca": {
        "t_eq": 0.0,
        "e_dc": 0.2,
        "t_run": 10.0,
        "t_interval": 0.1,
        "cr": "100u",
        "bw_hz": 400,
    },
    "cp": {
        "t_eq": 0.0,
        "i_dc": 0.0001,
        "t_run": 10.0,
        "t_interval": 0.1,
        "cr": "100u",
        "bw_hz": 400,
    },
    "ocp": {
        "t_eq": 0.0,
        "t_run": 60.0,
        "t_interval": 1.0,
        "bw_hz": 400,
    },
    "eis": {
        "t_eq": 0.0,
        "e_dc": 0.0,
        "e_ac": 0.01,
        "freq_start": 100000.0,
        "freq_end": 0.1,
        "n_freq": 50,
        "cr": "100u",
        "eis_range_mode": "static",
    },
    "geis": {
        "t_eq": 0.0,
        "i_dc": 0.0,
        "i_ac": 0.00001,
        "freq_start": 100000.0,
        "freq_end": 0.1,
        "n_freq": 50,
        "cr": "100u",
    },
    "pad": {
        "e_cond": -0.2,
        "t_cond": 0.5,
        "e_dep": -0.5,
        "t_dep": 5.0,
        "e_eq": -0.2,
        "t_eq": 1.0,
        "e_begin": -0.5,
        "e_end": 0.5,
        "e_step": 0.005,
        "e_pulse": 0.05,
        "t_pulse": 0.05,
        "scan_rate": 0.05,
        "cr": "100u",
        "bw_hz": 400,
    },
    "lsp": {
        "t_eq": 0.0,
        "e_begin": -0.5,
        "e_end": 0.5,
        "e_step": 0.01,
        "scan_rate": 0.1,
        "cr": "100u",
        "bw_hz": 400,
    },
    "fcv": {
        "t_eq": 0.0,
        "e_begin": -0.5,
        "e_vertex1": 0.5,
        "e_vertex2": -0.5,
        "e_step": 0.01,
        "scan_rate": 1.0,
        "n_scans": 1,
        "cr": "100u",
        "bw_hz": 400,
    },
    # MUX round-robin (continuous mode)
    "ca_alt_mux": {
        "t_eq": 0.0,
        "e_dc": 0.2,
        "t_run": 300.0,
        "t_interval": 0.1,
        "settle_time": 0.1,
        # samples_per_visit > 1 acquires N samples per channel per round
        # and averages them in the engine. Acts as a built-in anti-alias
        # filter (box-car) for stirrer-induced periodic noise.
        "samples_per_visit": 1,
        "cr": "100u",
        "bw_hz": 400,
    },
}

# ---------------------------------------------------------------------------
# Technique script builders
# ---------------------------------------------------------------------------


def _preamble(params: dict[str, Any]) -> list[str]:
    """Build the standard script preamble.

    Configures both potentiostat channels (chan 1 off, chan 0 in
    potentiostatic mode), sets current range, then turns cell on.
    The dual-channel setup is required for MUX16 operation.

    The ``set_max_bandwidth`` line is parameterised via ``bw_hz``
    (default 400 Hz) so callers can sweep the mode-2 bandwidth
    setting without code edits. Mode-3 preambles (``_preamble_eis``
    and ``_preamble_galvano``) remain hardcoded at 200 kHz for
    control-loop stability and must NOT use this parameter.

    ``range_mode`` (:data:`RANGE_MODES`) picks the current-range policy:

    * ``"auto"`` (the default, and what a missing key means) -- start on
      the range ``cr`` selects and autorange between 100 nA and ``cr``
      (``set_autoranging 100n {cr}``). The lines are exactly the ones
      this preamble has always written.
    * ``"fixed"`` -- hold that range for the whole measurement
      (``set_autoranging {cr} {cr}``; equal minimum and maximum disable
      autoranging, MethodSCRIPT manual v1.8 section 14.13.5). It differs
      from "auto" in that one argument only, so a comparison of the two
      changes one thing. A current above the range then overloads instead
      of moving to a larger range.

    The manual marks ``set_cr`` and the two-argument ``set_autoranging``
    as deprecated but supported (it gives ``set_range ba`` and
    ``set_autoranging ba`` as the newer forms). They are kept here so the
    default script stays byte for byte what has been run on the
    instrument.

    ``acquisition_frac`` (:data:`ACQUISITION_FRAC_KEY`, CA and CV) adds one
    line, ``set_acquisition_frac {fraction}``, directly after
    ``set_pgstat_mode 2``: that command sets the fraction back to 0.25, so
    the line has to follow it (manual v1.10 section 14.16.1). Without the
    key no line is written. The fraction stays in force for every channel
    of the run, because the mode is set once.
    """
    lines: list[str] = []
    lines.append("e")
    cr = params.get("cr", "100u")
    bw = _format_si(params.get("bw_hz", 400))
    lines.append("var p")
    lines.append("var c")
    lines.append("set_pgstat_chan 1")
    lines.append("set_pgstat_mode 0")
    lines.append("set_pgstat_chan 0")
    lines.append("set_pgstat_mode 2")
    if params.get(ACQUISITION_FRAC_KEY) is not None:
        frac = format_acquisition_frac(params[ACQUISITION_FRAC_KEY])
        lines.append(f"set_acquisition_frac {frac}")
    lines.append(f"set_max_bandwidth {bw}")
    lines.append("set_pot_range -1 1")
    lines.append(f"set_cr {cr}")
    if params.get("range_mode", "auto") == "fixed":
        lines.append(f"set_autoranging {cr} {cr}")
    else:
        lines.append(f"set_autoranging 100n {cr}")
    lines.append("cell_on")
    return lines


#: Techniques whose ``t_eq`` wait is emitted INSIDE the technique body
#: rather than by :func:`generate`, so it lands after the MUX has actually
#: selected the target channel.  See :func:`_gen_eis`.
_SELF_EQUILIBRATING = ("eis",)

#: Sweep techniques whose ``t_eq`` is a hold AT ``e_begin`` on each channel,
#: inside the technique body (after the MUX selects the channel). Without
#: it the MUX connects a pad that has been floating and the sweep steps it
#: straight to ``e_begin``: the double layer charges in the first sample,
#: which reads as an overload on every channel after the first, even on the
#: largest range. A wait placed before the MUX loop would hold the wrong
#: channel, at whatever potential the cell was left.
_HOLD_AT_E_BEGIN = ("lsv", "dpv", "swv", "npv", "acv", "cv")


def start_hold_lines(e_begin: Any, t_eq: float) -> list[str]:
    """Lines that hold the selected channel at *e_begin* for *t_eq* s.

    Nothing is measured during the hold, so the charging current of a
    freshly connected pad passes before the first recorded point.
    """
    return [f"set_e {_format_si(e_begin)}", f"wait {_format_si(t_eq)}"]


def _preamble_eis(params: dict[str, Any]) -> list[str]:
    """Build preamble for EIS (high-speed mode required).

    Current-range policy is selectable via ``eis_range_mode``
    (``"static"`` | ``"auto"``):

    * ``"static"`` (default) -- PIN the range for the whole sweep
      (``set_autoranging ba {cr} {cr}``, min==max disables autoranging per
      MethodSCRIPT v1.6 sec 14.50). In-loop range switching corrupts EIS on
      FW 1.6.01 for some cells -- the low-frequency Nyquist arc reverses/breaks
      and Z' goes negative (3-electrode, bench 2026-06-20). ``{cr}`` is held for
      the whole sweep and must be chosen so the highest-frequency current does
      not overload.
    * ``"auto"`` -- real autoranging from the most-sensitive floor (``1n``) up
      to ``{cr}`` as the CEILING (``set_autoranging ba 1n {cr}``). ``{cr}`` is
      the max range here, not a starting point: the autoranger only steps DOWN
      from it as the current falls. A single pinned range is badly mismatched to
      the multi-decade |Z| span of a real sweep: e.g. a high-impedance IDE runs
      ~73 uA at 100 kHz down to ~70 nA at low frequency, so a pinned 100u range
      reads the low-frequency points at <0.1% of full scale, burying them in
      quantization noise (the scattered/negative -Z'' tail). Autoranging
      restores low-frequency SNR. This is the original pre-PR#18 behaviour,
      restored as a selectable mode for 2-electrode IDE work (validated clean,
      FW 1.6.01).
    """
    lines: list[str] = []
    lines.append("e")
    cr = params.get("cr", "100u")
    autorange = str(params.get("eis_range_mode", "static")).lower() == "auto"
    lines.append("var p")
    lines.append("var c")
    lines.append("set_pgstat_chan 1")
    lines.append("set_pgstat_mode 0")
    lines.append("set_pgstat_chan 0")
    lines.append("set_pgstat_mode 3")  # high speed for EIS
    lines.append("set_max_bandwidth 200k")
    lines.append("set_range_minmax da 0 0")
    lines.append(f"set_range ba {cr}")
    if autorange:
        lines.append(f"set_autoranging ba 1n {cr}")
    else:
        lines.append(f"set_autoranging ba {cr} {cr}")
    lines.append("cell_on")
    return lines


def _preamble_galvano(
    params: dict[str, Any], pin: bool = False
) -> list[str]:
    """Build preamble for galvanostatic techniques (CP, GEIS).

    Configures chan 1 off, chan 0 in galvanostatic mode. ``pin=True`` (GEIS)
    disables current autoranging (``set_autoranging ba {cr} {cr}``, min==max)
    like EIS -- GEIS runs high-speed mode 3, where in-loop range switching
    corrupts the spectrum on FW 1.6.01; CP keeps bounded autoranging.
    """
    lines: list[str] = []
    lines.append("e")
    cr = params.get("cr", "100u")
    lines.append("var p")
    lines.append("var c")
    lines.append("set_pgstat_chan 1")
    lines.append("set_pgstat_mode 0")
    lines.append("set_pgstat_chan 0")
    lines.append("set_pgstat_mode 3")
    lines.append("set_max_bandwidth 200k")
    lines.append("set_range_minmax da 0 0")
    lines.append(f"set_range ba {cr}")
    if pin:
        lines.append(f"set_autoranging ba {cr} {cr}")
    else:
        lines.append(f"set_autoranging ba 100n {cr}")
    lines.append("cell_on")
    return lines


def _preamble_geis(params: dict[str, Any]) -> list[str]:
    """GEIS preamble: galvanostatic mode with the current range PINNED.

    GEIS runs mode 3 like EIS and inherits the same in-loop autoranging
    corruption, so the range is pinned. NOT yet hardware-validated (see
    :func:`_gen_geis`); pinning is strictly safer than autoranging.
    """
    return _preamble_galvano(params, pin=True)


def _preamble_ocp() -> list[str]:
    """Build preamble for OCP (no cell_on, open circuit).

    Configures chan 1 off, chan 0 in high-impedance mode.
    """
    lines: list[str] = []
    lines.append("e")
    lines.append("var p")
    lines.append("var c")
    lines.append("set_pgstat_chan 1")
    lines.append("set_pgstat_mode 0")
    lines.append("set_pgstat_chan 0")
    lines.append("set_pgstat_mode 2")
    return lines


def _postamble() -> list[str]:
    """Build the standard script postamble with safety cell_off."""
    return [
        "on_finished:",
        "  cell_off",
    ]


def _pck_voltammetry() -> list[str]:
    """Packet config for voltammetric techniques (potential + current)."""
    return [
        "pck_start",
        "pck_add p",
        "pck_add c",
        "pck_end",
    ]


def _pck_amperometry() -> list[str]:
    """Packet config for amperometric techniques (time + current)."""
    return [
        "pck_start",
        "pck_add p",
        "pck_add c",
        "pck_end",
    ]


def _pck_potentiometry() -> list[str]:
    """Packet config for potentiometric techniques (time + potential)."""
    return [
        "pck_start",
        "pck_add p",
        "pck_add c",
        "pck_end",
    ]


def _pck_eis() -> list[str]:
    """Packet config for EIS — uses 3 variables (h, r, j)."""
    return [
        "pck_start",
        "pck_add h",
        "pck_add r",
        "pck_add j",
        "pck_end",
    ]


# ---------------------------------------------------------------------------
# Individual technique generators
# ---------------------------------------------------------------------------


def _gen_lsv(params: dict[str, Any]) -> list[str]:
    """Generate meas_loop_lsv script body."""
    e_begin = _format_si(params.get("e_begin", -0.5))
    e_end = _format_si(params.get("e_end", 0.5))
    e_step = _format_si(params.get("e_step", 0.01))
    scan_rate = _format_si(params.get("scan_rate", 0.1))
    lines: list[str] = []
    lines.append(
        f"meas_loop_lsv p c {e_begin} {e_end} {e_step} {scan_rate}"
    )
    lines.extend(_indent(_pck_voltammetry()))
    lines.append("endloop")
    return lines


#: One potential step of the instrument, in volts (``mains`` holds how it was
#: measured; it imports nothing from here, and this module nothing from it).
_DAC_STEP_V = 0.53724e-3


def _validate_dpv_pulse(params: dict[str, Any]) -> None:
    """Refuse a DPV pulse that takes more than half of a potential step.

    The EmStat Pico answers such a script with an error (MethodSCRIPT manual
    v1.6 section 14.35: the scan rate must be lower than ``e_step / t_pulse
    / 2``). The instrument rounds ``e_step`` to whole steps of 0.53724 mV,
    so the time of a step is worked out from the smaller of the two.

    The same section takes the height of the pulse without a sign.

    Raises:
        ValueError: If the pulse does not fit, with a scan rate that does,
            or if one of the values is not larger than 0.
    """
    e_step = float(params.get("e_step", 0.005))
    e_pulse = float(params.get("e_pulse", 0.05))
    t_pulse = float(params.get("t_pulse", 0.05))
    scan_rate = float(params.get("scan_rate", 0.04))
    if min(e_step, e_pulse, t_pulse, scan_rate) <= 0:
        raise ValueError(
            "E step, E pulse, t pulse and Scan rate of a DPV must be larger "
            "than 0. Give the step and the pulse without a sign: both go in "
            "the direction of the scan, from E begin to E end."
        )
    real_step = max(1, round(e_step / _DAC_STEP_V)) * _DAC_STEP_V
    fastest = min(e_step, real_step) / t_pulse / 2
    if scan_rate >= fastest:
        raise ValueError(
            f"The DPV pulse is too long for this scan: {t_pulse * 1e3:g} ms "
            f"must be less than half of the time of one step "
            f"({min(e_step, real_step) / scan_rate * 1e3:.0f} ms). Use a scan "
            f"rate under {fastest:.4f} V/s, a shorter pulse or a larger step."
        )


def _gen_dpv(params: dict[str, Any]) -> list[str]:
    """Generate meas_loop_dpv script body."""
    _validate_dpv_pulse(params)
    e_begin = _format_si(params.get("e_begin", -0.5))
    e_end = _format_si(params.get("e_end", 0.5))
    e_step = _format_si(params.get("e_step", 0.005))
    e_pulse = _format_si(params.get("e_pulse", 0.05))
    t_pulse = _format_si(params.get("t_pulse", 0.05))
    scan_rate = _format_si(params.get("scan_rate", 0.04))
    lines: list[str] = []
    lines.append(
        f"meas_loop_dpv p c {e_begin} {e_end} {e_step}"
        f" {e_pulse} {t_pulse} {scan_rate}"
    )
    lines.extend(_indent(_pck_voltammetry()))
    lines.append("endloop")
    return lines


def _gen_swv(params: dict[str, Any]) -> list[str]:
    """Generate meas_loop_swv script body."""
    e_begin = _format_si(params.get("e_begin", -0.5))
    e_end = _format_si(params.get("e_end", 0.5))
    e_step = _format_si(params.get("e_step", 0.005))
    amplitude = _format_si(params.get("amplitude", 0.025))
    frequency = _format_si(params.get("frequency", 25.0))
    lines: list[str] = []
    lines.append(
        f"meas_loop_swv p c f r {e_begin} {e_end} {e_step}"
        f" {amplitude} {frequency}"
    )
    lines.extend(_indent(_pck_voltammetry()))
    lines.append("endloop")
    return lines


def _gen_npv(params: dict[str, Any]) -> list[str]:
    """Generate meas_loop_npv script body."""
    e_begin = _format_si(params.get("e_begin", -0.5))
    e_end = _format_si(params.get("e_end", 0.5))
    e_step = _format_si(params.get("e_step", 0.01))
    e_pulse = _format_si(params.get("e_pulse", 0.05))
    t_pulse = _format_si(params.get("t_pulse", 0.05))
    t_base = _format_si(params.get("t_base", 0.5))
    lines: list[str] = []
    lines.append(
        f"meas_loop_npv p c {e_begin} {e_end} {e_step}"
        f" {e_pulse} {t_pulse} {t_base}"
    )
    lines.extend(_indent(_pck_voltammetry()))
    lines.append("endloop")
    return lines


def _gen_acv(params: dict[str, Any]) -> list[str]:
    """Generate meas_loop_acv script body."""
    e_begin = _format_si(params.get("e_begin", -0.5))
    e_end = _format_si(params.get("e_end", 0.5))
    e_step = _format_si(params.get("e_step", 0.005))
    amplitude = _format_si(params.get("amplitude", 0.01))
    frequency = _format_si(params.get("frequency", 50.0))
    lines: list[str] = []
    lines.append(
        f"meas_loop_acv p c {e_begin} {e_end} {e_step}"
        f" {amplitude} {frequency}"
    )
    lines.extend(_indent(_pck_voltammetry()))
    lines.append("endloop")
    return lines


def _validate_cv_cycle(params: dict[str, Any]) -> None:
    """Validate that a CV sweep forms a closed cycle.

    The EmStat Pico runs the cyclic sweep ``e_begin → e_vertex1 →
    e_vertex2 → e_begin``, so the return vertex (``e_vertex2``) must
    equal ``e_begin``. An open cycle is rejected by the firmware with
    the generic ``!0007`` (invalid-parameter) error pointing only at
    the ``meas_loop_cv`` line, which is hard to diagnose — so we fail
    loudly here instead. Hardware-confirmed 2026-05-31.

    Args:
        params: Technique parameters; ``e_begin`` and ``e_vertex2``
            fall back to the CV defaults if absent.

    Raises:
        ValueError: If ``e_begin`` and ``e_vertex2`` differ.
    """
    e_begin = float(params.get("e_begin", -0.5))
    e_vertex2 = float(params.get("e_vertex2", -0.5))
    if e_begin != e_vertex2:
        raise ValueError(
            f"E begin and E vertex 2 must match! CV requires a closed "
            f"cycle (E begin = E vertex 2). Got E begin = {e_begin} V, "
            f"E vertex 2 = {e_vertex2} V."
        )


def _gen_cv(params: dict[str, Any]) -> list[str]:
    """Generate meas_loop_cv script body.

    For ``n_scans > 1`` we unroll the scans in Python (N copies of the
    meas_loop_cv block) rather than wrapping in a device-side ``loop n``.
    Why: firmware espico1601 does not iterate the outer compact MUX loop
    (``loop i <= e``) when a nested counted ``loop n < Ni`` sits inside
    it — only the first channel runs, then the script ends. Diagnosed
    2026-05-17 via marker-log capture. The compact MUX wrap folds the
    channel dimension into a single device-side loop, so script length
    scales with N only (not N × channels) and the buffer-overflow
    concern that originally motivated the device-side wrap is avoided.
    """
    _validate_cv_cycle(params)
    e_begin = _format_si(params.get("e_begin", -0.5))
    e_vertex1 = _format_si(params.get("e_vertex1", 0.5))
    e_vertex2 = _format_si(params.get("e_vertex2", -0.5))
    e_step = _format_si(params.get("e_step", 0.01))
    scan_rate = _format_si(params.get("scan_rate", 0.1))
    n_scans = max(1, int(params.get("n_scans", 1)))
    scan_block = [
        f"meas_loop_cv p c {e_begin} {e_vertex1} {e_vertex2}"
        f" {e_step} {scan_rate}",
        *_indent(_pck_voltammetry()),
        "endloop",
    ]
    return scan_block * n_scans


def _gen_ca(params: dict[str, Any]) -> list[str]:
    """Generate meas_loop_ca script body.

    ``samples_per_point`` (:data:`SAMPLES_PER_POINT_KEY`) changes one
    value, the loop's interval: it becomes ``t_interval / N``, so the
    instrument sends N samples for every stored point and the engine
    stores their mean. ``t_run`` is unchanged. Without the key the line is
    the one CA has always sent.
    """
    e_dc = _format_si(params.get("e_dc", 0.2))
    t_run = _format_si(params.get("t_run", 10.0))
    if SAMPLES_PER_POINT_KEY in params:
        t_interval = _format_si(sample_interval("ca", params))
    else:
        t_interval = _format_si(params.get("t_interval", 0.1))
    lines: list[str] = []
    lines.append(
        f"meas_loop_ca p c {e_dc} {t_interval} {t_run}"
    )
    lines.extend(_indent(_pck_amperometry()))
    lines.append("endloop")
    return lines


def _gen_fca(params: dict[str, Any]) -> list[str]:
    """Fast Chronoamperometry — not supported on the EmStat Pico.

    The previous implementation emitted ``meas_loop_fca``, which is not a
    valid MethodSCRIPT command (the device rejects it with ``e!4001``).
    The real Fast-CA command is ``meas_fast_ca`` (MethodSCRIPT v1.6
    §14.40): it is **array-based** (results stored in an ``array``, no
    in-loop packets) and marked "EmStat Pico N" — it requires an EmStat4
    or Nexus. Rather than emit a script the Pico can't run, fail clearly.

    Raises:
        ValueError: always — FCA is unavailable on the EmStat Pico.
    """
    raise ValueError(
        "Fast Chronoamperometry (FCA) is not supported on the EmStat "
        "Pico. It requires the array-based 'meas_fast_ca' command "
        "(EmStat4/Nexus only). Use standard CA ('ca') instead."
    )


def _gen_cp(params: dict[str, Any]) -> list[str]:
    """Generate meas_loop_cp script body.

    Per MethodSCRIPT v1.6 §14.41 the argument order is
    ``p c <i_dc> <interval> <run_time>`` (interval BEFORE run, matching
    the CA family) — the previous order had interval/run swapped.

    NOTE: Chronopotentiometry needs a galvanostat and is NOT supported on
    the EmStat Pico (manual: "EmStat Pico N"); the script is valid for
    EmStat4/Nexus, and the Pico will reject it at runtime.
    """
    i_dc = _format_si(params.get("i_dc", 0.0001))
    t_run = _format_si(params.get("t_run", 10.0))
    t_interval = _format_si(params.get("t_interval", 0.1))
    lines: list[str] = []
    lines.append(
        f"meas_loop_cp p c {i_dc} {t_interval} {t_run}"
    )
    lines.extend(_indent(_pck_potentiometry()))
    lines.append("endloop")
    return lines


def _gen_ocp(params: dict[str, Any]) -> list[str]:
    """Generate meas_loop_ocp script body.

    Per MethodSCRIPT v1.6 §14.44, ``meas_loop_ocp`` takes a SINGLE output
    variable (the measured RE potential) followed by ``interval`` then
    ``run_time`` — no current variable (it is an open-circuit reading).
    Supported on the EmStat Pico.
    """
    t_run = _format_si(params.get("t_run", 60.0))
    t_interval = _format_si(params.get("t_interval", 1.0))
    lines: list[str] = []
    lines.append(f"meas_loop_ocp p {t_interval} {t_run}")
    # OCP measures potential only (no current at open circuit).
    lines.extend(_indent(["pck_start", "pck_add p", "pck_end"]))
    lines.append("endloop")
    return lines


def _gen_eis(params: dict[str, Any]) -> list[str]:
    """Generate meas_loop_eis script body.

    EIS uses 3 variables (h, r, j) not the standard (p, c). Per the
    MethodSCRIPT v1.6 manual (sec 14.46, p.88-89) the signature is::

        meas_loop_eis h r j <amplitude> <freq_start> <freq_end> <n_freq> <e_dc>

    The final argument is the **DC potential** of the applied sine wave
    (not an ``eis_opt``/averaging field — ``eis_opt`` is unsupported on the
    EmStat Pico, manual sec 9.8). It was previously hardcoded to ``0``,
    which pinned every sweep to 0 V regardless of the requested ``e_dc``;
    we now pass ``e_dc`` so the operator's DC bias is actually applied.
    ``set_e`` establishes the bias before the loop so the cell is at the
    measurement potential when the sweep begins.

    **``t_eq`` is emitted HERE, not by :func:`generate`** (see
    :data:`_SELF_EQUILIBRATING`).  The generic equilibration wait is
    appended before ``scan_channels_script_with_body`` runs -- which is what
    emits ``set_gpio_cfg`` and every ``set_gpio`` channel-select -- so on a
    multi-channel run it would fire while NO channel is selected and the
    GPIO pins are not yet outputs, biasing whatever channel a previous
    script left behind.  Emitting it inside the body puts it after each
    channel's ``set_gpio`` + 100 ms settle, so every channel equilibrates at
    ``e_dc`` on its own electrode.

    Consequence worth knowing: the body runs once per channel, so a
    multi-channel run costs ``t_eq`` per channel, not once overall. That is
    the electrochemically correct reading -- each channel is a different
    electrode and equilibrating one does nothing for the next -- but it does
    mean ``t_eq=60`` over 16 channels is 16 minutes of equilibration. The
    shipped default is ``t_eq=0``, so runs that never asked for
    equilibration are unaffected.
    """
    e_dc = _format_si(params.get("e_dc", 0.0))
    e_ac = _format_si(params.get("e_ac", 0.01))
    freq_start = _format_si(params.get("freq_start", 100000.0))
    freq_end = _format_si(params.get("freq_end", 0.1))
    n_freq = int(params.get("n_freq", 50))
    t_eq = float(params.get("t_eq", 0.0) or 0.0)
    lines: list[str] = []
    lines.append(f"set_e {e_dc}")
    if t_eq > 0:
        # Bias is set above; equilibrate AT it before sweeping.
        lines.append(f"wait {_format_si(t_eq)}")
    lines.append(
        f"meas_loop_eis h r j {e_ac}"
        f" {freq_start} {freq_end} {n_freq} {e_dc}"
    )
    lines.extend(_indent(_pck_eis()))
    lines.append("endloop")
    return lines


def _gen_geis(params: dict[str, Any]) -> list[str]:
    """Generate meas_loop_geis (galvanostatic EIS) script body.

    Mirrors :func:`_gen_eis`: the final ``meas_loop_geis`` argument is the
    **DC current** offset of the applied sine, previously hardcoded to
    ``0`` (which ignored the requested ``i_dc``). Now passes ``i_dc``.
    NOTE: GEIS is not yet hardware-validated on this device — verify the
    DC-current argument behaviour on the bench before relying on it.
    RETIRED 2026-07-28: GEIS is not a measurement this lab runs, so it is
    off the GUI (``_VERIFIED_TECHNIQUES``) and off the agent/MCP tool
    surface. This generator stays reachable for programmatic callers.
    """
    i_dc = _format_si(params.get("i_dc", 0.0))
    i_ac = _format_si(params.get("i_ac", 0.00001))
    freq_start = _format_si(params.get("freq_start", 100000.0))
    freq_end = _format_si(params.get("freq_end", 0.1))
    n_freq = int(params.get("n_freq", 50))
    lines: list[str] = []
    lines.append(f"set_i {i_dc}")
    lines.append(
        f"meas_loop_geis h r j {i_ac}"
        f" {freq_start} {freq_end} {n_freq} {i_dc}"
    )
    lines.extend(_indent(_pck_eis()))
    lines.append("endloop")
    return lines


def _gen_pad(params: dict[str, Any]) -> list[str]:
    """Generate PAD (preconcentration + stripping DPV) script body.

    PAD combines conditioning, deposition, and equilibration steps
    followed by a DPV measurement.
    """
    e_cond = _format_si(params.get("e_cond", -0.2))
    t_cond = _format_si(params.get("t_cond", 0.5))
    e_dep = _format_si(params.get("e_dep", -0.5))
    t_dep = _format_si(params.get("t_dep", 5.0))
    e_eq = _format_si(params.get("e_eq", -0.2))
    t_eq = _format_si(params.get("t_eq", 1.0))
    e_begin = _format_si(params.get("e_begin", -0.5))
    e_end = _format_si(params.get("e_end", 0.5))
    e_step = _format_si(params.get("e_step", 0.005))
    e_pulse = _format_si(params.get("e_pulse", 0.05))
    t_pulse = _format_si(params.get("t_pulse", 0.05))
    scan_rate = _format_si(params.get("scan_rate", 0.05))
    lines: list[str] = []
    # Conditioning step
    lines.append(f"set_e {e_cond}")
    lines.append(f"wait {t_cond}")
    # Deposition step
    lines.append(f"set_e {e_dep}")
    lines.append(f"wait {t_dep}")
    # Equilibration step
    lines.append(f"set_e {e_eq}")
    lines.append(f"wait {t_eq}")
    # DPV measurement
    lines.append(
        f"meas_loop_dpv p c {e_begin} {e_end} {e_step}"
        f" {e_pulse} {t_pulse} {scan_rate}"
    )
    lines.extend(_indent(_pck_voltammetry()))
    lines.append("endloop")
    return lines


def _gen_lsp(params: dict[str, Any]) -> list[str]:
    """Generate meas_loop_lsp (linear sweep potentiometry) body."""
    e_begin = _format_si(params.get("e_begin", -0.5))
    e_end = _format_si(params.get("e_end", 0.5))
    e_step = _format_si(params.get("e_step", 0.01))
    scan_rate = _format_si(params.get("scan_rate", 0.1))
    lines: list[str] = []
    lines.append(
        f"meas_loop_lsp p c {e_begin} {e_end} {e_step} {scan_rate}"
    )
    lines.extend(_indent(_pck_voltammetry()))
    lines.append("endloop")
    return lines


def _gen_fcv(params: dict[str, Any]) -> list[str]:
    """Generate meas_loop_fcv (fast cyclic voltammetry) body."""
    _validate_cv_cycle(params)
    e_begin = _format_si(params.get("e_begin", -0.5))
    e_vertex1 = _format_si(params.get("e_vertex1", 0.5))
    e_vertex2 = _format_si(params.get("e_vertex2", -0.5))
    e_step = _format_si(params.get("e_step", 0.01))
    scan_rate = _format_si(params.get("scan_rate", 1.0))
    n_scans = int(params.get("n_scans", 1))
    lines: list[str] = []
    lines.append(
        f"meas_loop_fcv p c {e_begin} {e_vertex1} {e_vertex2}"
        f" {e_step} {scan_rate} {_format_int(n_scans)}"
    )
    lines.extend(_indent(_pck_voltammetry()))
    lines.append("endloop")
    return lines


# --- MUX-alternating techniques ---


# Per-channel burst time in ca_alt_mux: settle_time GPIO settle (emitted in
# generate()) plus one 10 ms meas_loop_ca sample.  Used to pace the
# outer time loop so rounds land every t_interval seconds, matching
# PSTrace/MUX8-R2 (all channels sampled in rapid succession, then
# wait until the next interval).
_CA_ALT_MUX_SAMPLE_TIME = "10m"


def alternating_round_s(params: dict[str, Any], n_channels: int) -> float:
    """Seconds that one round of ``ca_alt_mux`` is busy with its channels.

    Each channel takes its settle time and its samples of 10 ms. What is left
    of ``t_interval`` the script waits; when nothing is left, the round is
    this long and the points are further apart than ``t_interval``.
    """
    settle_s = float(params.get("settle_time", 0.1))
    n_samples = max(1, int(params.get("samples_per_visit", 1)))
    return n_channels * (settle_s + n_samples * 0.010)


def _gen_ca_alt_mux(params: dict[str, Any]) -> list[str]:
    """Generate round-robin CA body (N samples per channel per round).

    With ``samples_per_visit=1`` (default) this is one 10 ms sample, matching
    the historical behaviour. With N > 1, ``meas_loop_ca`` runs for
    ``N * 10 ms`` total at a 10 ms sample interval, so the device emits
    N packets per channel visit. The engine averages those packets into
    a single DataPoint per visit, providing a built-in box-car anti-alias
    filter for stirrer-induced periodic noise.

    The outer time loop and round pacing are added by ``generate()``.
    """
    e_dc = _format_si(params.get("e_dc", 0.2))
    n = max(1, int(params.get("samples_per_visit", 1)))
    # meas_loop_ca <e_dc> <t_interval> <t_run>
    interval = _CA_ALT_MUX_SAMPLE_TIME
    t_run = f"{int(n) * 10}m"  # N samples * 10 ms per sample
    lines: list[str] = []
    lines.append(f"meas_loop_ca p c {e_dc} {interval} {t_run}")
    lines.extend(_indent(_pck_amperometry()))
    lines.append("endloop")
    return lines


# ---------------------------------------------------------------------------
# Technique registry
# ---------------------------------------------------------------------------

# Maps technique key to (body_generator, preamble_builder).
# The preamble_builder is a callable that takes params and returns lines.
_TECHNIQUE_REGISTRY: dict[str, tuple] = {
    "lsv": (_gen_lsv, _preamble),
    "dpv": (_gen_dpv, _preamble),
    "swv": (_gen_swv, _preamble),
    "npv": (_gen_npv, _preamble),
    "acv": (_gen_acv, _preamble),
    "cv": (_gen_cv, _preamble),
    "ca": (_gen_ca, _preamble),
    "fca": (_gen_fca, _preamble),
    "cp": (_gen_cp, _preamble_galvano),
    "ocp": (_gen_ocp, _preamble_ocp),
    "eis": (_gen_eis, _preamble_eis),
    "geis": (_gen_geis, _preamble_geis),
    "pad": (_gen_pad, _preamble),
    "lsp": (_gen_lsp, _preamble),
    "fcv": (_gen_fcv, _preamble),
    "ca_alt_mux": (_gen_ca_alt_mux, _preamble),
}


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def generate(
    technique: str,
    params: dict[str, Any],
    channels: list[int],
    re_ce_channels: list[int] | None = None,
) -> list[str]:
    """Generate a complete MethodSCRIPT for the given technique.

    Assembles preamble, MUX channel setup, technique measurement body,
    and the safety postamble (``on_finished: cell_off``).

    For multi-channel runs, the technique body is wrapped in a MUX scan
    loop that iterates over each channel. MUX-alternating techniques
    (``ca_alt_mux``, ``cp_alt_mux``, ``ocp_alt_mux``) handle channel
    switching internally within their measurement loop.

    Args:
        technique: Technique identifier (case-insensitive), e.g.
            ``'cv'``, ``'dpv'``, ``'eis'``, ``'ca_alt_mux'``.
        params: Technique-specific parameters. Missing keys fall back
            to built-in defaults.
        channels: 1-indexed MUX WE channel numbers (e.g., ``[1, 2, 5]``).
        re_ce_channels: Optional parallel list of 1-indexed RE/CE
            positions, one per entry in ``channels``. When ``None``
            (legacy callers), RE/CE position 1 is used for every step
            — preserving the historical "shared RE/CE on position 1"
            behaviour. Electrode-config modes (external / on-board /
            manual) populate this list via ``TechniqueConfig``.

    Returns:
        List of MethodSCRIPT lines (no trailing newlines, no empty
        lines) ready to be sent via ``PicoConnection.send_script()``.

    Raises:
        ValueError: If the technique is not supported, ``channels`` is
            empty, or ``re_ce_channels`` length does not match
            ``channels``.
    """
    technique = technique.lower()
    if technique not in _TECHNIQUE_REGISTRY:
        raise ValueError(
            f"Unsupported technique {technique!r}. "
            f"Supported: {supported_techniques()}"
        )
    if not channels:
        raise ValueError("At least one channel must be specified.")

    # Normalise RE/CE list — None means "legacy single-channel RE/CE 1
    # for every step". Length is validated here so callers that build
    # bad lists fail loudly before script assembly.
    if re_ce_channels is None:
        re_ce_list = [1] * len(channels)
    else:
        if len(re_ce_channels) != len(channels):
            raise ValueError(
                "re_ce_channels length must match channels length "
                f"(got {len(re_ce_channels)} vs {len(channels)})."
            )
        re_ce_list = list(re_ce_channels)

    body_gen, preamble_fn = _TECHNIQUE_REGISTRY[technique]

    # Merge user params with defaults
    merged = dict(_DEFAULTS.get(technique, {}))
    merged.update(params)
    validate_range_mode(technique, merged)
    validate_acquisition_frac(technique, merged)
    validate_samples_per_point(technique, merged)

    # Build preamble
    if preamble_fn == _preamble_ocp:
        script_lines = _preamble_ocp()
    else:
        script_lines = preamble_fn(merged)

    # EIS uses extra variables (h, r, j) instead of (p, c)
    if technique in ("eis", "geis"):
        insert_idx = 0
        for idx, line in enumerate(script_lines):
            if line.startswith("var "):
                insert_idx = idx + 1
        for v in ("var j", "var r", "var h"):
            script_lines.insert(insert_idx, v)

    # SWV requires 4 output vars: p (potential), c (net current),
    # f (forward current), r (reverse current).  Only p and c are
    # added to packets; f and r are needed by the command syntax.
    if technique == "swv":
        insert_idx = 0
        for idx, line in enumerate(script_lines):
            if line.startswith("var "):
                insert_idx = idx + 1
        for v in ("var r", "var f"):
            script_lines.insert(insert_idx, v)

    mux = MuxController()

    # Pre-measurement equilibration wait (applied to all techniques
    # except PAD which has its own internal equilibration sequence)
    t_eq = float(merged.get("t_eq", 0.0))
    # Techniques in _SELF_EQUILIBRATING emit their own t_eq wait inside the
    # body so it lands AFTER the MUX channel select; skip the generic one.
    emit_generic_wait = (
        t_eq > 0
        and technique != "pad"
        and technique not in _SELF_EQUILIBRATING
        and technique not in _HOLD_AT_E_BEGIN
    )

    # Build technique body
    body = body_gen(merged)
    if t_eq > 0 and technique in _HOLD_AT_E_BEGIN:
        body = start_hold_lines(merged.get("e_begin", -0.5), t_eq) + body

    # -- ca_alt_mux: single self-looping script (no re-sends) -----------
    if technique == "ca_alt_mux":
        t_run = float(merged.get("t_run", 300.0))
        t_interval = float(merged.get("t_interval", 0.1))
        n_rounds = max(1, int(t_run / t_interval))
        # Store n_rounds in the caller's params dict so the engine
        # can read it instead of recomputing (avoids silent drift
        # if defaults change independently).
        params["_n_rounds"] = n_rounds

        # Add loop counter variable after existing var declarations
        insert_idx = 0
        for idx, line in enumerate(script_lines):
            if line.startswith("var "):
                insert_idx = idx + 1
        script_lines.insert(insert_idx, "var n")

        # GPIO config
        script_lines.extend(mux.gpio_config_script())

        # Equilibration
        if t_eq > 0:
            script_lines.append(f"wait {_format_si(t_eq)}")

        # Outer time loop: n_rounds iterations
        script_lines.append("store_var n 0i aa")
        script_lines.append(f"loop n < {n_rounds}i")

        # For each channel: switch GPIO, settle, measure 1 point
        settle_s = float(merged.get("settle_time", 0.1))
        settle = _format_si(settle_s)
        for ch, re_ce in zip(channels, re_ce_list):
            addr = mux.channel_address(ch, re_ce_channel=re_ce)
            script_lines.append(f"  set_gpio 0x{addr:03X}i")
            script_lines.append(f"  wait {settle}")
            for bline in body:
                script_lines.append(f"  {bline}")

        # Pace rounds to t_interval; skip if the burst already exceeds it.
        burst_s = alternating_round_s(merged, len(channels))
        pace_ms = int(round((t_interval - burst_s) * 1000))
        if pace_ms > 0:
            script_lines.append(f"  wait {pace_ms}m")

        script_lines.append("  add_var n 1i")
        script_lines.append("endloop")

    # -- Normal techniques -----------------------------------------------
    elif len(channels) == 1:
        # Single channel: configure GPIO, select channel, run technique
        script_lines.extend(mux.gpio_config_script())
        script_lines.extend(
            mux.select_channel_script(
                channels[0], re_ce_channel=re_ce_list[0]
            )
        )
        if emit_generic_wait:
            script_lines.append(f"wait {_format_si(t_eq)}")
        script_lines.extend(body)
    else:
        # Multi-channel: compact pattern requires both consecutive WE
        # channels and constant RE/CE (varying RE/CE forces sequential).
        re_ce_constant = len(set(re_ce_list)) == 1
        if mux._is_consecutive(channels) and re_ce_constant:
            # Insert var i / var e after the existing var declarations
            # Find insertion point (after last 'var' line)
            insert_idx = 0
            for idx, line in enumerate(script_lines):
                if line.startswith("var "):
                    insert_idx = idx + 1
            script_lines.insert(insert_idx, "var e")
            script_lines.insert(insert_idx, "var i")
        if emit_generic_wait:
            script_lines.append(f"wait {_format_si(t_eq)}")
        script_lines.extend(
            mux.scan_channels_script_with_body(
                channels, body, re_ce_channels=re_ce_list
            )
        )

    # Postamble (safety: cell_off on finish)
    script_lines.extend(_postamble())

    # Strip the leading 'e' command — it's the script-loading trigger
    # that PicoConnection.send_script() handles separately
    if script_lines and script_lines[0] == "e":
        script_lines = script_lines[1:]

    return script_lines


# Techniques verified against hardware during validation session.
# Other techniques remain in the registry but are hidden from the GUI
# until they are validated.
# DPV is offered for a bench trial. Its script follows the MethodSCRIPT
# manual (section 14.35). Its PSTrace method-string keys (e_pulse/t_pulse)
# were never compared with a file PSTrace wrote, so PSTrace may show other
# pulse settings for a DPV file; the potentials and currents are not affected.
_VERIFIED_TECHNIQUES = {"cv", "ca", "ca_alt_mux", "dpv", "eis", "swv"}


def supported_techniques() -> list[str]:
    """Return a sorted list of hardware-verified technique identifiers.

    Returns:
        List of lowercase technique keys for techniques that have been
        validated against real hardware.
    """
    return sorted(_VERIFIED_TECHNIQUES)


def technique_params(technique: str) -> dict[str, Any]:
    """Return the default parameters for a technique.

    Args:
        technique: Technique identifier (case-insensitive).

    Returns:
        A copy of the default parameter dict. Returns an empty dict
        if the technique has no defined defaults.

    Raises:
        ValueError: If the technique is not supported.
    """
    technique = technique.lower()
    if technique not in _TECHNIQUE_REGISTRY:
        raise ValueError(
            f"Unsupported technique {technique!r}. "
            f"Supported: {supported_techniques()}"
        )
    return dict(_DEFAULTS.get(technique, {}))
