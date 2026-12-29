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
        "swv": NOT_POSSIBLE, "eis": NOT_USED,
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


def test_a_cv_gets_samples_and_a_scan_rate_near_the_asked_one() -> None:
    settings = cancel_mains(
        "cv", {"e_step": 0.005, "scan_rate": 0.1, "bw_hz": 10}, 60
    )

    assert settings.changed == {
        "samples_per_point": 9, "scan_rate": 0.096703, "bw_hz": 400,
        "range_mode": "fixed",
    }
    assert settings.message == (
        "Each point is the mean of 9 fast samples over 3 mains cycles. Scan "
        "rate 0.096703 V/s instead of 0.1. Max Bandwidth 400 Hz instead of "
        "10. The current range is held at 100u: set it just above your "
        "largest current."
    )


@pytest.mark.parametrize("samples", [None, 9])
def test_an_averaged_cv_stays_on_one_range(samples) -> None:
    """A range switch put a false step in such a CV on the instrument."""
    asked = {"e_step": 0.005, "scan_rate": 0.096703, "cr": "2u"}
    if samples:
        asked["samples_per_point"] = samples
    for mode in ({}, {"range_mode": "auto"}, {"range_mode": "fixed"}):
        settings = cancel_mains("cv", {**asked, **mode}, 60)

        assert settings.state == CANCELS
        assert settings.params["range_mode"] == "fixed"
        assert ("range_mode" in settings.changed) is (
            mode != {"range_mode": "fixed"}
        )
        assert "held at 2u" in settings.message
        script = generate("cv", settings.params, [1])
        assert "set_autoranging 2u 2u" in script


@pytest.mark.parametrize("technique", ["ca", "ca_alt_mux", "swv"])
def test_the_others_keep_their_ranging(technique: str) -> None:
    params = {"frequency": 30.0} if technique == "swv" else {}

    assert "range_mode" not in cancel_mains(technique, params, 60).changed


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


@pytest.mark.parametrize("technique", ["ca", "cv"])
def test_a_number_of_samples_the_person_set_is_never_replaced(
    technique: str,
) -> None:
    good = cancel_mains(technique, {}, 60).params
    kept = cancel_mains(technique, good, 60)
    assert kept.state == CANCELS and kept.changed == {}

    settings = cancel_mains(technique, {"samples_per_point": 2}, 60)
    assert settings.state == NOT_POSSIBLE
    assert settings.params == {"samples_per_point": 2}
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
