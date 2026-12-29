"""The Measuring share field of a CV and its Mains button."""

from __future__ import annotations

import os
import sys

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PyQt6")

from PyQt6.QtCore import QCoreApplication, QEvent  # noqa: E402
from PyQt6.QtWidgets import QApplication, QLabel  # noqa: E402

from src.data.models import TechniqueConfig  # noqa: E402
from src.gui.controls import TechniquePanel  # noqa: E402
from src.gui.mains_share_edit import MainsShareEdit, mains_advice  # noqa: E402
from src.gui.parameter_form import (  # noqa: E402
    PARAM_TOOLTIPS,
    ParameterForm,
    optional_param_problem,
)
from src.techniques.scripts import generate, technique_params  # noqa: E402

KEY = "acquisition_frac"


@pytest.fixture(scope="module")
def qapp():
    yield QApplication.instance() or QApplication(sys.argv)


def _panel() -> TechniquePanel:
    panel = TechniquePanel()
    panel.set_technique("cv")
    # Rows of the form it started with are deleted by the event loop.
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    return panel


def _form() -> ParameterForm:
    form = ParameterForm()
    form.set_config("cv", {})
    return form


def _widgets(owner) -> dict:
    return getattr(owner, "_param_widgets", None) or owner._widgets  # noqa: SLF001


def _set(owner, e_step: float, scan_rate: float) -> MainsShareEdit:
    widgets = _widgets(owner)
    widgets["e_step"].setValue(e_step)
    widgets["scan_rate"].setValue(scan_rate)
    return widgets[KEY]


def _menu(field: MainsShareEdit) -> list:
    field.fill_menu()
    return field.button.menu().actions()


@pytest.mark.parametrize("make", [_panel, _form], ids=["panel", "step form"])
def test_the_cv_form_has_one_empty_field(qapp, make) -> None:
    owner = make()
    field = _widgets(owner)[KEY]

    assert isinstance(field, MainsShareEdit)
    assert field.text() == ""
    assert "0.25" in field.placeholderText()
    labels = [label.text() for label in owner.findChildren(QLabel)]
    assert labels.count("Measuring share") == 1


def test_an_empty_field_leaves_the_run_as_it_was(qapp) -> None:
    params = _panel().get_params()

    assert KEY not in params
    assert generate("cv", params, [1]) == generate(
        "cv", technique_params("cv"), [1]
    )


@pytest.mark.parametrize("make", [_panel, _form], ids=["panel", "step form"])
def test_the_button_fills_in_the_share_for_the_values_set(qapp, make) -> None:
    owner = make()
    field = _set(owner, 0.005, 0.1)

    sixty, fifty = _menu(field)
    assert sixty.text() == "60 Hz: 0.386 (1 whole cycle, 16.7 ms)"
    assert fifty.text() == "50 Hz: 0.4632 (1 whole cycle, 20.0 ms)"
    sixty.trigger()

    assert field.text() == "0.386"
    assert field.styleSheet() == ""
    params = owner.get_params()
    assert params[KEY] == 0.386
    config = TechniqueConfig(technique="cv", params=params, channels=[1])
    assert "set_acquisition_frac 386m" in generate("cv", config.params, [1])


def test_the_menu_follows_the_step_and_the_scan_rate(qapp) -> None:
    panel = _panel()
    field = _set(panel, 0.01, 0.1)

    assert _menu(field)[0].text() == "60 Hz: 0.3657 (2 whole cycles, 33.3 ms)"


def test_a_point_too_short_is_said_so_and_cannot_be_picked(qapp) -> None:
    panel = _panel()
    field = _set(panel, 0.002, 0.1)

    for action in _menu(field):
        assert not action.isEnabled()
        assert "not possible here" in action.text()
        assert "21.5 ms" in action.toolTip()


def test_a_share_that_no_longer_fits_turns_amber_and_stays(qapp) -> None:
    panel = _panel()
    field = _set(panel, 0.005, 0.1)
    _menu(field)[0].trigger()
    help_text = field.toolTip()

    _set(panel, 0.005, 0.08)

    assert field.text() == "0.386"
    assert "#e69f00" in field.styleSheet()
    assert "1.25 cycles of 60 Hz" in field.toolTip()
    # It is advice only: the run is allowed.
    assert field.problem() is None
    assert panel.param_problem() is None

    _set(panel, 0.005, 0.1)
    assert field.styleSheet() == ""
    assert field.toolTip() == help_text


def test_a_wrong_value_is_red_and_refused(qapp) -> None:
    panel = _panel()
    field = _set(panel, 0.005, 0.1)
    field.setText("1.5")

    assert "#d62728" in field.styleSheet()
    assert "Measuring share must be a number" in panel.param_problem()
    assert optional_param_problem("cv", {KEY: 1.5}) is not None
    field.clear()
    assert field.styleSheet() == ""


def test_the_advice_is_silent_without_a_number_or_a_point_time() -> None:
    assert mains_advice({"e_step": 0.005, "scan_rate": 0.1}, "abc") is None
    assert mains_advice({"e_step": 0.005, "scan_rate": 0.1}, None) is None
    assert mains_advice({"e_step": 0.0, "scan_rate": 0.1}, 0.3) is None
    assert "50 Hz" in mains_advice({"e_step": 0.005, "scan_rate": 0.1}, 0.3)


def test_the_cv_help_text_is_its_own(qapp) -> None:
    panel = _panel()
    text = _widgets(panel)[KEY].toolTip()

    assert text != PARAM_TOOLTIPS[KEY]
    assert "slow wave" in text
    assert "charging current" in text
    assert "Not measured on the instrument with a CV yet" in text
    (label,) = [
        label for label in panel.findChildren(QLabel)
        if label.text() == "Measuring share"
    ]
    assert label.toolTip() == text


def test_a_preset_or_a_run_fills_and_empties_the_field(qapp) -> None:
    panel = _panel()
    field = _widgets(panel)[KEY]

    assert panel.set_params({"e_step": 0.005, KEY: 0.386}, complete=True) == []
    assert field.text() == "0.386"
    assert panel.set_params({"e_step": 0.005}, complete=True) == []
    assert field.text() == ""
