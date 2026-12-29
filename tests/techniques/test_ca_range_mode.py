"""The ``range_mode`` option of chronoamperometry.

``"auto"`` (the default) must send exactly the script CA has always sent.
``"fixed"`` holds the current range: equal minimum and maximum in
``set_autoranging`` disable autoranging (MethodSCRIPT manual v1.8, section
14.13.5). No other technique may change.
"""

from __future__ import annotations

import pytest

from src.data.models import TechniqueConfig
from src.techniques.scripts import (
    _TECHNIQUE_REGISTRY,
    RANGE_MODE_TECHNIQUES,
    RANGE_MODES,
    generate,
    technique_params,
    validate_range_mode,
)

# The CA script for one channel as it was before the option existed, line
# for line (channel 1, RE/CE 15, cr 2u, 0.25 V, 30 s at 0.1 s).
_CA_SCRIPT_BEFORE = [
    "var p",
    "var c",
    "set_pgstat_chan 1",
    "set_pgstat_mode 0",
    "set_pgstat_chan 0",
    "set_pgstat_mode 2",
    "set_max_bandwidth 400",
    "set_pot_range -1 1",
    "set_cr 2u",
    "set_autoranging 100n 2u",
    "cell_on",
    "set_gpio_cfg 0x3FFi 1i",
    "set_gpio 0x0E0i",
    "wait 100m",
    "meas_loop_ca p c 250m 100m 30",
    "  pck_start",
    "  pck_add p",
    "  pck_add c",
    "  pck_end",
    "endloop",
    "on_finished:",
    "  cell_off",
]

_PARAMS = {"cr": "2u", "e_dc": 0.25, "t_run": 30.0, "t_interval": 0.1}


def _ca(**extra) -> list[str]:
    return generate("ca", {**_PARAMS, **extra}, [1], re_ce_channels=[15])


def test_modes_and_default() -> None:
    assert RANGE_MODES == ["auto", "fixed"]
    assert RANGE_MODE_TECHNIQUES == ("ca",)
    assert technique_params("ca")["range_mode"] == "auto"


def test_default_script_is_unchanged() -> None:
    assert _ca() == _CA_SCRIPT_BEFORE


def test_auto_named_explicitly_is_the_default_script() -> None:
    assert _ca(range_mode="auto") == _CA_SCRIPT_BEFORE


def test_fixed_changes_one_line_only() -> None:
    fixed = _ca(range_mode="fixed")

    expected = list(_CA_SCRIPT_BEFORE)
    expected[expected.index("set_autoranging 100n 2u")] = (
        "set_autoranging 2u 2u"
    )
    assert fixed == expected


@pytest.mark.parametrize("cr", ["100n", "2u", "16u", "100u", "1m"])
def test_fixed_uses_the_chosen_range_for_both_bounds(cr: str) -> None:
    script = generate("ca", {"cr": cr, "range_mode": "fixed"}, [1])

    assert f"set_cr {cr}" in script
    assert f"set_autoranging {cr} {cr}" in script
    assert script.index(f"set_cr {cr}") + 1 == script.index(
        f"set_autoranging {cr} {cr}"
    )


def test_fixed_on_several_channels_sets_the_range_once() -> None:
    script = generate(
        "ca", {**_PARAMS, "range_mode": "fixed"}, [1, 2, 3],
        re_ce_channels=[15, 15, 15],
    )

    assert script.count("set_autoranging 2u 2u") == 1
    assert not [line for line in script if "set_autoranging 100n" in line]


def test_a_wrong_mode_is_refused_not_run_as_auto() -> None:
    for bad in ("static", "FIXED", "", None, 1, True):
        with pytest.raises(ValueError, match="range_mode"):
            _ca(range_mode=bad)
        with pytest.raises(ValueError, match="range_mode"):
            TechniqueConfig("ca", {**_PARAMS, "range_mode": bad}, [1])


@pytest.mark.parametrize(
    "technique",
    sorted(set(_TECHNIQUE_REGISTRY) - set(RANGE_MODE_TECHNIQUES)),
)
def test_fixed_is_refused_for_every_other_technique(technique: str) -> None:
    with pytest.raises(ValueError, match="range_mode 'fixed'"):
        validate_range_mode(technique, {"range_mode": "fixed"})
    with pytest.raises(ValueError, match="range_mode 'fixed'"):
        TechniqueConfig(technique, {"range_mode": "fixed"}, [1])


@pytest.mark.parametrize("technique", ["cv", "swv", "ca_alt_mux", "lsv"])
def test_other_low_speed_techniques_still_autorange(technique: str) -> None:
    script = generate(technique, {"cr": "2u"}, [1])

    assert "set_cr 2u" in script
    assert "set_autoranging 100n 2u" in script
    assert "range_mode" not in technique_params(technique)


def test_missing_key_and_non_dict_params_mean_auto() -> None:
    assert validate_range_mode("ca", {}) == "auto"
    assert validate_range_mode("cv", {"cr": "2u"}) == "auto"
    assert validate_range_mode("ca", None) == "auto"
    assert validate_range_mode("CA", {"range_mode": "fixed"}) == "fixed"


def test_config_accepts_fixed_for_ca() -> None:
    config = TechniqueConfig("ca", {**_PARAMS, "range_mode": "fixed"}, [1])

    assert config.params["range_mode"] == "fixed"
