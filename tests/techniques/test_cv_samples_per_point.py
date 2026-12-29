"""``samples_per_point`` of a cyclic voltammogram: the plan and the script.

Left out, a CV must send exactly the script it has always sent. Given, the
potential step is the one value that changes. What the engine does with the
samples is in ``tests/engine/test_cv_samples_per_point_run.py``.
"""

from __future__ import annotations

import pytest

from src.data.models import TechniqueConfig
from src.techniques.cv_sampling import TurnDetector
from src.techniques.scripts import (
    cv_sample_plan,
    expected_left_over,
    generate,
    optional_params,
    technique_params,
    validate_samples_per_point,
)

KEY = "samples_per_point"

# The CV script for one channel as it was before CV had the parameter, line
# for line (channel 5, RE/CE 5, 0 to 1.2 V, 5 mV, 100 mV/s, two scans).
_CV_SCRIPT_BEFORE = [
    "var p",
    "var c",
    "set_pgstat_chan 1",
    "set_pgstat_mode 0",
    "set_pgstat_chan 0",
    "set_pgstat_mode 2",
    "set_max_bandwidth 400",
    "set_pot_range -1 1",
    "set_cr 63u",
    "set_autoranging 100n 63u",
    "cell_on",
    "set_gpio_cfg 0x3FFi 1i",
    "set_gpio 0x044i",
    "wait 100m",
    "set_e 0m",
    "wait 2",
    "meas_loop_cv p c 0m 1200m 0m 5m 100m",
    "  pck_start",
    "  pck_add p",
    "  pck_add c",
    "  pck_end",
    "endloop",
    "meas_loop_cv p c 0m 1200m 0m 5m 100m",
    "  pck_start",
    "  pck_add p",
    "  pck_add c",
    "  pck_end",
    "endloop",
    "on_finished:",
    "  cell_off",
]

_PARAMS = {
    "t_eq": 2.0, "e_begin": 0.0, "e_vertex1": 1.2, "e_vertex2": 0.0,
    "e_step": 0.005, "scan_rate": 0.1, "n_scans": 2, "cr": "63u", "bw_hz": 400,
}


def _cv(channels=(5,), re_ce=(5,), **extra) -> list[str]:
    return generate(
        "cv", {**_PARAMS, **extra}, list(channels), re_ce_channels=list(re_ce)
    )


def test_left_out_the_script_is_the_old_one() -> None:
    assert _cv() == _CV_SCRIPT_BEFORE


def test_given_only_the_step_changes() -> None:
    expected = [
        line.replace(" 5m 100m", " 537u 100m") for line in _CV_SCRIPT_BEFORE
    ]

    assert _cv(samples_per_point=9) == expected
    assert expected != _CV_SCRIPT_BEFORE


@pytest.mark.parametrize(
    ("channels", "re_ce"),
    [([1, 2, 3], [15, 15, 15]), ([1, 5, 9], [1, 5, 9])],
    ids=["compact loop", "one after another"],
)
def test_the_same_holds_for_every_channel(channels, re_ce) -> None:
    plain = _cv(channels, re_ce)
    script = _cv(channels, re_ce, samples_per_point=9)

    assert [ln.replace(" 537u ", " 5m ") for ln in script] == plain


@pytest.mark.parametrize(
    ("samples", "e_step", "steps", "literal"),
    [(9, 0.005, 1, "537u"), (3, 0.005, 3, "1612u"), (19, 0.01, 1, "537u"),
     (9, 0.01, 2, "1074u"), (31, 0.1, 6, "3223u")],
)
def test_a_sample_is_a_number_of_whole_steps(
    samples, e_step, steps, literal
) -> None:
    params = {**_PARAMS, "e_step": e_step, KEY: samples}
    plan = cv_sample_plan(params)

    assert plan.sample_step_v == pytest.approx(steps * 0.53724e-3)
    assert plan.point_step_v == pytest.approx(e_step, rel=0.1)
    script = _cv(e_step=e_step, samples_per_point=samples)
    assert any(f"1200m 0m {literal} 100m" in line for line in script)


def test_it_is_optional_and_has_no_default() -> None:
    assert optional_params("cv") == (KEY,)
    assert KEY not in technique_params("cv")
    assert KEY not in TechniqueConfig("cv", dict(_PARAMS), [5]).params
    assert cv_sample_plan(_PARAMS) is None


def test_a_whole_float_is_kept_as_an_integer() -> None:
    config = TechniqueConfig("cv", {**_PARAMS, KEY: 9.0}, [5])

    assert config.params[KEY] == 9 and isinstance(config.params[KEY], int)


@pytest.mark.parametrize("bad", [0, 1, -3, 2.5, None, True, "9"], ids=repr)
def test_a_wrong_value_is_refused(bad) -> None:
    for build in (
        lambda: _cv(samples_per_point=bad),
        lambda: TechniqueConfig("cv", {**_PARAMS, KEY: bad}, [5]),
    ):
        with pytest.raises(ValueError, match="must be a whole number of 2 or"):
            build()


@pytest.mark.parametrize(
    ("change", "words"),
    [
        ({"e_step": 0.0005, KEY: 2}, "an e_step of about 0.0011 V"),
        ({"e_step": 0.01, KEY: 13}, "Use samples_per_point 10 or 17"),
        ({"scan_rate": 0.5, KEY: 9}, "a lower scan_rate"),
        ({"bw_hz": 10, KEY: 9}, "Use bw_hz 400"),
        ({"e_step": 0, KEY: 9}, "e_step must be a number greater than 0"),
        ({"scan_rate": "x", KEY: 9}, "scan_rate must be a number"),
    ],
)
def test_what_the_instrument_cannot_do_is_refused(change, words) -> None:
    with pytest.raises(ValueError, match=words):
        TechniqueConfig("cv", {**_PARAMS, **change}, [5])


@pytest.mark.parametrize("samples", [10, 17])
def test_the_number_a_refusal_names_can_be_run(samples: int) -> None:
    params = {**_PARAMS, "e_step": 0.01, KEY: samples}

    assert validate_samples_per_point("cv", params) == samples


def test_a_low_bandwidth_is_fine_for_slow_samples() -> None:
    # 5 mV at 20 mV/s: a sample every 26.9 ms.
    params = {**_PARAMS, "bw_hz": 10, "scan_rate": 0.02, KEY: 9}

    assert validate_samples_per_point("cv", params) == 9


def test_no_question_about_left_over_samples_is_asked() -> None:
    assert expected_left_over("cv", {**_PARAMS, KEY: 9}) is None


def test_a_turn_is_seen_at_the_first_sample_on_the_way_back() -> None:
    sweep = TurnDetector()
    potentials = [0.0, 0.1, 0.2, None, 0.2, 0.3, 0.2, 0.1, float("nan"), 0.0, 0.1]

    turned = [sweep.turned(e) for e in potentials]

    assert [k for k, yes in enumerate(turned) if yes] == [6, 10]
