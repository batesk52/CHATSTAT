"""The measuring share (``acquisition_frac``) of a cyclic voltammogram.

Left out, a CV must send exactly the script it has always sent. Given, the
script gains one line directly after ``set_pgstat_mode 2``, as for CA
(``test_ca_acquisition_frac.py``, which also covers the literal and the
refusals).
"""

from __future__ import annotations

import pytest

from src.data.models import TechniqueConfig
from src.techniques.scripts import (
    generate,
    optional_params,
    run_only_params,
    technique_params,
)

# The CV script for one channel as it was before CV had the parameter, line
# for line (channel 5, RE/CE 5, 0 to 1.2 V, 5 mV, 100 mV/s, two scans).
_CV_SCRIPT_BEFORE = [
    "var p",
    "var c",
    "set_pgstat_chan 1",
    "set_pgstat_mode 0",
    "set_pgstat_chan 0",
    "set_pgstat_mode 2",
    "set_max_bandwidth 10",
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
    "e_step": 0.005, "scan_rate": 0.1, "n_scans": 2, "cr": "63u", "bw_hz": 10,
}


def _cv(channels=(5,), re_ce=(5,), **extra) -> list[str]:
    return generate(
        "cv", {**_PARAMS, **extra}, list(channels), re_ce_channels=list(re_ce)
    )


def test_left_out_the_script_is_the_old_one() -> None:
    assert _cv() == _CV_SCRIPT_BEFORE


def test_given_it_adds_one_line_after_the_mode() -> None:
    expected = list(_CV_SCRIPT_BEFORE)
    expected.insert(
        expected.index("set_pgstat_mode 2") + 1, "set_acquisition_frac 386m"
    )

    assert _cv(acquisition_frac=0.386) == expected


@pytest.mark.parametrize(
    ("channels", "re_ce"),
    [([1, 2, 3], [15, 15, 15]), ([1, 5, 9], [1, 5, 9])],
    ids=["compact loop", "one after another"],
)
def test_one_line_holds_for_every_channel(channels, re_ce) -> None:
    plain = _cv(channels, re_ce)
    script = _cv(channels, re_ce, acquisition_frac=0.386)

    assert script.count("set_acquisition_frac 386m") == 1
    assert script.count("set_pgstat_mode 2") == 1
    assert [ln for ln in script if ln != "set_acquisition_frac 386m"] == plain


def test_only_the_application_sets_it_and_it_has_no_default() -> None:
    assert optional_params("cv") == ()
    assert run_only_params("cv") == ("acquisition_frac",)
    assert "acquisition_frac" not in technique_params("cv")
    config = TechniqueConfig("cv", dict(_PARAMS), [5])
    assert "acquisition_frac" not in config.params


@pytest.mark.parametrize("bad", [0, 1, -0.2, 1.5, None, True, "0.386"], ids=repr)
def test_a_wrong_value_is_refused(bad) -> None:
    with pytest.raises(ValueError, match="acquisition_frac must be a number"):
        _cv(acquisition_frac=bad)
    with pytest.raises(ValueError, match="acquisition_frac must be a number"):
        TechniqueConfig("cv", {**_PARAMS, "acquisition_frac": bad}, [5])
