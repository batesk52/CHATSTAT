"""An agent-started run shows its technique and settings in the panel.

The Technique panel kept showing the person's last pick (CA, 100u,
400 Hz) while the agent ran a CV at 63u and 10 Hz. The adapter now calls
a callback with the run's config once the engine accepts the start, and
the window shows those settings when the run really starts
(``measurement_started``), never for a run that failed first.

The panel matches numeric dropdown values (``10.0`` against the item
``"10"``). A value its list does not hold is skipped, except a bandwidth
number, which is added as one extra item.
"""

from __future__ import annotations

import os
import sys

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from src.agent.engine_adapter import (  # noqa: E402
    EngineAdapter,
    build_technique_config,
)


@pytest.fixture(scope="module")
def qapp():
    qtwidgets = pytest.importorskip("PyQt6.QtWidgets")
    app = qtwidgets.QApplication.instance()
    return app or qtwidgets.QApplication(sys.argv)


@pytest.fixture
def window(qapp):
    from PyQt6.QtCore import QCoreApplication, QEvent

    from src.gui.main_window import MainWindow

    win = MainWindow()
    try:
        yield win
    finally:
        win.close()
        # Delete it now. Left to the garbage collector, its plots can go in
        # the middle of a later test's event loop, which crashes Python.
        win.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


@pytest.fixture
def panel(qapp):
    from src.gui.controls import TechniquePanel

    return TechniquePanel()


class _Engine:
    def start_measurement(self, connection, config) -> None:
        pass


class _FailingEngine:
    def start_measurement(self, connection, config) -> None:
        raise RuntimeError("busy")


# ---- adapter ----------------------------------------------------------------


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


# ---- panel ------------------------------------------------------------------


def test_panel_shows_cv_at_63u_and_10_hz(panel) -> None:
    panel.set_technique("ca")
    panel.set_technique("cv")
    skipped = panel.set_params({"cr": "63u", "bw_hz": 10.0, "scan_rate": 0.1})
    widgets = panel._param_widgets  # noqa: SLF001
    assert skipped == []
    assert widgets["cr"].currentText() == "63u"
    assert widgets["bw_hz"].currentText() == "10"
    assert panel.get_params()["bw_hz"] == 10.0
    assert widgets["scan_rate"].value() == pytest.approx(0.1)


def test_panel_matches_a_listed_bandwidth_given_as_float(panel) -> None:
    panel.set_technique("cv")
    count = panel._param_widgets["bw_hz"].count()  # noqa: SLF001
    panel.set_params({"bw_hz": 40.0})
    combo = panel._param_widgets["bw_hz"]  # noqa: SLF001
    assert combo.currentText() == "40"
    assert combo.count() == count


def test_values_the_list_does_not_hold_are_skipped(panel) -> None:
    """A current range or a non-number bandwidth is never added."""
    panel.set_technique("cv")
    widgets = panel._param_widgets  # noqa: SLF001
    before = panel.get_params()
    counts = {n: widgets[n].count() for n in ("cr", "bw_hz")}
    skipped = panel.set_params({"cr": "10u", "bw_hz": "auto"})
    assert sorted(skipped) == ["bw_hz", "cr"]
    assert panel.get_params() == before
    assert {n: widgets[n].count() for n in ("cr", "bw_hz")} == counts


def test_bad_bandwidth_numbers_are_skipped(panel) -> None:
    panel.set_technique("cv")
    combo = panel._param_widgets["bw_hz"]  # noqa: SLF001
    count = combo.count()
    for bad in (0, -5.0, float("inf"), float("nan"), True):
        assert panel.set_params({"bw_hz": bad}) == ["bw_hz"]
    assert combo.count() == count


def test_a_bandwidth_given_as_text_is_stored_as_a_number(panel) -> None:
    panel.set_technique("cv")
    panel.set_params({"bw_hz": "10"})
    assert panel.get_params()["bw_hz"] == 10.0


def test_added_bandwidths_do_not_pile_up(panel) -> None:
    panel.set_technique("cv")
    combo = panel._param_widgets["bw_hz"]  # noqa: SLF001
    count = combo.count()
    for hz in (10.0, 20.0, 30.0, 10.0):
        panel.set_params({"bw_hz": hz})
    assert combo.count() == count + 1
    assert combo.currentText() == "10"


def test_a_saved_unlisted_bandwidth_loads_back(panel) -> None:
    """Preset round trip: 10 Hz saved after an agent run loads as 10 Hz."""
    panel.set_technique("cv")
    panel.set_params({"bw_hz": 10.0})
    saved = panel.get_params()
    panel.set_technique("ca")
    panel.set_technique("cv")  # rebuilds the fields: the extra item is gone
    assert panel.set_params(saved) == []
    assert panel.get_params()["bw_hz"] == 10.0


def test_a_none_value_leaves_the_field_alone(panel) -> None:
    panel.set_technique("cv")
    widgets = panel._param_widgets  # noqa: SLF001
    before = panel.get_params()
    panel.set_params({"cr": None, "bw_hz": None, "scan_rate": None})
    assert widgets["cr"].currentIndex() >= 0
    assert widgets["bw_hz"].currentIndex() >= 0
    assert panel.get_params() == before


def test_a_bad_value_skips_only_that_field(panel) -> None:
    panel.set_technique("cv")
    skipped = panel.set_params({"scan_rate": "fast", "e_begin": 0.3})
    assert skipped == ["scan_rate"]
    assert panel.get_params()["e_begin"] == pytest.approx(0.3)


# ---- window -----------------------------------------------------------------


def _cv_10_hz():
    return build_technique_config(
        "cv", {"cr": "63u", "bw_hz": 10.0, "scan_rate": 0.05}
    )


def test_the_window_wires_the_adapter_to_the_panel(window) -> None:
    adapter = window._agent_adapter  # noqa: SLF001
    assert adapter is not None
    assert (
        adapter._on_agent_run_started  # noqa: SLF001
        == window._show_agent_run_settings  # noqa: SLF001
    )


def test_the_panel_changes_only_when_the_run_starts(window) -> None:
    tech = window._tech_panel  # noqa: SLF001
    tech.set_technique("ca")
    window._show_agent_run_settings(_cv_10_hz())  # noqa: SLF001
    assert tech.selected_technique() == "ca"

    window._agent_adapter._agent_run_active = True  # noqa: SLF001
    window._on_measurement_started("cv")  # noqa: SLF001
    params = tech.get_params()
    assert tech.selected_technique() == "cv"
    assert params["cr"] == "63u"
    assert params["bw_hz"] == 10.0
    assert params["scan_rate"] == pytest.approx(0.05)
    assert tech._preset_combo.currentIndex() == 0  # noqa: SLF001


def test_a_run_that_fails_before_it_starts_leaves_the_panel(window) -> None:
    tech = window._tech_panel  # noqa: SLF001
    tech.set_technique("ca")
    before = tech.get_params()
    window._show_agent_run_settings(_cv_10_hz())  # noqa: SLF001

    # Agent-attributed, so the error takes the modal-free path.
    window._agent_adapter._agent_run_active = True  # noqa: SLF001
    window._on_measurement_error("Script generation failed: x")  # noqa: SLF001
    # The person's next run starts: the failed run's settings never show.
    window._on_measurement_started("ca")  # noqa: SLF001
    assert tech.selected_technique() == "ca"
    assert tech.get_params() == before


_ON_5 = {"channels": [5], "re_ce_channels": [5]}


def _start_agent_run(window, config) -> None:
    window._show_agent_run_settings(config)  # noqa: SLF001
    window._agent_adapter._agent_run_active = True  # noqa: SLF001
    window._on_measurement_started(config.technique)  # noqa: SLF001


@pytest.mark.parametrize(
    "channels, re_ce",
    [([5], [5]), ([2, 7], [2, 7]), ([3, 4], [15, 15]), ([16], [16])],
)
def test_the_electrode_table_shows_the_run(window, channels, re_ce) -> None:
    table = window._wiring_panel  # noqa: SLF001
    table.set_pairs([1], [15])
    config = build_technique_config(
        "cv", {"channels": channels, "re_ce_channels": re_ce}
    )
    window._show_agent_run_settings(config)  # noqa: SLF001
    assert table.selected_pairs() == ([1], [15])  # not before it starts

    _start_agent_run(window, config)
    assert table.selected_pairs() == (channels, re_ce)


def test_a_run_without_wiring_shows_the_shared_position(window) -> None:
    table = window._wiring_panel  # noqa: SLF001
    table.set_pairs([5], [5])
    _start_agent_run(
        window, build_technique_config("ca", {"channels": [1, 2]})
    )
    assert table.selected_pairs() == ([1, 2], [15, 15])


def test_the_setup_row_no_longer_names_another_setup(window) -> None:
    window._on_electrode_preset_selected("die_16_external")  # noqa: SLF001
    row = window._electrode_config_panel  # noqa: SLF001
    assert row.selected_electrode_preset() == "die_16_external"
    _start_agent_run(
        window,
        build_technique_config("cv", _ON_5),
    )
    assert not row.selected_electrode_preset()


def test_a_run_that_fails_before_it_starts_leaves_the_table(window) -> None:
    table = window._wiring_panel  # noqa: SLF001
    table.set_pairs([1], [15])
    window._show_agent_run_settings(  # noqa: SLF001
        build_technique_config("cv", _ON_5)
    )
    window._agent_adapter._agent_run_active = True  # noqa: SLF001
    window._on_measurement_error("Script generation failed: x")  # noqa: SLF001
    window._on_measurement_started("cv")  # noqa: SLF001
    assert table.selected_pairs() == ([1], [15])


@pytest.mark.parametrize("before, given, shown", [
    (None, 60, 60), (None, 50, 50), (60, 0, None), (60, None, 60),
    (None, None, None),
])
def test_the_mains_switch_shows_what_the_agent_gave(
    window, before, given, shown
) -> None:
    from src.data.app_settings import get_mains_cancelling_hz

    switch = window._tech_panel.mains_switch  # noqa: SLF001
    switch.set_mains_hz(before)
    config = build_technique_config("cv", _ON_5)
    config.mains_hz = given
    window._show_agent_run_settings(config)  # noqa: SLF001
    assert switch.mains_hz() == before  # not before it starts

    _start_agent_run(window, config)

    assert switch.mains_hz() == shown
    assert window._mains_hz == shown  # noqa: SLF001 - for the next agent run
    assert get_mains_cancelling_hz() == before  # the person's saved choice


def test_start_after_an_agent_run_works_the_share_out_again(window) -> None:
    """The form keeps no share, so another scan rate gets its own."""
    from src.techniques.mains_cancel import cancel_mains

    asked = {"e_step": 0.005, "scan_rate": 0.1, "cr": "2u"}
    ran = cancel_mains("cv", asked, 60).params
    config = build_technique_config("cv", {**ran, **_ON_5})
    config.mains_hz = 60
    _start_agent_run(window, config)
    panel = window._tech_panel  # noqa: SLF001

    assert "acquisition_frac" not in panel.get_params()
    assert panel.mains_settings().params == config.params
    panel.set_params({"scan_rate": 0.2})
    assert panel.mains_settings().params["acquisition_frac"] == 0.772
    panel.mains_switch.set_mains_hz(None)
    assert panel.mains_settings() is None


def test_a_ca_form_shows_what_the_agent_asked_for(window) -> None:
    """Not the samples and the bandwidth the switch worked out for it."""
    from src.techniques.mains_cancel import cancel_mains
    from src.techniques.scripts import technique_params

    asked = {
        **technique_params("ca"),
        "t_interval": 0.1, "t_run": 20.0, "e_dc": 0.35, "cr": "2u", "bw_hz": 40,
    }
    ran = cancel_mains("ca", asked, 60).params
    config = build_technique_config("ca", {**ran, **_ON_5})
    config.mains_hz, config.asked_params = 60, asked
    _start_agent_run(window, config)
    panel = window._tech_panel  # noqa: SLF001

    assert ran["samples_per_point"] == 50 and ran["bw_hz"] == 400
    assert panel.get_params() == asked
    assert window._wiring_panel.selected_pairs() == ([5], [5])  # noqa: SLF001
    # Start repeats the run, and another interval gets its own number.
    assert panel.mains_settings().params == config.params
    panel.set_params({"t_interval": 0.05})
    assert panel.mains_settings().params["samples_per_point"] == 25
    panel.mains_switch.set_mains_hz(None)
    assert panel.mains_settings() is None
    assert "samples_per_point" not in panel.get_params()


def test_samples_the_agent_asked_for_itself_still_show(window) -> None:
    config = build_technique_config("ca", {"samples_per_point": 10, **_ON_5})
    _start_agent_run(window, config)

    params = window._tech_panel.get_params()  # noqa: SLF001
    assert params["samples_per_point"] == 10


def test_a_range_the_panel_cannot_show_is_named(window) -> None:
    tech = window._tech_panel  # noqa: SLF001
    config = build_technique_config("eis", {"cr": "63u"})
    window._show_agent_run_settings(config)  # noqa: SLF001
    window._agent_adapter._agent_run_active = True  # noqa: SLF001
    window._on_measurement_started("eis")  # noqa: SLF001
    cr = tech._param_widgets["cr"]  # noqa: SLF001
    assert tech.selected_technique() == "eis"
    assert cr.findText("63u") == -1
    assert "63u" in window.statusBar().currentMessage()
