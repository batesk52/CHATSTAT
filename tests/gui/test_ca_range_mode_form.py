"""The CA and CV forms offer the range mode, and no other form does."""

from __future__ import annotations

import os
import sys

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

PyQt6 = pytest.importorskip("PyQt6")

from PyQt6.QtWidgets import QApplication, QComboBox  # noqa: E402

from src.gui.controls import TechniquePanel  # noqa: E402
from src.gui.parameter_form import PARAM_LABELS, ParameterForm  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication(sys.argv)
    yield app


def _items(combo: QComboBox) -> list[str]:
    return [combo.itemText(i) for i in range(combo.count())]


@pytest.mark.parametrize("technique", ["ca", "cv"])
def test_the_form_has_a_range_mode_combo_that_defaults_to_auto(
    qapp, technique: str
) -> None:
    form = ParameterForm()
    form.set_config(technique, {})

    combo = form._widgets["range_mode"]  # noqa: SLF001
    assert isinstance(combo, QComboBox)
    assert _items(combo) == ["auto", "fixed"]
    assert form.get_params()["range_mode"] == "auto"
    assert PARAM_LABELS["range_mode"][0] == "Range selection"


def test_ca_form_round_trips_fixed(qapp) -> None:
    form = ParameterForm()
    form.set_config("ca", {"range_mode": "fixed", "cr": "2u"})

    params = form.get_params()
    assert params["range_mode"] == "fixed"
    assert params["cr"] == "2u"


@pytest.mark.parametrize("technique", ["swv", "ca_alt_mux"])
def test_other_forms_do_not_offer_it(qapp, technique: str) -> None:
    form = ParameterForm()
    form.set_config(technique, {})

    assert "range_mode" not in form.get_params()


def test_eis_form_keeps_its_own_modes(qapp) -> None:
    form = ParameterForm()
    form.set_config("eis", {})

    assert _items(form._widgets["eis_range_mode"]) == [  # noqa: SLF001
        "static", "auto",
    ]
    assert "range_mode" not in form.get_params()


def test_technique_panel_passes_the_mode_to_a_run(qapp) -> None:
    """The panel behind the Start button reads the same widget."""
    panel = TechniquePanel()
    panel.set_technique("ca")

    assert panel.get_params()["range_mode"] == "auto"
    panel.set_params({"range_mode": "fixed"})
    assert panel.get_params()["range_mode"] == "fixed"
