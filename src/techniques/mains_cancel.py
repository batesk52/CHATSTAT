"""Mains noise cancelling: the settings of a run that keep mains hum out.

One switch covers every technique the window offers, and
:func:`cancel_mains` is all there is behind it. It takes the settings a
person or the agent asked for and gives back the settings to run, with a
sentence that says what it did. What it can do depends on how the technique
measures:

- CA: every stored point becomes the mean of fast samples over a whole
  number of mains cycles (``samples_per_point``). The engine averages while
  the samples arrive, so the live plot is already free of the hum.
- CV: the instrument measures over a whole number of mains cycles in every
  potential step (``acquisition_frac``). Step, scan rate and ranging stay.
- The alternating CA: every visit to a channel takes as many of its 10 ms
  samples as fill whole cycles (``samples_per_visit``), as long as a round of
  all channels still fits in ``t_interval``.
- SWV: nothing is averaged. The net current is the difference of two
  readings half a pulse period apart. When that time is a whole number of
  mains cycles, both readings hold the same hum and it cancels. That needs a
  frequency of mains / 2, / 4, / 6 and so on.
- DPV: nothing is averaged. The current is a reading at the end of the pulse
  minus one just before it, so the hum cancels when the pulse lasts whole
  mains cycles.
- EIS: runs as set. It measures one frequency at a time.

A setting is moved by a few percent at most. When that is not enough the run
is left as it was asked for, and the sentence says so: the caller decides
whether to ask, to refuse or to run it without.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Mapping, Optional

from src.techniques.mains import (
    MAINS_FREQUENCIES,
    REMOVED,
    covers_whole_cycles,
    cv_mains_share,
    cv_point_interval,
    hum_left_in_mean,
    mains_cycles,
    positive_number,
)
from src.techniques.scripts import (
    ACQUISITION_FRAC_KEY,
    MIN_SAMPLE_INTERVAL_US,
    SAMPLES_PER_POINT_KEY,
    alternating_round_s,
    technique_params,
    validate_acquisition_frac,
    validate_samples_per_point,
)

#: The settings to run keep the hum out.
CANCELS = "cancels"
#: No settings near the asked ones do; the run is left as it was.
NOT_POSSIBLE = "not_possible"
#: The technique has nothing this could change.
NOT_USED = "not_used"

#: The bandwidth fast samples need, in Hz. At 10 Hz the instrument took 10.4
#: ms per sample; at 400 Hz it kept 500 samples a second.
_FAST_BANDWIDTH_HZ = 400

#: Most samples in one CA point (1 s of samples 2 ms apart).
_MOST_CA_SAMPLES = 500

#: Time of one sample of the alternating CA, in seconds, and the least
#: number of them that is averaged.
_VISIT_SAMPLE_S = 0.010
_LEAST_VISIT_SAMPLES = 5

#: The most an SWV frequency is moved, as a part of it.
_FREQUENCY_TOLERANCE = 0.05

#: How far a DPV pulse may be from whole mains cycles, in cycles. At 0.01 the
#: two readings leave at most 6% of the hum.
_PULSE_TOLERANCE = 0.01


@dataclass(frozen=True)
class MainsSettings:
    """The settings to run and what they do about the hum.

    Attributes:
        state: :data:`CANCELS`, :data:`NOT_POSSIBLE` or :data:`NOT_USED`.
        params: The parameters to run: the ones given, with ``changed``
            over them.
        changed: The parameters that differ from what was asked.
        message: What was done, or why nothing was, for a person to read.
    """

    state: str
    params: dict[str, Any]
    changed: dict[str, Any]
    message: str


def _cycles(count: float) -> str:
    shown = f"{count:.4g}"
    return f"{shown} mains cycle" + ("" if shown == "1" else "s")


def _with_bandwidth(full: Mapping[str, Any], changed: dict[str, Any]) -> str:
    """Raise a bandwidth that is too low for fast samples; say so."""
    bandwidth = positive_number(full, "bw_hz")
    if bandwidth >= _FAST_BANDWIDTH_HZ:
        return ""
    changed["bw_hz"] = _FAST_BANDWIDTH_HZ
    return f" Max Bandwidth {_FAST_BANDWIDTH_HZ} Hz instead of {bandwidth:g}."


def _ca_samples(t_interval: float, mains_hz: int) -> Optional[int]:
    """The most samples of one CA point that average the hum out."""
    total_us = round(t_interval * 1e6)
    most = min(_MOST_CA_SAMPLES, total_us // MIN_SAMPLE_INTERVAL_US)
    for samples in range(most, 1, -1):
        if total_us % samples == 0 and (
            hum_left_in_mean(samples, total_us / samples / 1e6, mains_hz) <= REMOVED
        ):
            return samples
    return None


def _keep_ca_share(
    share: float, t_interval: float, mains_hz: int
) -> tuple[dict[str, Any], str]:
    """Leave a CA with a measuring share of its own as it is.

    The share was chosen for the whole interval. With fast samples added it
    would apply to each of those instead.
    """
    cycles = mains_cycles(share, t_interval, mains_hz)
    covers = (
        f"The {ACQUISITION_FRAC_KEY} of {share:g} measures over "
        f"{_cycles(round(cycles, 2))} of {mains_hz} Hz in each t_interval"
    )
    if covers_whole_cycles(cycles):
        return {}, f"{covers}, which averages it out. Nothing is changed."
    raise ValueError(
        f"{covers}, and that does not average the hum out. It was set for "
        "the whole t_interval, so no fast samples are added to it. Without "
        "it the settings are picked for you."
    )


def _cancel_ca(
    full: Mapping[str, Any], mains_hz: int
) -> tuple[dict[str, Any], str]:
    t_interval = positive_number(full, "t_interval")
    own = validate_samples_per_point("ca", dict(full))
    share = validate_acquisition_frac("ca", dict(full))
    if own is None and share is not None:
        return _keep_ca_share(share, t_interval, mains_hz)
    changed: dict[str, Any] = {}
    if own is not None:
        if hum_left_in_mean(own, t_interval / own, mains_hz) > REMOVED:
            raise ValueError(
                f"Samples per point is set to {own}, and that many do not "
                f"cover whole cycles of {mains_hz} Hz. Empty that field and "
                "the number is picked for you."
            )
        samples = own
    else:
        samples = _ca_samples(t_interval, mains_hz)
        if samples is None:
            # Whole cycles in whole milliseconds: 3 of 60 Hz, 1 of 50 Hz.
            unit = 0.05 if mains_hz == 60 else 0.02
            below = math.floor(t_interval / unit) * unit
            near = [f"{t:g} s" for t in (below, below + unit) if t > 0]
            raise ValueError(
                f"A t interval of {t_interval:g} s holds no whole number of "
                f"{mains_hz} Hz cycles. Use {' or '.join(near)}."
            )
        changed[SAMPLES_PER_POINT_KEY] = samples
        try:
            validate_samples_per_point("ca", {**full, **changed})
        except ValueError:
            # The samples were picked for the nearest whole microsecond.
            raise ValueError(
                f"A t_interval of {t_interval:.9g} s is not a whole number "
                "of microseconds, and averaging needs one. Use "
                f"{round(t_interval * 1e6) / 1e6!r} s."
            ) from None
    bandwidth = _with_bandwidth(full, changed)
    return changed, (
        f"Each point is the mean of {samples} fast samples over "
        f"{_cycles(t_interval * mains_hz)}.{bandwidth}"
    )


def _cancel_cv(
    full: Mapping[str, Any], mains_hz: int
) -> tuple[dict[str, Any], str]:
    fit = cv_mains_share(full, mains_hz)
    step_ms = cv_point_interval(full) * 1e3
    return {ACQUISITION_FRAC_KEY: fit.share}, (
        f"Each point is measured over {_cycles(fit.cycles)}: "
        f"{fit.averaging_s * 1e3:.1f} of the {step_ms:.1f} ms of its step "
        f"(measuring share {fit.share:g}, normally 0.25). Step and scan rate "
        "stay."
    )


def _longer_rounds(
    full: Mapping[str, Any], samples: int, n_channels: int
) -> str:
    """Say what more samples per visit do to the time of a round.

    Raises:
        ValueError: If the round fits in ``t_interval`` as asked and not
            with *samples*; the message names what fits.
    """
    t_interval = positive_number(full, "t_interval") + 1e-9
    more = {**full, "samples_per_visit": samples}
    before = alternating_round_s(dict(full), n_channels)
    now = alternating_round_s(more, n_channels)
    if now <= t_interval:
        return ""
    if before > t_interval:
        return (
            f" A round takes {now:g} s instead of {before:g} s, both longer "
            "than t_interval, so the run takes longer too."
        )
    least = math.ceil(round(now * 1e3, 6)) / 1e3
    fits = int(t_interval / alternating_round_s(more, 1))
    fewer = f", or measure {fits} channel(s) at most" if fits else ""
    raise ValueError(
        f"Averaging the hum out takes {samples} samples per channel visit, "
        f"and a round of {n_channels} channel(s) then takes {now:g} s, "
        f"longer than the t_interval of {full['t_interval']:g} s. Use a "
        f"t_interval of {least:g} s or more{fewer}."
    )


def _cancel_ca_alt_mux(
    full: Mapping[str, Any], mains_hz: int, n_channels: Optional[int]
) -> tuple[dict[str, Any], str]:
    asked = int(positive_number(full, "samples_per_visit"))
    samples = max(asked, _LEAST_VISIT_SAMPLES)
    while hum_left_in_mean(samples, _VISIT_SAMPLE_S, mains_hz) > 1e-6:
        samples += 1
    changed: dict[str, Any] = {}
    longer = ""
    if samples != asked:
        changed["samples_per_visit"] = samples
        added = (samples - asked) * _VISIT_SAMPLE_S
        longer = f" Each visit takes {added:g} s longer."
        if n_channels:
            longer += _longer_rounds(full, samples, n_channels)
    bandwidth = _with_bandwidth(full, changed)
    return changed, (
        f"Each channel visit is the mean of {samples} samples over "
        f"{_cycles(samples * _VISIT_SAMPLE_S * mains_hz)}.{longer}{bandwidth}"
    )


def _cancel_swv(
    full: Mapping[str, Any], mains_hz: int
) -> tuple[dict[str, Any], str]:
    asked = positive_number(full, "frequency")
    half_pulse = mains_hz / (2 * asked)  # in mains cycles
    fits = [
        round(mains_hz / (2 * n), 4)
        for n in {max(1, math.floor(half_pulse)), math.ceil(half_pulse)}
    ]
    frequency = min(fits, key=lambda f: abs(f - asked))
    if abs(frequency / asked - 1) > _FREQUENCY_TOLERANCE:
        near = " or ".join(f"{f:g} Hz" for f in sorted(set(fits)))
        raise ValueError(
            f"At a frequency of {asked:g} Hz the {mains_hz} Hz hum does not "
            f"cancel between the two halves of a pulse. It does at {near}. "
            "The peak height changes with the frequency, so it is not "
            "changed for you."
        )
    changed: dict[str, Any] = {}
    moved = ""
    if abs(frequency - asked) > 1e-9:
        changed["frequency"] = frequency
        moved = f" Frequency {frequency:g} Hz instead of {asked:g}."
    return changed, (
        f"Half a pulse lasts {_cycles(mains_hz / (2 * frequency))}, so the "
        f"hum cancels in the net current.{moved}"
    )


def _cancel_dpv(
    full: Mapping[str, Any], mains_hz: int
) -> tuple[dict[str, Any], str]:
    pulse = positive_number(full, "t_pulse")
    cycles = pulse * mains_hz
    whole = round(cycles)
    if whole < 1 or abs(cycles - whole) > _PULSE_TOLERANCE:
        fits = sorted({max(1, math.floor(cycles)), max(1, math.ceil(cycles))})
        near = " or ".join(f"{n / mains_hz * 1e3:.4g} ms" for n in fits)
        raise ValueError(
            f"With a pulse of {pulse * 1e3:g} ms the {mains_hz} Hz hum does "
            f"not cancel between the two readings of a step. It does at "
            f"{near}. The peak height changes with the pulse time, so it is "
            "not changed for you."
        )
    return {}, (
        f"The pulse lasts {_cycles(cycles)}, so the hum cancels between the "
        "readings before and at the end of it."
    )


_CANCEL = {
    "ca": _cancel_ca,
    "cv": _cancel_cv,
    "ca_alt_mux": _cancel_ca_alt_mux,
    "swv": _cancel_swv,
    "dpv": _cancel_dpv,
}

#: Techniques :func:`cancel_mains` does something for.
CANCEL_TECHNIQUES = tuple(_CANCEL)


def cancel_mains(
    technique: str,
    params: Mapping[str, Any],
    mains_hz: int,
    *,
    n_channels: Optional[int] = None,
) -> MainsSettings:
    """Return the settings that run *technique* without mains hum.

    Args:
        technique: Technique identifier (any case).
        params: The parameters asked for. A missing one has its default.
        mains_hz: One of ``mains.MAINS_FREQUENCIES``.
        n_channels: How many channels the run measures. The alternating CA
            needs it to tell whether a round with more samples still fits in
            ``t_interval``; left out, that is not checked.

    Raises:
        ValueError: If *mains_hz* is not one of those. Settings that cannot
            be used are not an error: see ``MainsSettings.state``.
    """
    if isinstance(mains_hz, bool) or mains_hz not in MAINS_FREQUENCIES:
        raise ValueError(
            f"The mains frequency must be one of {sorted(MAINS_FREQUENCIES)}; "
            f"got {mains_hz!r}"
        )
    technique = technique.lower()
    asked = dict(params)
    cancel = _CANCEL.get(technique)
    if cancel is None:
        return MainsSettings(
            NOT_USED,
            asked,
            {},
            f"{technique.upper()} runs as set: there is nothing to average "
            f"in it. Hum shows mainly in points close to {mains_hz} Hz.",
        )
    rounds = (n_channels,) if cancel is _cancel_ca_alt_mux else ()
    try:
        changed, message = cancel(
            {**technique_params(technique), **asked}, mains_hz, *rounds
        )
    except ValueError as exc:
        return MainsSettings(NOT_POSSIBLE, asked, {}, str(exc))
    return MainsSettings(CANCELS, {**asked, **changed}, changed, message)


def not_cancelled(
    technique: str,
    params: Mapping[str, Any],
    mains_hz: int,
    *,
    n_channels: Optional[int] = None,
) -> str:
    """Say why a run cannot be kept free of hum ("" when it can)."""
    settings = cancel_mains(technique, params, mains_hz, n_channels=n_channels)
    return settings.message if settings.state == NOT_POSSIBLE else ""
