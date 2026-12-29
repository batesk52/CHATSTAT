"""The optional ``samples_per_point`` parameter of chronoamperometry.

Left out, CA must send exactly the script it has always sent. Given, one
value of the script changes: the interval of ``meas_loop_ca`` becomes
``t_interval / N``, so the instrument takes N samples for every stored
point (the engine stores their mean; see
``tests/engine/test_ca_samples_per_point_run.py``).

The rule: an integer of 2 or more; ``t_interval / N`` at least 0.002 s;
``t_interval`` in whole microseconds divisible by N.
"""

from __future__ import annotations

import re

import pytest

from src.data.models import TechniqueConfig
from src.techniques.scripts import (
    _DEFAULTS,
    _TECHNIQUE_REGISTRY,
    ACQUISITION_FRAC_KEY,
    SAMPLES_PER_POINT_KEY,
    SAMPLES_PER_POINT_TECHNIQUES,
    expected_left_over,
    generate,
    optional_params,
    sample_interval,
    technique_params,
    validate_samples_per_point,
)

KEY = "samples_per_point"

# The CA script for one channel as it was before the parameter existed,
# line for line (channel 1, RE/CE 15, cr 2u, 0.25 V, 30 s at 0.1 s). The
# same lines as in test_ca_acquisition_frac.py, from the code of 79fa6c0.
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

_LOOP_BEFORE = "meas_loop_ca p c 250m 100m 30"

_PARAMS = {"cr": "2u", "e_dc": 0.25, "t_run": 30.0, "t_interval": 0.1}

# Values that are not an integer of 2 or more.
_NOT_A_COUNT = [
    0,
    1,
    -1,
    -50,
    2.5,
    50.5,
    1.0,
    0.0,
    float("nan"),
    float("inf"),
    float("-inf"),
    True,
    False,
    None,
    "50",
    "",
    "fifty",
    [50],
    {"n": 50},
]


def _ca(**extra) -> list[str]:
    return generate("ca", {**_PARAMS, **extra}, [1], re_ce_channels=[15])


def _loops(script: list[str]) -> list[str]:
    return [line.strip() for line in script if "meas_loop_ca" in line]


def _seconds(literal: str) -> float:
    """Read a MethodSCRIPT time literal back (integer and SI prefix)."""
    match = re.fullmatch(r"([0-9]+)([mun]?)", literal)
    assert match, literal
    scale = {"": 1.0, "m": 1e-3, "u": 1e-6, "n": 1e-9}[match.group(2)]
    return int(match.group(1)) * scale


# ---------------------------------------------------------------------------
# Left out: nothing changes
# ---------------------------------------------------------------------------


def test_the_key_and_where_it_is_offered() -> None:
    assert SAMPLES_PER_POINT_KEY == KEY
    assert SAMPLES_PER_POINT_TECHNIQUES == ("ca", "cv")
    # Registered next to the acquisition fraction: CA has both.
    assert optional_params("ca") == (ACQUISITION_FRAC_KEY, KEY)
    assert optional_params("CA") == (ACQUISITION_FRAC_KEY, KEY)


def test_it_has_no_default() -> None:
    assert KEY not in technique_params("ca")
    for defaults in _DEFAULTS.values():
        assert KEY not in defaults


def test_default_script_is_unchanged() -> None:
    script = _ca()

    assert script == _CA_SCRIPT_BEFORE
    assert "\n".join(script).encode() == "\n".join(_CA_SCRIPT_BEFORE).encode()


def test_a_missing_key_and_non_dict_params_mean_not_set() -> None:
    assert validate_samples_per_point("ca", {}) is None
    assert validate_samples_per_point("ca", dict(_PARAMS)) is None
    assert validate_samples_per_point("cv", {"cr": "2u"}) is None
    assert validate_samples_per_point("ca", None) is None


# ---------------------------------------------------------------------------
# Given: only the loop's interval changes
# ---------------------------------------------------------------------------


def test_fifty_samples_change_the_interval_and_nothing_else() -> None:
    script = _ca(samples_per_point=50)

    expected = list(_CA_SCRIPT_BEFORE)
    expected[expected.index(_LOOP_BEFORE)] = "meas_loop_ca p c 250m 2m 30"
    assert script == expected
    # t_run (the last value) is still the 30 s of the request.
    assert _loops(script) == ["meas_loop_ca p c 250m 2m 30"]


@pytest.mark.parametrize(
    ("t_interval", "count", "literal"),
    [
        (0.1, 50, "2m"),  # 500 samples a second
        (0.1, 2, "50m"),
        (0.1, 5, "20m"),
        (0.1, 25, "4m"),
        (0.1, 32, "3125u"),
        (0.2, 100, "2m"),
        (0.02, 10, "2m"),
        (0.004, 2, "2m"),  # the shortest t_interval that can be averaged
        (0.005, 2, "2500u"),
        (0.099, 9, "11m"),
        (1.0, 500, "2m"),
        (0.7, 7, "100m"),
        (10, 4, "2500m"),
        (60.0, 2, "30"),
    ],
)
def test_the_interval_is_t_interval_over_n(
    t_interval: float, count: int, literal: str
) -> None:
    params = {**_PARAMS, "t_interval": t_interval, KEY: count}
    plain = {**_PARAMS, "t_interval": t_interval}

    script = generate("ca", params, [1], re_ce_channels=[15])
    before = generate("ca", plain, [1], re_ce_channels=[15])

    (loop,) = _loops(script)
    assert loop == f"meas_loop_ca p c 250m {literal} 30"
    assert _seconds(literal) == pytest.approx(t_interval / count, rel=1e-12)
    # N samples span t_interval exactly.
    assert _seconds(literal) * count == pytest.approx(t_interval, rel=1e-12)
    assert sample_interval("ca", params) == pytest.approx(
        t_interval / count, rel=1e-12
    )
    # Only that one line differs from the script without the key.
    differing = [(a, b) for a, b in zip(before, script) if a != b]
    assert len(before) == len(script)
    assert [b.strip() for _, b in differing] == [loop]


@pytest.mark.parametrize("count", [n for n in range(2, 51) if 100000 % n == 0])
def test_every_divisor_of_a_tenth_of_a_second_is_written_exactly(
    count: int,
) -> None:
    (loop,) = _loops(_ca(samples_per_point=count))
    literal = loop.split()[4]

    assert re.fullmatch(r"[1-9][0-9]*[mu]", literal), literal
    assert round(_seconds(literal) * 1e6) * count == 100000


@pytest.mark.parametrize(
    ("channels", "re_ce"),
    [
        ([1], [15]),  # one channel
        ([1, 2, 3], [15, 15, 15]),  # consecutive: the compact loop
        ([1, 3, 5], [15, 15, 15]),  # not consecutive: one block each
        ([1, 2], [2, 1]),  # per-electrode RE/CE
    ],
)
def test_every_script_path_changes_only_the_loop_interval(
    channels: list[int], re_ce: list[int]
) -> None:
    plain = generate("ca", dict(_PARAMS), channels, re_ce_channels=re_ce)
    script = generate(
        "ca", {**_PARAMS, KEY: 50}, channels, re_ce_channels=re_ce
    )

    assert len(script) == len(plain)
    differing = [(a, b) for a, b in zip(plain, script) if a != b]
    assert differing
    for before, after in differing:
        assert before.strip() == _LOOP_BEFORE
        assert after.strip() == "meas_loop_ca p c 250m 2m 30"
        # The indentation of the line is kept.
        assert after.replace("2m", "100m", 1) == before
    assert len(differing) == len(_loops(plain))


def test_the_default_t_interval_is_used_when_none_is_given() -> None:
    # generate() fills in the default (0.1 s), and the rule reads the same.
    script = generate("ca", {KEY: 50}, [1], re_ce_channels=[15])

    assert _loops(script) == ["meas_loop_ca p c 200m 2m 10"]
    assert validate_samples_per_point("ca", {KEY: 50}) == 50
    assert sample_interval("ca", {KEY: 50}) == pytest.approx(0.002)


def test_it_combines_with_the_acquisition_fraction() -> None:
    """The fraction then applies to each fast sample; no coupling."""
    script = _ca(samples_per_point=50, acquisition_frac=0.373)

    expected = list(_CA_SCRIPT_BEFORE)
    expected[expected.index(_LOOP_BEFORE)] = "meas_loop_ca p c 250m 2m 30"
    expected.insert(
        expected.index("set_pgstat_mode 2") + 1, "set_acquisition_frac 373m"
    )
    assert script == expected


def test_it_combines_with_a_fixed_range() -> None:
    script = _ca(samples_per_point=50, range_mode="fixed")

    expected = list(_CA_SCRIPT_BEFORE)
    expected[expected.index(_LOOP_BEFORE)] = "meas_loop_ca p c 250m 2m 30"
    expected[expected.index("set_autoranging 100n 2u")] = (
        "set_autoranging 2u 2u"
    )
    assert script == expected


def test_the_script_has_no_empty_line_and_still_ends_with_cell_off() -> None:
    script = _ca(samples_per_point=50)

    assert all(line.strip() for line in script)
    assert script[-2:] == ["on_finished:", "  cell_off"]


def test_sample_interval_without_the_key_is_t_interval() -> None:
    assert sample_interval("ca", dict(_PARAMS)) == 0.1
    assert sample_interval("ca", {"t_interval": 0.005}) == 0.005
    assert sample_interval("ca", {}) == 0.1  # the CA default


@pytest.mark.parametrize(
    ("t_interval", "literal", "seconds"),
    [
        (1 / 300, "3m", 0.003),  # the script rounds these
        (1 / 240, "4m", 0.004),
        (1 / 667, "1m", 0.001),
        (0.0025, "2500u", 0.0025),  # and writes these as they are
        (0.0333, "33300u", 0.0333),
        (1 / 7, "142857142857142832a", 1 / 7),
    ],
)
def test_sample_interval_is_the_one_in_the_script(
    t_interval: float, literal: str, seconds: float
) -> None:
    (loop,) = _loops(_ca(t_interval=t_interval))

    assert loop == f"meas_loop_ca p c 250m {literal} 30"
    assert sample_interval("ca", {"t_interval": t_interval}) == pytest.approx(
        seconds, rel=1e-15
    )


# ---------------------------------------------------------------------------
# Refusals
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad", _NOT_A_COUNT, ids=repr)
def test_a_value_that_is_not_a_count_is_refused(bad) -> None:
    match = "samples_per_point must be a whole number of 2 or more"
    with pytest.raises(ValueError, match=match):
        validate_samples_per_point("ca", {**_PARAMS, KEY: bad})
    with pytest.raises(ValueError, match=match):
        _ca(samples_per_point=bad)
    with pytest.raises(ValueError, match=match):
        TechniqueConfig("ca", {**_PARAMS, KEY: bad}, [1])


def test_the_refusal_names_the_value() -> None:
    with pytest.raises(ValueError) as caught:
        _ca(samples_per_point=2.5)

    assert str(caught.value).endswith("got 2.5.")


@pytest.mark.parametrize(
    ("t_interval", "count", "largest"),
    [
        (0.1, 51, 50),
        (0.1, 100, 50),  # 1000 samples a second: late on the instrument
        (0.1, 1000, 50),
        (0.02, 20, 10),
        (1.0, 501, 500),
        (0.005, 3, 2),
    ],
)
def test_a_sample_interval_under_two_milliseconds_is_refused(
    t_interval: float, count: int, largest: int
) -> None:
    params = {**_PARAMS, "t_interval": t_interval, KEY: count}

    with pytest.raises(ValueError) as caught:
        validate_samples_per_point("ca", params)

    message = str(caught.value)
    assert f"samples_per_point {count} with t_interval {t_interval!r} s" in message
    assert "at least 0.002 s between samples" in message
    assert "500 samples a second" in message
    assert message.endswith(
        f"the largest samples_per_point for this t_interval is {largest}."
    )
    with pytest.raises(ValueError, match="at least 0.002 s between samples"):
        generate("ca", params, [1])
    with pytest.raises(ValueError, match="at least 0.002 s between samples"):
        TechniqueConfig("ca", params, [1])
    # The largest value the message names is accepted.
    assert (
        validate_samples_per_point("ca", {**params, KEY: largest}) == largest
    )


@pytest.mark.parametrize("t_interval", [0.001, 0.002, 0.003, 0.0039])
def test_a_t_interval_too_short_for_two_samples_is_refused(
    t_interval: float,
) -> None:
    params = {**_PARAMS, "t_interval": t_interval, KEY: 2}

    with pytest.raises(ValueError) as caught:
        validate_samples_per_point("ca", params)

    message = str(caught.value)
    assert f"samples_per_point 2 with t_interval {t_interval!r} s" in message
    assert "t_interval must be 0.004 s or more" in message


def test_exactly_two_milliseconds_is_accepted() -> None:
    assert validate_samples_per_point("ca", {**_PARAMS, KEY: 50}) == 50
    assert sample_interval("ca", {**_PARAMS, KEY: 50}) == 0.002
    assert (
        validate_samples_per_point(
            "ca", {**_PARAMS, "t_interval": 0.004, KEY: 2}
        )
        == 2
    )


@pytest.mark.parametrize(
    ("t_interval", "count", "microseconds", "hint"),
    [
        (0.1, 3, 100000, "2 or 4"),
        (0.1, 7, 100000, "5 or 8"),
        (0.1, 30, 100000, "25 or 32"),
        (0.1, 49, 100000, "40 or 50"),
        (0.05, 3, 50000, "2 or 4"),
    ],
)
def test_a_count_that_does_not_divide_t_interval_is_refused(
    t_interval: float, count: int, microseconds: int, hint: str
) -> None:
    params = {**_PARAMS, "t_interval": t_interval, KEY: count}

    with pytest.raises(ValueError) as caught:
        validate_samples_per_point("ca", params)

    message = str(caught.value)
    assert message.startswith(
        f"samples_per_point {count} does not divide t_interval "
        f"{t_interval!r} s ({microseconds} microseconds)"
    )
    assert message.endswith(f"for example {hint}.")
    with pytest.raises(ValueError, match="does not divide t_interval"):
        generate("ca", params, [1])
    with pytest.raises(ValueError, match="does not divide t_interval"):
        TechniqueConfig("ca", params, [1])
    # Each value of the hint is one that works.
    for suggested in hint.split(" or "):
        assert validate_samples_per_point(
            "ca", {**params, KEY: int(suggested)}
        ) == int(suggested)


def test_a_count_with_no_divisor_nearby_says_so() -> None:
    # 0.004001 s is 4001 us = 4001 (a prime): at most 2 samples, and 2
    # does not divide it.
    params = {**_PARAMS, "t_interval": 0.004001, KEY: 2}

    with pytest.raises(ValueError) as caught:
        validate_samples_per_point("ca", params)

    assert str(caught.value).endswith("use another t_interval.")


@pytest.mark.parametrize("t_interval", [0.0100005, 0.1000001, 0.0333333333])
def test_a_t_interval_that_is_not_whole_microseconds_is_refused(
    t_interval: float,
) -> None:
    params = {**_PARAMS, "t_interval": t_interval, KEY: 2}

    with pytest.raises(ValueError) as caught:
        validate_samples_per_point("ca", params)

    message = str(caught.value)
    assert "needs t_interval in whole microseconds" in message
    assert repr(t_interval) in message
    # Without the key such an interval is still accepted, as before.
    assert generate("ca", {**_PARAMS, "t_interval": t_interval}, [1])


@pytest.mark.parametrize("t_interval", [0, -0.1, None, "0.1", True, float("nan")])
def test_a_t_interval_that_is_not_a_time_is_refused(t_interval) -> None:
    with pytest.raises(ValueError) as caught:
        validate_samples_per_point(
            "ca", {**_PARAMS, "t_interval": t_interval, KEY: 2}
        )

    message = str(caught.value)
    assert "needs t_interval to be a number above zero" in message
    assert repr(t_interval) in message


def test_an_interval_the_script_cannot_carry_exactly_is_refused() -> None:
    # 86658408.811331 s: the formatter rounds a value of fifteen digits.
    # No real read is that slow; the check is there so the sample
    # interval in the script is never silently another one.
    params = {**_PARAMS, "t_interval": 173316817.622662, KEY: 2}

    with pytest.raises(ValueError, match="cannot carry exactly"):
        validate_samples_per_point("ca", params)


def test_every_message_is_one_sentence_with_the_numbers() -> None:
    # (the parameters, the numbers the message must name)
    cases = [
        ({KEY: 1}, ["got 1."]),
        ({KEY: 100}, ["samples_per_point 100", "0.1 s", "0.001 s", "is 50."]),
        ({KEY: 3}, ["samples_per_point 3", "0.1 s", "100000 microseconds"]),
        ({KEY: 2, "t_interval": 0.003}, ["0.003 s", "0.004 s"]),
        ({KEY: 2, "t_interval": 0.0100005}, ["0.0100005 s"]),
        ({KEY: 2, "t_interval": "x"}, ["got t_interval 'x'."]),
    ]
    for extra, numbers in cases:
        with pytest.raises(ValueError) as caught:
            validate_samples_per_point("ca", {**_PARAMS, **extra})
        message = str(caught.value)
        assert message.startswith("samples_per_point")
        assert message.endswith(".")
        # One sentence: no full stop followed by a new sentence.
        assert not re.search(r"\.\s+[A-Z]", message), message
        for number in numbers:
            assert number in message, (number, message)


@pytest.mark.parametrize(
    "technique",
    sorted(set(_TECHNIQUE_REGISTRY) - set(SAMPLES_PER_POINT_TECHNIQUES)),
)
def test_it_is_refused_for_every_other_technique(technique: str) -> None:
    assert KEY not in optional_params(technique)
    match = "samples_per_point is offered for"
    with pytest.raises(ValueError, match=match):
        validate_samples_per_point(technique, {KEY: 50})
    with pytest.raises(ValueError, match=match):
        generate(technique, {KEY: 50}, [1])
    with pytest.raises(ValueError, match=match):
        TechniqueConfig(technique, {KEY: 50}, [1])


def test_ca_alt_mux_keeps_its_own_samples_per_visit() -> None:
    assert "samples_per_visit" in technique_params("ca_alt_mux")
    assert optional_params("ca_alt_mux") == ()
    with pytest.raises(ValueError, match="offered for"):
        generate("ca_alt_mux", {KEY: 5}, [1, 2])


# ---------------------------------------------------------------------------
# What a run will leave out is known before it starts
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("t_run", "t_interval", "count", "expected"),
    [
        (30.0, 0.1, 50, (300, 0)),  # 15,000 samples of 2 ms
        (2.05, 0.1, 50, (20, 25)),  # 1,025 samples
        (0.05, 0.1, 50, (0, 25)),  # shorter than one point
        (30.001, 0.1, 50, (300, 0)),  # half a sample more is no sample
        (30.002, 0.1, 50, (300, 1)),
        (0.3, 0.1, 3 * 2 - 1, (3, 0)),  # 0.3 / 0.1 is 2.999... in floats
        (30.0, 0.099, 9, (303, 0)),  # 2,727.27 samples of 11 ms
        (0.0, 0.1, 50, (0, 0)),
        (-1.0, 0.1, 50, (0, 0)),
        # The script writes these with a float error in the last digit.
        (8388.96, 0.02, 10, (419448, 0)),
        (16.4169, 0.0333, 9, (493, 0)),
        (34131.018, 0.1, 50, (341310, 9)),
    ],
)
def test_expected_left_over_counts_whole_samples(
    t_run, t_interval, count, expected
) -> None:
    params = {**_PARAMS, "t_run": t_run, "t_interval": t_interval, KEY: count}

    assert expected_left_over("ca", params) == expected


def test_expected_left_over_has_nothing_to_say_without_the_key() -> None:
    assert expected_left_over("ca", {**_PARAMS, "t_run": 2.05}) is None
    assert expected_left_over("cv", {"scan_rate": 0.1}) is None
    # No script can carry this t_run; the run is refused elsewhere.
    assert expected_left_over("ca", {**_PARAMS, "t_run": "x", KEY: 50}) is None


# ---------------------------------------------------------------------------
# The config keeps the setting as an integer
# ---------------------------------------------------------------------------


def test_config_keeps_an_integer_and_the_callers_dict() -> None:
    params = {**_PARAMS, KEY: 50}
    config = TechniqueConfig("ca", params, [1])

    assert config.params[KEY] == 50
    assert type(config.params[KEY]) is int
    assert config.params is params


def test_config_turns_a_whole_float_into_an_integer() -> None:
    """JSON may carry 50 as 50.0; the saved parameters then say 50."""
    params = {**_PARAMS, KEY: 50.0}
    config = TechniqueConfig("ca", params, [1])

    assert config.params[KEY] == 50
    assert type(config.params[KEY]) is int
    assert type(params[KEY]) is float  # the caller's dict is left alone
    assert _loops(generate("ca", config.params, [1])) == [
        "meas_loop_ca p c 250m 2m 30"
    ]


def test_config_without_the_key_has_no_key() -> None:
    config = TechniqueConfig("ca", dict(_PARAMS), [1])

    assert KEY not in config.params


def test_config_reads_the_default_t_interval_when_none_is_given() -> None:
    assert TechniqueConfig("ca", {KEY: 50}, [1]).params[KEY] == 50
    with pytest.raises(ValueError, match="largest samples_per_point"):
        TechniqueConfig("ca", {KEY: 51}, [1])
