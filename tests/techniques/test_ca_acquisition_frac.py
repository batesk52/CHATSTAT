"""The optional ``acquisition_frac`` parameter of chronoamperometry.

Left out, CA must send exactly the script it has always sent. Given, the
script gains one line, ``set_acquisition_frac <fraction>``, directly after
``set_pgstat_mode 2``: that command sets the fraction back to 0.25, so the
line has to follow it (MethodSCRIPT manual v1.10, section 14.16.1). The
manual requires a fraction greater than 0 and smaller than 1, and writes
the literal as an integer with an SI prefix (``250m``).
"""

from __future__ import annotations

import re

import pytest

from src.data.models import TechniqueConfig
from src.techniques.scripts import (
    _DEFAULTS,
    _TECHNIQUE_REGISTRY,
    ACQUISITION_FRAC_KEY,
    ACQUISITION_FRAC_TECHNIQUES,
    format_acquisition_frac,
    generate,
    optional_params,
    technique_params,
    validate_acquisition_frac,
)

# The CA script for one channel as it was before the parameter existed,
# line for line (channel 1, RE/CE 15, cr 2u, 0.25 V, 30 s at 0.1 s).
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

# Values that are not a fraction greater than 0 and less than 1.
_BAD_FRACTIONS = [
    0,
    0.0,
    1,
    1.0,
    -0.25,
    1.5,
    25,
    float("nan"),
    float("inf"),
    float("-inf"),
    0.0000001,  # rounds to 0 at six decimal places
    0.9999999,  # rounds to 1 at six decimal places
    None,
    True,
    False,
    "0.3333",
    "250m",
    "",
    [0.25],
]


def _ca(**extra) -> list[str]:
    return generate("ca", {**_PARAMS, **extra}, [1], re_ce_channels=[15])


def _frac_lines(script: list[str]) -> list[str]:
    return [line for line in script if "set_acquisition_frac" in line]


# ---------------------------------------------------------------------------
# Left out: nothing changes
# ---------------------------------------------------------------------------


def test_the_key_and_where_it_is_offered() -> None:
    assert ACQUISITION_FRAC_KEY == "acquisition_frac"
    assert ACQUISITION_FRAC_TECHNIQUES == ("ca",)
    # CA has a second optional parameter since samples_per_point.
    assert optional_params("ca") == ("acquisition_frac", "samples_per_point")
    assert optional_params("CA") == ("acquisition_frac", "samples_per_point")


def test_it_has_no_default() -> None:
    # Not a default, so a run that does not give it has no such key. The
    # window's form has a field for it that starts empty, and an empty
    # field leaves the key out (tests/gui/test_ca_acquisition_frac_form.py).
    assert ACQUISITION_FRAC_KEY not in technique_params("ca")
    for defaults in _DEFAULTS.values():
        assert ACQUISITION_FRAC_KEY not in defaults


def test_default_script_is_unchanged() -> None:
    script = _ca()

    assert script == _CA_SCRIPT_BEFORE
    assert "\n".join(script).encode() == "\n".join(_CA_SCRIPT_BEFORE).encode()


def test_no_default_script_of_any_technique_names_the_command() -> None:
    # "fca" has no script: its generator always refuses on this instrument.
    for technique in sorted(set(_TECHNIQUE_REGISTRY) - {"fca"}):
        for channels in ([1], [1, 2, 3], [1, 3, 5]):
            assert not _frac_lines(generate(technique, {}, channels))


# ---------------------------------------------------------------------------
# Given: one line, in the right place
# ---------------------------------------------------------------------------


def test_one_third_adds_one_line_directly_after_the_mode() -> None:
    script = _ca(acquisition_frac=0.3333)

    expected = list(_CA_SCRIPT_BEFORE)
    expected.insert(
        expected.index("set_pgstat_mode 2") + 1,
        "set_acquisition_frac 333300u",
    )
    assert script == expected


def test_the_line_follows_the_mode_and_precedes_the_loop() -> None:
    script = _ca(acquisition_frac=0.1667)

    line = "set_acquisition_frac 166700u"
    assert script.count(line) == 1
    assert script.index(line) == script.index("set_pgstat_mode 2") + 1
    # No later mode command sets the fraction back to 0.25.
    assert not [
        later
        for later in script[script.index(line):]
        if later.strip().startswith("set_pgstat_mode")
    ]
    loop = next(i for i, text in enumerate(script) if "meas_loop_ca" in text)
    assert script.index(line) < script.index("cell_on") < loop


@pytest.mark.parametrize(
    ("channels", "re_ce"),
    [
        ([1], [15]),  # one channel
        ([1, 2, 3], [15, 15, 15]),  # consecutive: the compact loop
        ([1, 3, 5], [15, 15, 15]),  # not consecutive: one block each
        ([1, 2], [2, 1]),  # per-electrode RE/CE
    ],
)
def test_every_script_path_sets_it_once_before_any_loop(
    channels: list[int], re_ce: list[int]
) -> None:
    plain = generate("ca", dict(_PARAMS), channels, re_ce_channels=re_ce)
    script = generate(
        "ca", {**_PARAMS, "acquisition_frac": 1 / 3}, channels,
        re_ce_channels=re_ce,
    )

    line = "set_acquisition_frac 333333u"
    assert _frac_lines(script) == [line]
    assert script.index(line) == script.index("set_pgstat_mode 2") + 1
    first_loop = next(
        i for i, text in enumerate(script) if "meas_loop_ca" in text
    )
    assert script.index(line) < first_loop
    # The mode is set once, so the fraction holds for every channel.
    assert script.count("set_pgstat_mode 2") == 1
    # Nothing else in the script moved.
    assert [text for text in script if text != line] == plain


def test_it_combines_with_a_fixed_range() -> None:
    script = _ca(acquisition_frac=0.3333, range_mode="fixed")

    expected = list(_CA_SCRIPT_BEFORE)
    expected[expected.index("set_autoranging 100n 2u")] = (
        "set_autoranging 2u 2u"
    )
    expected.insert(
        expected.index("set_pgstat_mode 2") + 1,
        "set_acquisition_frac 333300u",
    )
    assert script == expected


def test_the_script_has_no_empty_line_and_still_ends_with_cell_off() -> None:
    script = _ca(acquisition_frac=0.3333)

    assert all(line.strip() for line in script)
    assert script[-2:] == ["on_finished:", "  cell_off"]


# ---------------------------------------------------------------------------
# The literal
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "literal"),
    [
        (0.25, "250m"),  # the manual's own example
        (1 / 3, "333333u"),
        (1 / 6, "166667u"),
        (0.3333, "333300u"),
        (0.1667, "166700u"),
        (0.5, "500m"),
        (0.1, "100m"),
        (0.000001, "1u"),
        (0.999999, "999999u"),
        (0.33333349, "333333u"),
        (0.33333351, "333334u"),
    ],
)
def test_the_literal(value: float, literal: str) -> None:
    assert format_acquisition_frac(value) == literal
    assert _frac_lines(_ca(acquisition_frac=value)) == [
        f"set_acquisition_frac {literal}"
    ]


@pytest.mark.parametrize("step", range(1, 1000, 7))
def test_the_literal_is_an_integer_and_a_prefix(step: int) -> None:
    for value in (step / 1000, step / 1000 + 1 / 3000, 1 / (step + 1)):
        if not 0.0000005 <= value < 0.9999995:
            continue
        literal = format_acquisition_frac(value)

        match = re.fullmatch(r"([1-9][0-9]{0,5})([mu])", literal)
        assert match, literal
        scale = {"m": 1e-3, "u": 1e-6}[match.group(2)]
        assert int(match.group(1)) * scale == pytest.approx(value, abs=5.1e-7)


def test_one_third_without_rounding_would_be_an_eighteen_digit_integer() -> None:
    # Why the fraction is rounded before it is written.
    from src.techniques.scripts import _format_si

    assert len(_format_si(1 / 3)) > 10
    assert format_acquisition_frac(1 / 3) == "333333u"


# ---------------------------------------------------------------------------
# Refusals
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad", _BAD_FRACTIONS, ids=repr)
def test_a_value_outside_zero_to_one_is_refused(bad) -> None:
    with pytest.raises(ValueError, match="acquisition_frac must be a number"):
        _ca(acquisition_frac=bad)
    with pytest.raises(ValueError, match="greater than 0 and less than 1"):
        TechniqueConfig("ca", {**_PARAMS, "acquisition_frac": bad}, [1])
    with pytest.raises(ValueError, match="acquisition_frac"):
        format_acquisition_frac(bad)


def test_the_refusal_names_the_value_and_the_default() -> None:
    with pytest.raises(ValueError) as caught:
        _ca(acquisition_frac=1.5)

    message = str(caught.value)
    assert "1.5" in message
    assert "0.25" in message


@pytest.mark.parametrize(
    "technique",
    sorted(set(_TECHNIQUE_REGISTRY) - set(ACQUISITION_FRAC_TECHNIQUES)),
)
def test_it_is_refused_for_every_other_technique(technique: str) -> None:
    assert "acquisition_frac" not in optional_params(technique)
    with pytest.raises(ValueError, match="acquisition_frac is offered for"):
        validate_acquisition_frac(technique, {"acquisition_frac": 0.3333})
    with pytest.raises(ValueError, match="acquisition_frac is offered for"):
        generate(technique, {"acquisition_frac": 0.3333}, [1])
    with pytest.raises(ValueError, match="acquisition_frac is offered for"):
        TechniqueConfig(technique, {"acquisition_frac": 0.3333}, [1])


def test_a_missing_key_and_non_dict_params_mean_not_set() -> None:
    assert validate_acquisition_frac("ca", {}) is None
    assert validate_acquisition_frac("cv", {"cr": "2u"}) is None
    assert validate_acquisition_frac("ca", None) is None
    assert validate_acquisition_frac("CA", {"acquisition_frac": 0.25}) == 0.25


# ---------------------------------------------------------------------------
# The config keeps the value the script carries
# ---------------------------------------------------------------------------


def test_config_keeps_a_value_that_needs_no_rounding() -> None:
    params = {**_PARAMS, "acquisition_frac": 0.3333}
    config = TechniqueConfig("ca", params, [1])

    assert config.params["acquisition_frac"] == 0.3333
    assert config.params is params


def test_config_rounds_to_the_written_value_and_leaves_the_caller_alone() -> None:
    params = {**_PARAMS, "acquisition_frac": 1 / 3}
    config = TechniqueConfig("ca", params, [1])

    assert config.params["acquisition_frac"] == 0.333333
    assert params["acquisition_frac"] == 1 / 3
    script = generate("ca", config.params, [1], re_ce_channels=[15])
    assert _frac_lines(script) == ["set_acquisition_frac 333333u"]


def test_config_without_the_key_has_no_key() -> None:
    config = TechniqueConfig("ca", dict(_PARAMS), [1])

    assert "acquisition_frac" not in config.params
