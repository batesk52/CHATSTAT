"""An agent-started run shows its technique and settings in the panel.

The Technique panel kept showing the person's last pick (CA, 100u,
400 Hz) while the agent ran a CV at 63u and 10 Hz. The adapter now calls
a callback with the run's config, and the panel matches numeric combo
values (``10.0`` against the item ``"10"``) or adds a value its ladder
does not list.
"""

from __future__ import annotations

import sys

import pytest

from src.agent.engine_adapter import EngineAdapter


@pytest.fixture(scope="module")
def qapp():
    qtwidgets = pytest.importorskip("PyQt6.QtWidgets")
    app = qtwidgets.QApplication.instance()
    return app or qtwidgets.QApplication(sys.argv)


class _Engine:
    def start_measurement(self, connection, config) -> None:
        pass


class _FailingEngine:
    def start_measurement(self, connection, config) -> None:
        raise RuntimeError("busy")


def test_callback_gets_the_config_after_start() -> None:
    seen = []
    adapter = EngineAdapter(_Engine(), object(), on_agent_run_started=seen.append)
    config = object()
    adapter._start_agent_run(config)  # noqa: SLF001
    assert seen == [config]


def test_no_callback_when_start_fails() -> None:
    seen = []
    adapter = EngineAdapter(
        _FailingEngine(), object(), on_agent_run_started=seen.append
    )
    with pytest.raises(RuntimeError):
        adapter._start_agent_run(object())  # noqa: SLF001
    assert seen == []


def test_a_failing_callback_does_not_fail_the_run() -> None:
    def boom(_config) -> None:
        raise ValueError("display only")

    adapter = EngineAdapter(_Engine(), object(), on_agent_run_started=boom)
    adapter._start_agent_run(object())  # noqa: SLF001
    assert adapter.agent_run_active is True


def test_panel_shows_cv_at_63u_and_10_hz(qapp) -> None:
    from src.gui.controls import TechniquePanel

    panel = TechniquePanel()
    panel.set_technique("ca")
    panel.set_technique("cv")
    panel.set_params(
        {"cr": "63u", "bw_hz": 10.0, "scan_rate": 0.1}, add_unlisted=True
    )
    widgets = panel._param_widgets  # noqa: SLF001
    assert widgets["cr"].currentText() == "63u"
    assert widgets["bw_hz"].currentText() == "10"
    assert widgets["scan_rate"].value() == pytest.approx(0.1)


def test_panel_matches_a_listed_bandwidth_given_as_float(qapp) -> None:
    from src.gui.controls import TechniquePanel

    panel = TechniquePanel()
    panel.set_technique("cv")
    count = panel._param_widgets["bw_hz"].count()  # noqa: SLF001
    panel.set_params({"bw_hz": 40.0})
    combo = panel._param_widgets["bw_hz"]  # noqa: SLF001
    assert combo.currentText() == "40"
    assert combo.count() == count


def test_a_preset_value_the_list_does_not_hold_is_ignored(qapp) -> None:
    """Presets and imported files never add values: a typo is not sent."""
    from src.gui.controls import TechniquePanel

    panel = TechniquePanel()
    panel.set_technique("cv")
    widgets = panel._param_widgets  # noqa: SLF001
    cr_before = widgets["cr"].currentText()
    bw_before = widgets["bw_hz"].currentText()
    cr_count = widgets["cr"].count()
    bw_count = widgets["bw_hz"].count()
    panel.set_params({"cr": "5x", "bw_hz": "auto"})
    assert widgets["cr"].currentText() == cr_before
    assert widgets["bw_hz"].currentText() == bw_before
    assert widgets["cr"].count() == cr_count
    assert widgets["bw_hz"].count() == bw_count


def test_a_none_value_leaves_the_field_alone(qapp) -> None:
    from src.gui.controls import TechniquePanel

    panel = TechniquePanel()
    panel.set_technique("cv")
    widgets = panel._param_widgets  # noqa: SLF001
    before = panel.get_params()
    panel.set_params(
        {"cr": None, "bw_hz": None, "scan_rate": None}, add_unlisted=True
    )
    assert widgets["cr"].currentIndex() >= 0
    assert widgets["bw_hz"].currentIndex() >= 0
    assert panel.get_params() == before


def test_the_window_shows_agent_values_the_list_does_not_hold(qapp) -> None:
    """The window's handler adds unlisted values (the run is using them)."""
    from types import SimpleNamespace

    from src.gui.controls import TechniquePanel
    from src.gui.main_window import MainWindow

    panel = TechniquePanel()
    host = SimpleNamespace(_tech_panel=panel)
    config = SimpleNamespace(technique="cv", params={"bw_hz": 10.0})
    MainWindow._show_agent_run_settings(host, config)
    assert panel.selected_technique() == "cv"
    assert panel._param_widgets["bw_hz"].currentText() == "10"  # noqa: SLF001
