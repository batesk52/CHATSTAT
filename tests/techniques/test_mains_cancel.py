"""One switch for all techniques: which settings keep mains hum out."""

from __future__ import annotations

import math

import pytest

from src.data.models import TechniqueConfig
from src.techniques.mains_cancel import (
    CANCEL_TECHNIQUES,
    CANCELS,
    NOT_POSSIBLE,
    NOT_USED,
    cancel_mains,
    not_cancelled,
)
from src.techniques.scripts import (
    generate,
    supported_techniques,
    technique_params,
    validate_samples_per_point,
)


def _hum_in_mean(samples: int, interval: float, hz: float) -> float:
    """The most a mean of samples of a unit hum can come to, by hand."""
    return max(
        abs(
            sum(
                math.sin(2 * math.pi * hz * k * interval + phase / 20)
                for k in range(samples)
            )
        )
        / samples
        for phase in range(126)
    )


def test_every_technique_of_the_window_has_an_answer() -> None:
    states = {
        technique: cancel_mains(technique, {}, 60).state
        for technique in supported_techniques()
    }

    # The default SWV frequency, 25 Hz, is not one that cancels 60 Hz.
    assert states == {
        "ca": CANCELS, "ca_alt_mux": CANCELS, "cv": CANCELS,
        "dpv": CANCELS, "swv": NOT_POSSIBLE, "eis": NOT_USED,
    }
    assert set(CANCEL_TECHNIQUES) == set(states) - {"eis"}


@pytest.mark.parametrize("mains_hz", [60, 50])
@pytest.mark.parametrize("technique", sorted(CANCEL_TECHNIQUES))
def test_the_settings_can_be_run_and_the_rest_is_left_alone(
    technique: str, mains_hz: int
) -> None:
    asked = {**technique_params(technique)}
    if technique == "swv":
        asked["frequency"] = mains_hz / 2
    if technique == "dpv":
        asked["t_pulse"] = 2 / mains_hz
    before = dict(asked)

    settings = cancel_mains(technique, asked, mains_hz)
    config = TechniqueConfig(technique, dict(settings.params), [1])

    assert settings.state == CANCELS
    assert asked == before
    kept = {k: v for k, v in settings.params.items() if k not in settings.changed}
    assert kept == {k: v for k, v in asked.items() if k not in settings.changed}
    assert config.params["cr"] == asked["cr"]


@pytest.mark.parametrize("mains_hz", [60, 50])
@pytest.mark.parametrize("t_interval", [0.04, 0.05, 0.1, 0.2, 0.25, 0.5, 1.0, 10.0])
def test_ca_points_hold_no_hum(t_interval: float, mains_hz: int) -> None:
    settings = cancel_mains("ca", {"t_interval": t_interval}, mains_hz)
    if settings.state == NOT_POSSIBLE:
        assert mains_hz * t_interval % 1 > 0.1
        assert "Use 0." in settings.message
        return
    samples = settings.changed["samples_per_point"]

    assert t_interval / samples >= 0.002 - 1e-12
    assert _hum_in_mean(samples, t_interval / samples, mains_hz) < 0.031


def test_the_default_ca_uses_the_settings_tried_on_the_instrument() -> None:
    assert cancel_mains("ca", {}, 60).changed == {"samples_per_point": 50}
    assert cancel_mains("ca", {}, 50).changed == {"samples_per_point": 50}


@pytest.mark.parametrize(
    ("t_interval", "mains_hz", "words"),
    [
        (0.07, 60, "Use 0.05 s or 0.1 s."),
        (0.01, 60, "Use 0.05 s."),
        (0.05, 50, "Use 0.04 s or 0.06 s."),
    ],
)
def test_a_t_interval_without_whole_cycles_names_ones_that_do(
    t_interval: float, mains_hz: int, words: str
) -> None:
    settings = cancel_mains("ca", {"t_interval": t_interval}, mains_hz)

    assert settings.state == NOT_POSSIBLE
    assert settings.message.endswith(words)
    assert settings.params == {"t_interval": t_interval}
    for word in words.split():
        if word.startswith("0."):
            again = cancel_mains("ca", {"t_interval": float(word)}, mains_hz)
            assert again.state == CANCELS


@pytest.mark.parametrize(
    ("asked", "mains_hz", "share", "words"),
    [
        ({"e_step": 0.005}, 60, 0.386, "1 mains cycle: 16.7 of the 48.4 ms"),
        ({"e_step": 0.005}, 50, 0.4632, "1 mains cycle: 20.0 of the 48.4 ms"),
        ({}, 60, 0.3657, "2 mains cycles: 33.3 of the 102.1 ms"),
    ],
)
def test_a_cv_changes_nothing_but_the_measuring_share(
    asked: dict, mains_hz: int, share: float, words: str
) -> None:
    full = {**technique_params("cv"), "bw_hz": 10, "cr": "2u", **asked}
    settings = cancel_mains("cv", full, mains_hz)

    assert settings.changed == {"acquisition_frac": share}
    assert settings.message == (
        f"Each point is measured over {words} of its step (measuring share "
        f"{share:g}, normally 0.25). Step and scan rate stay."
    )
    plain, script = generate("cv", full, [1]), generate("cv", settings.params, [1])
    assert [line for line in script if "acquisition_frac" not in line] == plain
    assert len(script) == len(plain) + 1


def test_a_cv_too_fast_for_one_cycle_names_what_would_do() -> None:
    asked = {"e_step": 0.002, "scan_rate": 0.1}
    settings = cancel_mains("cv", asked, 60)

    assert settings.state == NOT_POSSIBLE and settings.params == asked
    assert "a point takes 21.5 ms and must take at least 23.3 ms" in (
        settings.message
    )


@pytest.mark.parametrize("mains_hz", [60, 50])
@pytest.mark.parametrize("asked", [1, 4, 5, 7, 10, 13])
def test_a_visit_of_the_alternating_ca_takes_whole_cycles(
    asked: int, mains_hz: int
) -> None:
    settings = cancel_mains("ca_alt_mux", {"samples_per_visit": asked}, mains_hz)
    samples = settings.params["samples_per_visit"]

    assert settings.state == CANCELS
    assert asked <= samples < max(asked, 5) + 5
    assert _hum_in_mean(samples, 0.010, mains_hz) < 1e-9


@pytest.mark.parametrize(
    ("asked", "mains_hz", "used"),
    [(30, 60, 30), (15, 60, 15), (10, 60, 10), (29, 60, 30), (10.4, 60, 10),
     (25, 50, 25), (12.5, 50, 12.5)],
)
def test_the_two_halves_of_an_swv_pulse_hold_the_same_hum(
    asked: float, mains_hz: int, used: float
) -> None:
    settings = cancel_mains("swv", {"frequency": asked}, mains_hz)
    half = 1 / (2 * settings.params["frequency"])

    assert settings.state == CANCELS
    assert settings.params["frequency"] == used
    left = max(
        abs(
            math.sin(2 * math.pi * mains_hz * t)
            - math.sin(2 * math.pi * mains_hz * (t + half))
        )
        for t in (k / 5000 for k in range(100))
    )
    assert left < 1e-9


def test_an_swv_frequency_far_off_is_never_changed() -> None:
    settings = cancel_mains("swv", {"frequency": 25.0}, 60)

    assert settings.state == NOT_POSSIBLE
    assert settings.params == {"frequency": 25.0} and settings.changed == {}
    assert "It does at 15 Hz or 30 Hz." in settings.message


def test_a_number_of_samples_the_person_set_is_never_replaced() -> None:
    technique, wrong = "ca", {"samples_per_point": 2}
    good = cancel_mains(technique, {}, 60).params
    kept = cancel_mains(technique, good, 60)
    assert kept.state == CANCELS and kept.changed == {}

    settings = cancel_mains(technique, wrong, 60)
    assert settings.state == NOT_POSSIBLE
    assert settings.params == wrong
    assert "Empty that field" in settings.message


@pytest.mark.parametrize("bad", [0, -1, "x", None, float("nan")], ids=repr)
def test_a_setting_that_cannot_be_used_is_left_for_the_run_to_refuse(bad) -> None:
    for technique, name in (
        ("ca", "t_interval"), ("cv", "scan_rate"), ("swv", "frequency")
    ):
        settings = cancel_mains(technique, {name: bad}, 60)
        assert settings.state == NOT_POSSIBLE
        assert settings.params == {name: bad}


@pytest.mark.parametrize("bad", [0, 55, None, True, "60"], ids=repr)
def test_only_the_two_mains_frequencies_are_known(bad) -> None:
    with pytest.raises(ValueError, match="mains frequency must be one of"):
        cancel_mains("ca", {}, bad)


def test_the_reason_is_given_only_when_it_cannot_be_done() -> None:
    assert not_cancelled("ca", {}, 60) == ""
    assert not_cancelled("eis", {}, 60) == ""
    assert "30 Hz" in not_cancelled("swv", {}, 60)


def _round_s(params: dict, n_channels: int) -> float:
    """The time of one round, added up from the script's own lines."""
    script = generate("ca_alt_mux", dict(params), list(range(1, n_channels + 1)))
    first = next(i for i, line in enumerate(script) if line.startswith("loop n"))
    total_ms = 0
    for line in script[first:]:
        words = line.split()
        if words[0] in ("wait", "meas_loop_ca"):
            total_ms += int(words[-1].removesuffix("m"))
    return total_ms / 1e3


_ROUNDS = {"t_interval": 1.0, "t_run": 300.0, "settle_time": 0.1}


def test_a_round_that_no_longer_fits_is_left_as_asked() -> None:
    assert _round_s(_ROUNDS, 8) == 1.0
    settings = cancel_mains("ca_alt_mux", _ROUNDS, 60, n_channels=8)

    assert settings.state == NOT_POSSIBLE
    assert settings.params == _ROUNDS and settings.changed == {}
    assert "a round of 8 channel(s) then takes 1.2 s" in settings.message
    assert settings.message.endswith(
        "Use a t_interval of 1.2 s or more, or measure 6 channel(s) at most."
    )
    # What it names does fit, and the rounds then come in time.
    for asked, n in (({**_ROUNDS, "t_interval": 1.2}, 8), (_ROUNDS, 6)):
        fits = cancel_mains("ca_alt_mux", asked, 60, n_channels=n)
        assert fits.state == CANCELS
        assert fits.changed == {"samples_per_visit": 5}
        assert _round_s(fits.params, n) == asked["t_interval"]


def test_a_round_that_never_fitted_says_how_long_it_takes_now() -> None:
    asked = {**_ROUNDS, "t_interval": 0.1}
    settings = cancel_mains("ca_alt_mux", asked, 60, n_channels=2)

    assert settings.state == CANCELS
    assert settings.changed == {"samples_per_visit": 5}
    assert (_round_s(asked, 2), _round_s(settings.params, 2)) == (0.22, 0.3)
    assert "A round takes 0.3 s instead of 0.22 s" in settings.message


def test_without_the_number_of_channels_the_round_is_not_judged() -> None:
    settings = cancel_mains("ca_alt_mux", _ROUNDS, 60)

    assert settings.state == CANCELS
    assert settings.changed == {"samples_per_visit": 5}
    assert "round" not in settings.message


@pytest.mark.parametrize(
    ("t_interval", "words"),
    [(0.0333333, "Use 0.033333 s."), (1 / 60, "Use 0.016667 s."),
     (1 / 3, "Use 0.333333 s."), (0.0166605, "Use 0.01666 s.")],
)
def test_a_t_interval_between_two_microseconds_names_the_nearest(
    t_interval: float, words: str
) -> None:
    asked = {"t_interval": t_interval}
    settings = cancel_mains("ca", asked, 60)

    assert settings.state == NOT_POSSIBLE and settings.params == asked
    assert "whole number of microseconds" in settings.message
    assert settings.message.endswith(words)
    near = {"t_interval": float(words.split()[1])}
    assert cancel_mains("ca", near, 60).state == CANCELS


@pytest.mark.parametrize("mains_hz", [60, 50])
def test_what_cancels_in_a_ca_can_always_be_run(mains_hz: int) -> None:
    intervals = [k / 60 for k in range(1, 90)] + [k / 1000 for k in range(1, 300)]
    cancelled = 0
    for t_interval in intervals:
        settings = cancel_mains("ca", {"t_interval": t_interval}, mains_hz)
        if settings.state == CANCELS:
            cancelled += 1
            assert validate_samples_per_point("ca", settings.params) > 1
            TechniqueConfig("ca", settings.params, [1])
    assert cancelled > 20


def test_a_measuring_share_set_for_the_interval_is_kept() -> None:
    """0.373 of 0.1 s is two cycles of 60 Hz; 0.9 is 4.8 of them."""
    asked = {"t_interval": 0.1, "acquisition_frac": 0.373, "bw_hz": 40}
    kept = cancel_mains("ca", asked, 60)
    assert kept.state == CANCELS
    assert kept.params == asked and kept.changed == {}
    assert "2 mains cycles of 60 Hz" in kept.message

    for share, mains_hz in ((0.9, 60), (0.373, 50)):
        asked = {"t_interval": 0.1, "acquisition_frac": share}
        settings = cancel_mains("ca", asked, mains_hz)
        assert settings.state == NOT_POSSIBLE
        assert settings.params == asked and settings.changed == {}
        assert "no fast samples are added" in settings.message
