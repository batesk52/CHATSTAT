"""A CA preset without a range mode puts Range selection back to auto.

Presets saved before the field existed, and the built-in CA preset, have no
``range_mode``. They always ran with autoranging, so loading one must not
leave the form on ``fixed`` because an earlier run was. The two other CA
fields that came later (measuring share, samples per point) are emptied by
such a preset; both rules are checked together here.
"""

from __future__ import annotations

import os
import sys

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

PyQt6 = pytest.importorskip("PyQt6")

from PyQt6.QtWidgets import QApplication  # noqa: E402

from src.data.electrode_presets import ElectrodePresetManager  # noqa: E402
from src.data.presets import Preset, PresetManager  # noqa: E402
from src.gui.main_window import MainWindow  # noqa: E402
from src.techniques.scripts import generate  # noqa: E402

# A CA preset as an earlier version saved it.
_OLD_PARAMS = {
    "t_eq": 0.0,
    "e_dc": 0.25,
    "t_run": 30.0,
    "t_interval": 0.1,
    "cr": "2u",
    "bw_hz": 400,
}


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication(sys.argv)
    yield app


@pytest.fixture()
def window(qapp, tmp_path):
    win = MainWindow()
    # Stores of its own: the person's files are never written.
    win._electrode_mgr = ElectrodePresetManager(  # noqa: SLF001
        str(tmp_path / "e.mux16el")
    )
    win._load_electrode_presets_into_ui()  # noqa: SLF001
    win._preset_mgr = PresetManager(path=str(tmp_path / "store.mux16"))  # noqa: SLF001
    for key, extra in (("old_ca", {}), ("fixed_ca", {"range_mode": "fixed"})):
        win._preset_mgr.add_preset(  # noqa: SLF001
            key,
            Preset(
                name=key,
                technique="ca",
                params={**_OLD_PARAMS, **extra},
                channels=[3],
            ),
        )
    win._load_presets_into_ui()  # noqa: SLF001
    win._tech_panel.set_technique("ca")  # noqa: SLF001
    yield win
    win.close()


def _autorange_line(params) -> str:
    (line,) = [
        text for text in generate("ca", dict(params), [3])
        if text.startswith("set_autoranging")
    ]
    return line


@pytest.mark.parametrize(
    ("preset", "line"),
    [
        ("old_ca", "set_autoranging 100n 2u"),
        ("default_ca", "set_autoranging 100n 100u"),
    ],
)
def test_a_preset_without_a_range_mode_shows_auto(window, preset, line) -> None:
    panel = window._tech_panel  # noqa: SLF001
    panel.set_params(
        {"range_mode": "fixed", "acquisition_frac": 0.373,
         "samples_per_point": 50}
    )

    window._on_preset_selected(preset)  # noqa: SLF001

    params = panel.get_params()
    assert params["range_mode"] == "auto"
    assert "acquisition_frac" not in params
    assert "samples_per_point" not in params
    assert _autorange_line(params) == line


def test_a_preset_with_a_range_mode_keeps_it(window) -> None:
    window._on_preset_selected("fixed_ca")  # noqa: SLF001

    params = window._tech_panel.get_params()  # noqa: SLF001
    assert params["range_mode"] == "fixed"
    assert _autorange_line(params) == "set_autoranging 2u 2u"


def test_a_change_to_a_few_fields_leaves_the_range_mode(window) -> None:
    """Only a whole configuration resets it, not a partial update."""
    panel = window._tech_panel  # noqa: SLF001
    panel.set_params({"range_mode": "fixed"})

    panel.set_params({"t_run": 60.0})

    assert panel.get_params()["range_mode"] == "fixed"


def test_a_preset_of_a_technique_that_is_not_offered_changes_nothing(
    window,
) -> None:
    """The form that is showing belongs to another technique."""
    window._preset_mgr.add_preset(  # noqa: SLF001
        "old_dpv",
        Preset(name="Old DPV", technique="dpv", params={}, channels=[7]),
    )
    panel = window._tech_panel  # noqa: SLF001
    panel.set_params(
        {**_OLD_PARAMS, "range_mode": "fixed", "samples_per_point": 50}
    )
    before = (panel.selected_technique(), panel.get_params())
    wiring = window._wiring_panel.selected_pairs()  # noqa: SLF001

    window._on_preset_selected("old_dpv")  # noqa: SLF001

    assert (panel.selected_technique(), panel.get_params()) == before
    assert window._wiring_panel.selected_pairs() == wiring  # noqa: SLF001
    assert window.statusBar().currentMessage() == (
        'Preset "Old DPV" was not applied: this version does not offer the '
        "technique dpv."
    )


def test_a_technique_without_the_field_loads_as_before(window) -> None:
    window._preset_mgr.add_preset(  # noqa: SLF001
        "an_swv", Preset(name="An SWV", technique="swv", params={}, channels=[7])
    )
    window._on_preset_selected("an_swv")  # noqa: SLF001

    assert window._tech_panel.selected_technique() == "swv"  # noqa: SLF001
    assert "range_mode" not in window._tech_panel.get_params()  # noqa: SLF001


def test_a_cv_preset_without_the_field_goes_back_to_auto(window) -> None:
    panel = window._tech_panel  # noqa: SLF001
    panel.set_technique("cv")
    panel.set_params({"range_mode": "fixed"})

    window._on_preset_selected("default_cv")  # noqa: SLF001

    assert panel.get_params()["range_mode"] == "auto"
