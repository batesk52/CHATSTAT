"""The CA form has an optional field for the samples per point.

The field is labelled "Samples per point". Empty is the default and means
that the key is absent from the parameters the form gives, so the script
is the one CA has always sent. A value must be a whole number of 2 or
more that the form's t interval can be run with; anything else stays in
the field, is named by the form and is refused where the run is built. It
is never rounded and never dropped.

Both forms are covered: ``TechniquePanel`` (behind the Start button) and
``ParameterForm`` (each step of a sequence). Offscreen; no instrument.
"""

from __future__ import annotations

import os
import re
import sys

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

PyQt6 = pytest.importorskip("PyQt6")

from PyQt6.QtCore import QCoreApplication, QEvent  # noqa: E402
from PyQt6.QtWidgets import QApplication, QLabel  # noqa: E402

from src.data.models import TechniqueConfig  # noqa: E402
from src.gui.controls import TechniquePanel  # noqa: E402
from src.gui.optional_number_edit import (  # noqa: E402
    OptionalNumberEdit,
    format_optional_number,
    parse_optional_number,
)
from src.gui.parameter_form import (  # noqa: E402
    OPTIONAL_FIELDS,
    PARAM_LABELS,
    PARAM_PLACEHOLDERS,
    PARAM_TOOLTIPS,
    ParameterForm,
    optional_param_problem,
)
from src.techniques.scripts import (  # noqa: E402
    _TECHNIQUE_REGISTRY,
    generate,
    optional_params,
    supported_techniques,
    technique_params,
)

KEY = "samples_per_point"
SHARE = "acquisition_frac"

# The CA script for the form's default values on one channel (channel 3,
# RE/CE 15), line for line, as it was before the parameter existed (the
# same lines as in test_ca_acquisition_frac_form.py).
_CA_SCRIPT_BEFORE = [
    "var p",
    "var c",
    "set_pgstat_chan 1",
    "set_pgstat_mode 0",
    "set_pgstat_chan 0",
    "set_pgstat_mode 2",
    "set_max_bandwidth 400",
    "set_pot_range -1 1",
    "set_cr 100u",
    "set_autoranging 100n 100u",
    "cell_on",
    "set_gpio_cfg 0x3FFi 1i",
    "set_gpio 0x0E2i",
    "wait 100m",
    "meas_loop_ca p c 200m 100m 10",
    "  pck_start",
    "  pck_add p",
    "  pck_add c",
    "  pck_end",
    "endloop",
    "on_finished:",
    "  cell_off",
]
_LOOP_BEFORE = "meas_loop_ca p c 200m 100m 10"

# Text that is not a whole number of 2 or more.
_NOT_A_COUNT = [
    "0",
    "1",
    "-5",
    "2.5",
    "50.5",
    "0.5",
    "abc",
    "nan",
    "inf",
    "50%",
    "5 0",
    "1/2",
    "fifty",
    "0x32",
]


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication(sys.argv)
    yield app


def _panel() -> TechniquePanel:
    panel = TechniquePanel()
    panel.set_technique("ca")
    return panel


def _form(params=None) -> ParameterForm:
    form = ParameterForm()
    form.set_config("ca", params or {})
    return form


def _widgets(owner) -> dict:
    return getattr(owner, "_param_widgets", None) or owner._widgets  # noqa: SLF001


def _field(owner) -> OptionalNumberEdit:
    return _widgets(owner)[KEY]


def _script(params: dict) -> list[str]:
    config = TechniqueConfig(technique="ca", params=params, channels=[3])
    return generate(
        "ca", dict(config.params), [3], re_ce_channels=config.re_ce_channels
    )


def _plain(rich: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", rich)).strip()


# ---------------------------------------------------------------------------
# The field: where it is, and what it says
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("make", [_panel, _form], ids=["panel", "step form"])
def test_ca_form_has_one_empty_field_for_it(qapp, make) -> None:
    owner = make()
    field = _field(owner)

    assert isinstance(field, OptionalNumberEdit)
    assert field.text() == ""
    assert field.placeholderText() == PARAM_PLACEHOLDERS[KEY]
    assert "every sample is stored" in field.placeholderText()
    assert PARAM_LABELS[KEY] == ("Samples per point", "")
    labels = [label.text() for label in owner.findChildren(QLabel)]
    assert labels.count("Samples per point") == 1
    # It comes after the measuring share, the last two rows of the form.
    assert list(_widgets(owner))[-2:] == [SHARE, KEY]


@pytest.mark.parametrize(
    "technique", sorted(set(_TECHNIQUE_REGISTRY) - {"ca", "cv"})
)
def test_no_other_form_has_the_field(qapp, technique: str) -> None:
    form = ParameterForm()
    form.set_config(technique, {KEY: 50})

    assert KEY not in form._widgets  # noqa: SLF001
    assert KEY not in form.get_params()


@pytest.mark.parametrize(
    "technique", [t for t in supported_techniques() if t not in ("ca", "cv")]
)
def test_no_other_technique_of_the_panel_has_the_field(
    qapp, technique: str
) -> None:
    panel = TechniquePanel()
    panel.set_technique(technique)

    assert panel.selected_technique() == technique
    assert KEY not in panel._param_widgets  # noqa: SLF001
    assert KEY not in panel.get_params()
    assert panel.param_problem() is None
    # The rows of the CA form the panel started with are deleted by the
    # event loop; let it, then read what the panel shows.
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    labels = [label.text() for label in panel.findChildren(QLabel)]
    assert "Samples per point" not in labels


def test_every_optional_parameter_is_described_for_the_forms() -> None:
    """One table says how each optional parameter is shown and checked."""
    names = {
        name
        for technique in _TECHNIQUE_REGISTRY
        for name in optional_params(technique)
    }

    assert names == set(OPTIONAL_FIELDS) == {SHARE, KEY}
    assert OPTIONAL_FIELDS[KEY].integer is True
    assert OPTIONAL_FIELDS[KEY].reads == (
        "t_interval", "e_step", "scan_rate", "bw_hz"
    )
    assert OPTIONAL_FIELDS[SHARE].integer is False
    assert OPTIONAL_FIELDS[SHARE].reads == ()
    for name in names:
        assert name in PARAM_LABELS and name in PARAM_TOOLTIPS
        assert name in PARAM_PLACEHOLDERS


def test_the_help_text_carries_the_measured_facts(qapp) -> None:
    panel = _panel()
    text = _plain(PARAM_TOOLTIPS[KEY])

    # What it does, its limits, and what an empty field means.
    assert "A whole number from 2 up" in text
    assert "this many fast samples for every stored point" in text
    assert "their mean is stored" in text
    assert "t interval stays the spacing of the stored points" in text
    assert "must be 0.002 s or more" in text
    assert "Empty stores every sample, as before" in text
    # The case it is for.
    assert "With t interval 0.1 s and 50, each point is the mean of 100 ms" in (
        text
    )
    assert "both 50 Hz and 60 Hz" in text
    assert "mains pickup averages out" in text
    assert "Slow changes of the cell's own current are not removed" in text
    # What was measured, and what was not.
    assert "Measured on an EmStat Pico on 2026-12-27 with a dry electrode" in (
        text
    )
    assert "500 samples a second" in text
    assert "averaged in 100 ms blocks afterwards" in text
    assert "0.10 nA of scatter on battery power" in text
    assert "0.33 nA with a laptop charger plugged in" in text
    assert "5 to 12 nA" in text
    assert "This setting itself ran on the instrument" in text
    assert "1 to 2 nA where a default read moved by 18 to 21 nA" in text
    # The same figures as the run_ca tool description.
    from src.agent.tools import build_tool_defs

    tool = {d["name"]: d for d in build_tool_defs()}["run_ca"]
    described = tool["input_schema"]["properties"][KEY]["description"]
    for figure in ("0.002", "0.10 nA", "0.33 nA", "5 to 12 nA", "2026-12-27"):
        assert figure in described and figure in text
    # The field and its label both show it.
    assert _field(panel).toolTip() == PARAM_TOOLTIPS[KEY]
    (label,) = [
        label
        for label in panel.findChildren(QLabel)
        if label.text() == "Samples per point"
    ]
    assert label.toolTip() == PARAM_TOOLTIPS[KEY]


# ---------------------------------------------------------------------------
# Empty: no key, and the script CA has always sent
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("make", [_panel, _form], ids=["panel", "step form"])
def test_empty_gives_no_key_and_the_unchanged_script(qapp, make) -> None:
    owner = make()
    params = owner.get_params()

    assert KEY not in params
    assert params == technique_params("ca")
    script = _script(params)
    assert script == _CA_SCRIPT_BEFORE
    assert "\n".join(script).encode() == "\n".join(_CA_SCRIPT_BEFORE).encode()


@pytest.mark.parametrize("text", ["", " ", "   \t"], ids=repr)
def test_spaces_only_count_as_empty(qapp, text: str) -> None:
    panel = _panel()
    _field(panel).setText(text)

    assert KEY not in panel.get_params()
    assert panel.param_problem() is None


def test_emptying_the_field_takes_the_key_out_again(qapp) -> None:
    panel = _panel()
    _field(panel).setText("50")
    assert panel.get_params()[KEY] == 50

    _field(panel).clear()

    assert KEY not in panel.get_params()
    assert _script(panel.get_params()) == _CA_SCRIPT_BEFORE


# ---------------------------------------------------------------------------
# A value: the key as an integer, and only the loop's interval changes
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("make", [_panel, _form], ids=["panel", "step form"])
@pytest.mark.parametrize(
    "text, value, literal",
    [
        ("50", 50, "2m"),
        ("2", 2, "50m"),
        (" 25 ", 25, "4m"),
        ("50.0", 50, "2m"),  # a whole number, however it is written
        ("5e1", 50, "2m"),
        ("10,0", 10, "10m"),  # a comma as the decimal mark
    ],
)
def test_a_value_gives_the_key_and_changes_only_the_interval(
    qapp, make, text: str, value: int, literal: str
) -> None:
    owner = make()
    _field(owner).setText(text)
    params = owner.get_params()

    assert params[KEY] == value
    assert type(params[KEY]) is int
    assert {k: v for k, v in params.items() if k != KEY} == technique_params(
        "ca"
    )
    assert optional_param_problem("ca", params) is None
    script = _script(params)
    line = f"meas_loop_ca p c 200m {literal} 10"
    expected = list(_CA_SCRIPT_BEFORE)
    expected[expected.index(_LOOP_BEFORE)] = line
    assert script == expected


def test_the_two_optional_fields_can_be_set_together(qapp) -> None:
    panel = _panel()
    _field(panel).setText("50")
    _widgets(panel)[SHARE].setText("0.373")
    params = panel.get_params()

    assert params[KEY] == 50 and params[SHARE] == 0.373
    assert panel.param_problem() is None
    script = _script(params)
    assert "set_acquisition_frac 373m" in script
    assert "meas_loop_ca p c 200m 2m 10" in script


def test_a_seeded_form_shows_the_value(qapp) -> None:
    form = _form({KEY: 50, "cr": "2u"})

    assert _field(form).text() == "50"
    assert form.get_params()[KEY] == 50
    assert form.get_params()["cr"] == "2u"


# ---------------------------------------------------------------------------
# A wrong value: named, kept, refused; never rounded and never dropped
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("make", [_panel, _form], ids=["panel", "step form"])
@pytest.mark.parametrize("text", _NOT_A_COUNT, ids=repr)
def test_a_value_that_is_not_a_count_is_named_and_refused(
    qapp, make, text: str
) -> None:
    owner = make()
    _field(owner).setText(text)
    params = owner.get_params()

    # The value is still in the parameters: it is not dropped, which
    # would store every sample without saying so.
    assert KEY in params
    problem = optional_param_problem("ca", params)
    assert problem is not None
    assert problem.startswith(
        "Samples per point must be a whole number of 2 or more"
    )
    assert repr(params[KEY]) in problem
    assert problem.endswith("Leave the field empty to store every sample.")
    assert "samples_per_point" not in problem
    # Where every run is built, it is refused too.
    match = "samples_per_point must be a whole number"
    with pytest.raises(ValueError, match=match):
        TechniqueConfig(technique="ca", params=params, channels=[1])
    with pytest.raises(ValueError, match=match):
        generate("ca", params, [1])


def test_a_number_with_a_fraction_is_not_rounded(qapp) -> None:
    panel = _panel()
    _field(panel).setText("2.5")

    assert panel.get_params()[KEY] == 2.5
    assert "got 2.5" in panel.param_problem()
    assert _field(panel).text() == "2.5"


@pytest.mark.parametrize("make", [_panel, _form], ids=["panel", "step form"])
def test_too_many_samples_for_the_t_interval_are_refused(qapp, make) -> None:
    owner = make()  # t interval 0.1 s
    _field(owner).setText("100")
    params = owner.get_params()

    problem = optional_param_problem("ca", params)
    assert problem == (
        "Samples per point 100 with t interval 0.1 s gives the instrument "
        "0.001 s between samples, and it needs at least 0.002 s between "
        "samples (500 samples a second, the fastest the instrument keeps "
        "time at), so the largest Samples per point for this t interval "
        "is 50. Leave the field empty to store every sample."
    )
    with pytest.raises(ValueError, match="largest samples_per_point"):
        TechniqueConfig(technique="ca", params=params, channels=[1])


@pytest.mark.parametrize("make", [_panel, _form], ids=["panel", "step form"])
def test_a_count_that_does_not_divide_the_t_interval_is_refused(
    qapp, make
) -> None:
    owner = make()
    _field(owner).setText("3")
    params = owner.get_params()

    problem = optional_param_problem("ca", params)
    assert problem.startswith(
        "Samples per point 3 does not divide t interval 0.1 s "
        "(100000 microseconds)"
    )
    assert "for example 2 or 4." in problem
    with pytest.raises(ValueError, match="does not divide t_interval"):
        TechniqueConfig(technique="ca", params=params, channels=[1])


def test_the_panel_names_the_problem(qapp) -> None:
    panel = _panel()
    assert panel.param_problem() is None

    _field(panel).setText("1")
    assert "Samples per point must be a whole number" in panel.param_problem()
    assert "got 1." in panel.param_problem()

    _field(panel).setText("50")
    assert panel.param_problem() is None


def test_the_measuring_share_is_named_first_when_both_are_wrong(qapp) -> None:
    panel = _panel()
    _widgets(panel)[SHARE].setText("1.5")
    _field(panel).setText("1")

    assert panel.param_problem().startswith("Measuring share must be")

    _widgets(panel)[SHARE].setText("0.373")
    assert panel.param_problem().startswith("Samples per point must be")


def test_a_wrong_value_gets_a_red_border(qapp) -> None:
    panel = _panel()  # kept: the field is deleted with its panel
    field = _field(panel)
    assert field.styleSheet() == ""

    field.setText("1")
    assert "border" in field.styleSheet()
    assert field.problem() is not None
    field.setText("50")
    assert field.styleSheet() == ""
    field.setText("51")
    assert "border" in field.styleSheet()
    field.setText("abc")
    assert "border" in field.styleSheet()
    field.clear()
    assert field.styleSheet() == ""
    assert field.problem() is None


@pytest.mark.parametrize("make", [_panel, _form], ids=["panel", "step form"])
def test_the_red_border_follows_the_t_interval(qapp, make) -> None:
    """50 fits 0.1 s but not 0.05 s: the same rule as the refusal."""
    owner = make()
    field = _field(owner)
    interval = _widgets(owner)["t_interval"]
    field.setText("50")
    assert field.styleSheet() == ""

    interval.setValue(0.05)

    assert "border" in field.styleSheet()
    assert "largest Samples per point for this t interval is 25" in (
        optional_param_problem("ca", owner.get_params())
    )
    assert field.text() == "50"  # nothing was changed for the person

    interval.setValue(0.2)

    assert field.styleSheet() == ""
    assert optional_param_problem("ca", owner.get_params()) is None


def test_the_border_of_the_share_does_not_follow_the_t_interval(qapp) -> None:
    panel = _panel()
    share = _widgets(panel)[SHARE]
    share.setText("0.373")

    _widgets(panel)["t_interval"].setValue(0.05)

    assert share.styleSheet() == ""


def test_the_key_on_another_technique_is_left_to_the_run_check() -> None:
    """The form's check speaks only for a form that has the field."""
    assert optional_param_problem("swv", {KEY: 50}) is None
    with pytest.raises(ValueError, match="offered for"):
        TechniqueConfig(technique="swv", params={KEY: 50}, channels=[1])


def test_the_check_reads_the_default_t_interval_when_none_is_given() -> None:
    assert optional_param_problem("ca", {KEY: 50}) is None
    assert "is 50." in optional_param_problem("ca", {KEY: 100})
    assert optional_param_problem("ca", {KEY: 100, "t_interval": 0.2}) is None


# ---------------------------------------------------------------------------
# Setting the fields from a preset or a run
# ---------------------------------------------------------------------------


def test_set_params_shows_a_value_and_none_empties_it(qapp) -> None:
    panel = _panel()

    assert panel.set_params({KEY: 25}) == []
    assert _field(panel).text() == "25"
    assert panel.get_params()[KEY] == 25

    assert panel.set_params({KEY: None}) == []
    assert _field(panel).text() == ""
    assert KEY not in panel.get_params()


def test_a_change_to_other_fields_leaves_the_value(qapp) -> None:
    panel = _panel()
    _field(panel).setText("50")

    panel.set_params({"e_dc": 0.3, "range_mode": "fixed"})

    assert panel.get_params()[KEY] == 50
    assert panel.get_params()["e_dc"] == pytest.approx(0.3)


def test_a_whole_configuration_without_it_empties_the_field(qapp) -> None:
    panel = _panel()
    _field(panel).setText("50")

    panel.set_params(technique_params("ca"), complete=True)

    assert _field(panel).text() == ""
    assert KEY not in panel.get_params()


def test_a_whole_configuration_with_it_shows_it(qapp) -> None:
    panel = _panel()
    _field(panel).setText("2")

    panel.set_params(
        {**technique_params("ca"), "t_interval": 0.2, KEY: 100},
        complete=True,
    )

    assert _field(panel).text() == "100"
    assert panel.get_params()[KEY] == 100
    assert panel.get_params()["t_interval"] == pytest.approx(0.2)
    # Whatever order the fields were set in, the border is right at the end.
    assert _field(panel).styleSheet() == ""
    assert panel.param_problem() is None


@pytest.mark.parametrize("bad", [1, 0, 2.5, "abc", True, [50]], ids=repr)
def test_a_wrong_value_from_a_file_is_shown_and_refused(qapp, bad) -> None:
    """Not skipped: the field would keep an older value, or be empty."""
    panel = _panel()
    _field(panel).setText("50")

    assert panel.set_params({KEY: bad}, complete=True) == []

    assert _field(panel).text() != "50"
    assert _field(panel).text() != ""
    assert panel.param_problem() is not None
    with pytest.raises(ValueError):
        TechniqueConfig(
            technique="ca", params=panel.get_params(), channels=[1]
        )


def test_changing_the_technique_and_back_starts_empty(qapp) -> None:
    panel = _panel()
    _field(panel).setText("50")

    panel.set_technique("cv")
    panel.set_technique("ca")

    assert _field(panel).text() == ""
    assert KEY not in panel.get_params()


def test_a_change_is_announced(qapp) -> None:
    form = _form()
    seen: list[int] = []
    form.params_changed.connect(lambda: seen.append(1))

    _field(form).setText("50")

    assert seen


# ---------------------------------------------------------------------------
# Text to value and back, for a whole number
# ---------------------------------------------------------------------------


def test_parse_and_format_a_whole_number() -> None:
    assert parse_optional_number("", integer=True) is None
    assert parse_optional_number("  ", integer=True) is None
    assert parse_optional_number("50", integer=True) == 50
    assert type(parse_optional_number("50", integer=True)) is int
    assert type(parse_optional_number("50.0", integer=True)) is int
    assert type(parse_optional_number("5e1", integer=True)) is int
    assert parse_optional_number("-3", integer=True) == -3
    # A fraction is kept as typed, not rounded to the six decimal places
    # of the other fields and not to a whole number.
    assert parse_optional_number("2.5", integer=True) == 2.5
    assert parse_optional_number("2.0000001", integer=True) == 2.0000001
    assert parse_optional_number("49.9999999", integer=True) == 49.9999999
    assert parse_optional_number(" abc ", integer=True) == "abc"
    assert parse_optional_number("nan", integer=True) == "nan"
    # The other fields are as before: a float, rounded.
    assert type(parse_optional_number("50")) is float
    assert parse_optional_number("0.3333333333") == 0.333333
    assert format_optional_number(50) == "50"
    assert format_optional_number(2.5) == "2.5"
    for value in (2, 25, 50, 500, 100000):
        text = format_optional_number(value)
        assert parse_optional_number(text, integer=True) == value
        assert type(parse_optional_number(text, integer=True)) is int


def test_a_whole_number_field_shows_and_returns_integers(qapp) -> None:
    field = OptionalNumberEdit(integer=True)

    field.set_value(50)
    assert field.text() == "50" and field.value() == 50
    assert type(field.value()) is int
    field.set_value(50.0)
    assert field.text() == "50" and type(field.value()) is int
    field.set_value(None)
    assert field.text() == "" and field.value() is None


def test_refresh_sets_the_border_again(qapp) -> None:
    allowed = {"limit": 50}
    field = OptionalNumberEdit(
        check=lambda value: (
            "too many" if value is not None and value > allowed["limit"] else None
        ),
        integer=True,
    )
    field.setText("50")
    assert field.styleSheet() == ""

    allowed["limit"] = 25
    assert field.styleSheet() == ""  # nothing told the field yet
    field.refresh()

    assert "border" in field.styleSheet()
