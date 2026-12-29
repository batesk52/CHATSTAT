"""The CA form has an optional field for the acquisition fraction.

The field is labelled "Measuring share". Empty is the default and means
that the key is absent from the parameters the form gives, so the script
is the one CA has always sent. A value must be a number greater than 0 and
less than 1; anything else stays in the field, is named by the form and is
refused where the run is built. It is never replaced by the default.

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

from PyQt6.QtWidgets import QApplication, QLabel  # noqa: E402

from src.data.models import TechniqueConfig  # noqa: E402
from src.gui.controls import TechniquePanel  # noqa: E402
from src.gui.optional_number_edit import (  # noqa: E402
    OptionalNumberEdit,
    format_optional_number,
    parse_optional_number,
)
from src.gui.parameter_form import (  # noqa: E402
    PARAM_LABELS,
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

KEY = "acquisition_frac"

# The CA script for the form's default values on one channel (channel 3,
# RE/CE 15), line for line, as it was before the parameter existed
# (generated with the code of commit 79fa6c0).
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

# Text that is not a number greater than 0 and less than 1.
_BAD_TEXT = [
    "0",
    "0.0",
    "1",
    "1.0",
    "1.5",
    "-0.25",
    "25",
    "0.0000001",  # rounds to 0 at six decimal places
    "0.9999999",  # rounds to 1 at six decimal places
    "abc",
    "nan",
    "inf",
    "25%",
    "1/3",
    "0.3.3",
    "250m",
    "0_5",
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


def _field(owner) -> OptionalNumberEdit:
    widgets = getattr(owner, "_param_widgets", None) or owner._widgets  # noqa: SLF001
    return widgets[KEY]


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
    assert "0.25" in field.placeholderText()
    assert "default" in field.placeholderText()
    assert PARAM_LABELS[KEY] == ("Measuring share", "")
    labels = [label.text() for label in owner.findChildren(QLabel)]
    assert labels.count("Measuring share") == 1


@pytest.mark.parametrize(
    "technique", sorted(set(_TECHNIQUE_REGISTRY) - {"ca", "cv"})
)
def test_no_other_form_has_the_field(qapp, technique: str) -> None:
    form = ParameterForm()
    form.set_config(technique, {KEY: 0.373})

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


@pytest.mark.parametrize("technique", sorted(_TECHNIQUE_REGISTRY))
def test_every_optional_parameter_has_a_field(qapp, technique: str) -> None:
    """What ``save_preset`` and ``save_sequence`` rely on.

    They used to refuse an optional parameter because the window had no
    field for it. They save it now, so the form must have a field for
    every optional parameter of every technique.
    """
    form = ParameterForm()
    form.set_config(technique, {})

    assert form.technique == technique
    for name in optional_params(technique):
        assert name in form._widgets, name  # noqa: SLF001
    assert list(form._widgets) == list(  # noqa: SLF001
        technique_params(technique)
    ) + list(optional_params(technique))


def test_the_help_text_carries_the_measured_facts(qapp) -> None:
    panel = _panel()
    text = _plain(PARAM_TOOLTIPS[KEY])

    # What it is, its limits, and what an empty field means.
    assert "share of each sampling interval" in text
    assert "greater than 0 and less than 1" in text
    assert "Empty sends nothing" in text
    assert "its default, 0.25" in text
    # The factor measured on the instrument and the two values it gives.
    assert "Measured on an EmStat Pico on 2026-12-27" in text
    assert "about 0.893 of the interval times this share" in text
    assert "60 Hz mains at an interval of 0.1 s" in text
    assert "0.373 gives two whole mains cycles" in text
    assert "0.1866 gives one" in text
    assert "Mains hum averages out" in text
    # What was not measured.
    assert "Not measured: 50 Hz mains, and intervals outside 0.024 to" in text
    # The same figures as the run_ca tool description.
    from src.agent.tools import build_tool_defs

    tool = {d["name"]: d for d in build_tool_defs()}["run_ca"]
    described = tool["input_schema"]["properties"][KEY]["description"]
    for figure in ("0.893", "0.373", "0.1866", "0.25"):
        assert figure in described and figure in text
    # The field and its label both show it.
    assert _field(panel).toolTip() == PARAM_TOOLTIPS[KEY]
    (label,) = [
        label
        for label in panel.findChildren(QLabel)
        if label.text() == "Measuring share"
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
    _field(panel).setText("0.373")
    assert panel.get_params()[KEY] == 0.373

    _field(panel).clear()

    assert KEY not in panel.get_params()
    assert _script(panel.get_params()) == _CA_SCRIPT_BEFORE


# ---------------------------------------------------------------------------
# A value: the key, and exactly one line
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("make", [_panel, _form], ids=["panel", "step form"])
@pytest.mark.parametrize(
    "text, value, literal",
    [
        ("0.373", 0.373, "373m"),
        ("0.1866", 0.1866, "186600u"),
        (" 0.25 ", 0.25, "250m"),
        (".5", 0.5, "500m"),
        ("0,373", 0.373, "373m"),  # a comma as the decimal mark
        ("3.73e-1", 0.373, "373m"),
        ("0.33333333", 0.333333, "333333u"),
    ],
)
def test_a_value_gives_the_key_and_exactly_one_line(
    qapp, make, text: str, value: float, literal: str
) -> None:
    owner = make()
    _field(owner).setText(text)
    params = owner.get_params()

    assert params[KEY] == value
    assert {k: v for k, v in params.items() if k != KEY} == technique_params(
        "ca"
    )
    script = _script(params)
    line = f"set_acquisition_frac {literal}"
    assert [text for text in script if "acquisition" in text] == [line]
    assert script.index(line) == script.index("set_pgstat_mode 2") + 1
    assert [text for text in script if text != line] == _CA_SCRIPT_BEFORE


def test_the_form_keeps_the_value_the_script_carries(qapp) -> None:
    """Six decimal places, as ``TechniqueConfig`` keeps it."""
    panel = _panel()
    _field(panel).setText("0.3333333333")
    params = panel.get_params()

    config = TechniqueConfig(technique="ca", params=params, channels=[1])
    assert params[KEY] == config.params[KEY] == 0.333333


def test_a_seeded_form_shows_the_value(qapp) -> None:
    form = _form({KEY: 0.373, "cr": "2u"})

    assert _field(form).text() == "0.373"
    assert form.get_params()[KEY] == 0.373
    assert form.get_params()["cr"] == "2u"


# ---------------------------------------------------------------------------
# A wrong value: named, kept, refused; never the default
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("make", [_panel, _form], ids=["panel", "step form"])
@pytest.mark.parametrize("text", _BAD_TEXT, ids=repr)
def test_a_wrong_value_is_named_and_refused(qapp, make, text: str) -> None:
    owner = make()
    _field(owner).setText(text)
    params = owner.get_params()

    # The value is still in the parameters: it is not dropped, which
    # would run the instrument's default without saying so.
    assert KEY in params
    problem = optional_param_problem("ca", params)
    assert problem is not None
    assert problem.startswith("Measuring share must be a number")
    assert "greater than 0 and less than 1" in problem
    assert repr(params[KEY]) in problem
    assert "empty for the instrument's default, 0.25" in problem
    # Where every run is built, it is refused too.
    with pytest.raises(ValueError, match="acquisition_frac must be a number"):
        TechniqueConfig(technique="ca", params=params, channels=[1])
    with pytest.raises(ValueError, match="acquisition_frac must be a number"):
        generate("ca", params, [1])


def test_the_panel_names_the_problem(qapp) -> None:
    panel = _panel()
    assert panel.param_problem() is None

    _field(panel).setText("1.5")
    assert "Measuring share must be a number" in panel.param_problem()
    assert "got 1.5" in panel.param_problem()

    _field(panel).setText("0.373")
    assert panel.param_problem() is None


def test_a_wrong_value_gets_a_red_border(qapp) -> None:
    panel = _panel()  # kept: the field is deleted with its panel
    field = _field(panel)
    assert field.styleSheet() == ""

    field.setText("1.5")
    assert "border" in field.styleSheet()
    assert field.problem() is not None
    field.setText("0.373")
    assert field.styleSheet() == ""
    field.setText("abc")
    assert "border" in field.styleSheet()
    field.clear()
    assert field.styleSheet() == ""
    assert field.problem() is None


def test_the_key_on_another_technique_is_left_to_the_run_check() -> None:
    """The form's check speaks only for a form that has the field."""
    assert optional_param_problem("swv", {KEY: 0.373}) is None
    with pytest.raises(ValueError, match="offered for"):
        TechniqueConfig(technique="swv", params={KEY: 0.373}, channels=[1])


# ---------------------------------------------------------------------------
# Setting the fields from a preset or a run
# ---------------------------------------------------------------------------


def test_set_params_shows_a_value_and_none_empties_it(qapp) -> None:
    panel = _panel()

    assert panel.set_params({KEY: 0.1866}) == []
    assert _field(panel).text() == "0.1866"
    assert panel.get_params()[KEY] == 0.1866

    assert panel.set_params({KEY: None}) == []
    assert _field(panel).text() == ""
    assert KEY not in panel.get_params()


def test_a_change_to_other_fields_leaves_the_share(qapp) -> None:
    panel = _panel()
    _field(panel).setText("0.373")

    panel.set_params({"e_dc": 0.3, "range_mode": "fixed"})

    assert panel.get_params()[KEY] == 0.373
    assert panel.get_params()["e_dc"] == pytest.approx(0.3)


def test_a_whole_configuration_without_it_empties_the_field(qapp) -> None:
    panel = _panel()
    _field(panel).setText("0.373")

    panel.set_params(technique_params("ca"), complete=True)

    assert _field(panel).text() == ""
    assert KEY not in panel.get_params()


def test_a_whole_configuration_with_it_shows_it(qapp) -> None:
    panel = _panel()
    _field(panel).setText("0.5")

    panel.set_params({**technique_params("ca"), KEY: 0.373}, complete=True)

    assert _field(panel).text() == "0.373"


@pytest.mark.parametrize("bad", [1.5, 0, "abc", True, [0.25]], ids=repr)
def test_a_wrong_value_from_a_file_is_shown_and_refused(qapp, bad) -> None:
    """Not skipped: the field would keep an older value, or the default."""
    panel = _panel()
    _field(panel).setText("0.373")

    assert panel.set_params({KEY: bad}, complete=True) == []

    assert _field(panel).text() != "0.373"
    assert _field(panel).text() != ""
    assert panel.param_problem() is not None
    with pytest.raises(ValueError):
        TechniqueConfig(
            technique="ca", params=panel.get_params(), channels=[1]
        )


def test_changing_the_technique_and_back_starts_empty(qapp) -> None:
    panel = _panel()
    _field(panel).setText("0.373")

    panel.set_technique("cv")
    panel.set_technique("ca")

    assert _field(panel).text() == ""
    assert KEY not in panel.get_params()


def test_a_change_is_announced(qapp) -> None:
    form = _form()
    seen: list[int] = []
    form.params_changed.connect(lambda: seen.append(1))

    _field(form).setText("0.373")

    assert seen


# ---------------------------------------------------------------------------
# Text to value and back
# ---------------------------------------------------------------------------


def test_parse_and_format() -> None:
    assert parse_optional_number("") is None
    assert parse_optional_number("  ") is None
    assert parse_optional_number("0.373") == 0.373
    assert parse_optional_number("0,373") == 0.373
    assert parse_optional_number("1,000.5") == "1,000.5"
    assert parse_optional_number(" abc ") == "abc"
    assert parse_optional_number("nan") == "nan"
    assert format_optional_number(None) == ""
    assert format_optional_number(0.373) == "0.373"
    assert format_optional_number(0.333333) == "0.333333"
    assert format_optional_number(0.5) == "0.5"
    assert format_optional_number(1) == "1"
    assert format_optional_number("abc") == "abc"
    assert format_optional_number(True) == "True"
    for value in (0.373, 0.1866, 0.333333, 0.25, 0.000001, 0.999999):
        assert parse_optional_number(format_optional_number(value)) == value
