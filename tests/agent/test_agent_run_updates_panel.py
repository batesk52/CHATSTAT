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
    panel.set_params({"cr": "63u", "bw_hz": 10.0, "scan_rate": 0.1})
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
