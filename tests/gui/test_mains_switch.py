"""The Mains noise cancelling switch: the panel, Start, sequences, presets."""

from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PyQt6")

from src.data import app_settings  # noqa: E402
from src.data.sequence import SequenceStep  # noqa: E402
from src.gui.controls import TechniquePanel  # noqa: E402
from src.gui.main_window import MainWindow  # noqa: E402
from tests.gui.test_ca_samples_per_point_sequence import (  # noqa: E402, F401
    _panel,
    boxes,
)
from tests.gui.test_ca_samples_per_point_window import (  # noqa: E402, F401
    _answer,
    _name_prompt,
    _script,
    _widget,
    qapp,
    window,
)

KEY = "samples_per_point"
SHARE = "acquisition_frac"


def _switch(win):
    return win._tech_panel.mains_switch  # noqa: SLF001


def _cv(win) -> None:
    """Set the CV form as it is used on gold strips."""
    win._tech_panel.set_technique("cv")  # noqa: SLF001
    win._tech_panel.set_params(  # noqa: SLF001
        {"e_begin": 0.0, "e_vertex1": 0.5, "e_vertex2": 0.0,
         "e_step": 0.005, "scan_rate": 0.1, "cr": "63u"}
    )


def test_the_panel_alone_has_it_off(qapp) -> None:  # noqa: F811
    panel = TechniquePanel()

    assert panel.mains_switch.mains_hz() is None
    assert panel.mains_switch.note() == ""
    assert panel.mains_settings() is None


@pytest.mark.parametrize("technique", ["ca", "cv", "swv", "ca_alt_mux"])
def test_switched_off_the_script_is_the_old_one(window, technique) -> None:  # noqa: F811
    panel = window._tech_panel  # noqa: SLF001
    panel.set_technique(technique)
    if technique == "cv":
        _cv(window)
    window._on_start_measurement()  # noqa: SLF001
    _switch(window).set_mains_hz(60)
    _switch(window).set_mains_hz(None)
    window._on_start_measurement()  # noqa: SLF001

    first, second = window._started  # noqa: SLF001
    assert first.params == panel.get_params()
    assert _script(first) == _script(second)


def test_the_note_follows_the_form(qapp) -> None:  # noqa: F811
    panel = TechniquePanel()
    switch = panel.mains_switch
    panel.set_technique("swv")
    switch.set_mains_hz(60)

    assert switch.note().startswith("Not cancelled for this run.")
    assert "30 Hz" in switch.note()
    panel._param_widgets["frequency"].setValue(30)  # noqa: SLF001
    assert "cancels in the net current" in switch.note()
    panel.set_technique("ca")
    assert "mean of 50 fast samples over 6 mains cycles" in switch.note()
    panel.set_params({"t_interval": 0.05})
    assert "mean of 25 fast samples" in switch.note()
    panel.set_technique("cv")
    panel.set_params({"e_step": 0.005, "scan_rate": 0.1})
    assert "1 mains cycle: 16.7 of the 48.4 ms of its step" in switch.note()
    panel.set_params({"scan_rate": 0.2})
    assert "16.7 of the 24.2 ms of its step (measuring share 0.772" in switch.note()
    panel.set_params({"e_step": 0.002, "scan_rate": 0.1})
    assert switch.note().startswith("Not cancelled for this run.")
    assert "E step 0.0027 V or more at 0.1 V/s" in switch.note()
    panel.set_technique("eis")
    assert "runs as set" in switch.note()
    switch.set_mains_hz(None)
    assert switch.note() == ""


def test_start_runs_a_cv_without_hum_and_leaves_the_form(window) -> None:  # noqa: F811
    _cv(window)
    _switch(window).set_mains_hz(60)

    window._on_start_measurement()  # noqa: SLF001

    (config,) = window._started  # noqa: SLF001
    assert config.params[SHARE] == 0.386
    script = _script(config)
    assert "set_acquisition_frac 386m" in script
    assert "meas_loop_cv p c 0m 500m 0m 5m 100m" in script
    assert SHARE not in window._tech_panel._param_widgets  # noqa: SLF001
    assert SHARE not in window._tech_panel.get_params()  # noqa: SLF001


def test_start_runs_a_ca_without_hum(window) -> None:  # noqa: F811
    _switch(window).set_mains_hz(50)

    window._on_start_measurement()  # noqa: SLF001

    (config,) = window._started  # noqa: SLF001
    assert config.params[KEY] == 50
    assert any(" 200m 2m 10" in line for line in _script(config))


def test_start_asks_when_the_run_cannot_be_helped(window, monkeypatch) -> None:  # noqa: F811
    window._tech_panel.set_technique("swv")  # noqa: SLF001
    _switch(window).set_mains_hz(60)

    asked = _answer(monkeypatch, "No")
    window._on_start_measurement()  # noqa: SLF001
    assert window._started == []  # noqa: SLF001
    assert asked[0].startswith("Mains Noise Not Cancelled | At a frequency of 25")

    _answer(monkeypatch, "Yes")
    window._on_start_measurement()  # noqa: SLF001
    (config,) = window._started  # noqa: SLF001
    assert config.params["frequency"] == 25


def test_eis_runs_as_set_without_a_question(window, monkeypatch) -> None:  # noqa: F811
    window._tech_panel.set_technique("eis")  # noqa: SLF001
    _switch(window).set_mains_hz(60)
    asked = _answer(monkeypatch, "No")

    window._on_start_measurement()  # noqa: SLF001

    assert asked == []
    (config,) = window._started  # noqa: SLF001
    assert config.params == window._tech_panel.get_params()  # noqa: SLF001


def test_samples_left_out_at_the_end_are_asked_about_too(
    window, monkeypatch  # noqa: F811
) -> None:
    _widget(window, "t_run").setValue(2.05)
    _switch(window).set_mains_hz(60)
    asked = _answer(monkeypatch, "Yes")

    window._on_start_measurement()  # noqa: SLF001

    assert [text.split(" | ")[0] for text in asked] == ["Samples Will Be Left Out"]
    assert len(window._started) == 1  # noqa: SLF001


def test_a_preset_saved_with_it_on_holds_what_the_form_shows(
    window, monkeypatch  # noqa: F811
) -> None:
    _cv(window)
    _switch(window).set_mains_hz(60)
    _name_prompt(monkeypatch, "Plain")

    window._on_save_preset()  # noqa: SLF001

    params = window._preset_mgr.get_preset("plain").params  # noqa: SLF001
    assert SHARE not in params


def test_the_choice_is_kept_for_the_next_start(window) -> None:  # noqa: F811
    _switch(window).set_mains_hz(60)
    assert app_settings.get_mains_cancelling_hz() == 60
    assert window._mains_hz == 60  # noqa: SLF001

    other = MainWindow()
    try:
        assert _switch(other).mains_hz() == 60
        assert other._mains_hz == 60  # noqa: SLF001
    finally:
        other.close()

    _switch(window).set_mains_hz(None)
    assert app_settings.get_mains_cancelling_hz() is None

    other = MainWindow()
    try:
        assert _switch(other).mains_hz() is None
        assert other._mains_hz is None  # noqa: SLF001
    finally:
        other.close()


def test_a_new_window_cancels_60_hz(qapp) -> None:  # noqa: F811
    """Nobody has to know about the switch to get a CV without hum."""
    win = MainWindow()
    try:
        assert _switch(win).mains_hz() == 60
        assert win._mains_hz == 60  # noqa: SLF001 - for the agent's runs
        assert win._sequence_panel._mains_provider() == 60  # noqa: SLF001
        _cv(win)
        settings = win._tech_panel.mains_settings()  # noqa: SLF001
        assert settings.params[SHARE] == 0.386
        assert "16.7 of the 48.4 ms" in _switch(win).note()
    finally:
        win.close()


@pytest.mark.parametrize("stored", [None, 55, "60", True, [], -60])
def test_a_stored_value_that_cannot_be_used_is_the_default(stored) -> None:
    app_settings._write({"mains_cancelling_hz": stored})  # noqa: SLF001

    assert app_settings.get_mains_cancelling_hz() == 60


def test_off_is_a_stored_choice() -> None:
    assert app_settings.get_mains_cancelling_hz() == 60
    app_settings.set_mains_cancelling_hz(None)
    assert app_settings._read(None)["mains_cancelling_hz"] == 0  # noqa: SLF001
    assert app_settings.get_mains_cancelling_hz() is None


def _step(technique: str, **params) -> SequenceStep:
    return SequenceStep(
        preset_name=technique, technique=technique, params=params, channels=[3]
    )


def test_a_sequence_uses_it_for_the_steps_it_can(
    qapp, tmp_path, boxes, monkeypatch  # noqa: F811
) -> None:
    ca = _step("ca", e_dc=0.25, t_run=2.0, t_interval=0.1)
    panel, engine = _panel(tmp_path, ca, _step("swv", frequency=25.0))
    asked = _answer(monkeypatch, "Yes")

    panel.set_mains_provider(lambda: 60)
    panel._on_run()  # noqa: SLF001

    (text,) = asked
    assert text.startswith("Mains Noise Not Cancelled | Step 2: At a frequency")
    assert engine.started[0].params[KEY] == 50
    queue = panel._runner._queue  # noqa: SLF001
    assert queue[1].config.params["frequency"] == 25.0
    # The steps, and so a saved sequence, stay as they were set.
    assert KEY not in panel.build_sequence().steps[0].params
    panel._on_stop()  # noqa: SLF001


def test_a_sequence_with_it_off_is_as_before(
    qapp, tmp_path, boxes, monkeypatch  # noqa: F811
) -> None:
    panel, engine = _panel(tmp_path, _step("ca", t_run=2.0), _step("swv"))
    asked = _answer(monkeypatch, "No")

    panel._on_run()  # noqa: SLF001

    assert asked == [] and KEY not in engine.started[0].params
    panel._on_stop()  # noqa: SLF001


def test_the_alternating_ca_asks_when_a_round_no_longer_fits(
    window, monkeypatch  # noqa: F811
) -> None:
    window._tech_panel.set_technique("ca_alt_mux")  # noqa: SLF001
    window._tech_panel.set_params({"t_interval": 1.0})  # noqa: SLF001
    _switch(window).set_mains_hz(60)
    assert "Each visit takes 0.04 s longer." in _switch(window).note()

    # The note follows the electrode table too.
    window._wiring_panel.set_pairs(list(range(1, 9)), [15] * 8)  # noqa: SLF001
    assert _switch(window).note().startswith("Not cancelled for this run.")
    assert "Use a t interval of 1.2 s or more" in _switch(window).note()

    asked = _answer(monkeypatch, "No")
    window._on_start_measurement()  # noqa: SLF001
    assert window._started == []  # noqa: SLF001
    assert asked[0].startswith("Mains Noise Not Cancelled | Averaging")

    _answer(monkeypatch, "Yes")
    window._on_start_measurement()  # noqa: SLF001
    (config,) = window._started  # noqa: SLF001
    assert config.params["samples_per_visit"] == 1


def test_a_sequence_asks_about_the_rounds_of_a_step(
    qapp, tmp_path, boxes, monkeypatch  # noqa: F811
) -> None:
    step = _step("ca_alt_mux", t_interval=1.0)
    step.channels = list(range(1, 9))
    panel, engine = _panel(tmp_path, step)
    panel.set_mains_provider(lambda: 60)
    asked = _answer(monkeypatch, "Yes")

    panel._on_run()  # noqa: SLF001

    (text,) = asked
    assert text.startswith("Mains Noise Not Cancelled | Step 1: Averaging")
    assert engine.started[0].params.get("samples_per_visit", 1) == 1
    assert "Mains" not in panel._progress_label.text()  # noqa: SLF001
    panel._on_stop()  # noqa: SLF001


def test_a_sequence_says_which_steps_run_with_other_settings(
    qapp, tmp_path, boxes, monkeypatch  # noqa: F811
) -> None:
    ca = {"t_run": 2.0, "t_interval": 0.1}
    panel, engine = _panel(
        tmp_path, _step("swv", frequency=14.5), _step("ca", **ca, bw_hz=4),
        _step("cv"), _step("eis"), _step("cv"),
    )
    asked = _answer(monkeypatch, "No")
    panel.set_mains_provider(lambda: 60)

    panel._on_run()  # noqa: SLF001

    line = (
        "Mains noise cancelling (60 Hz), steps as listed: "
        "step 1 with Frequency 15 Hz; "
        "step 2 with Samples per point 50, Max Bandwidth 400 Hz; "
        "step 3, 5 with Measuring share 0.3657."
    )
    label = panel._progress_label  # noqa: SLF001
    assert asked == [] and boxes == []
    assert label.text() == f"Step 0 of 5. {line}"
    assert engine.started[0].params["frequency"] == 15
    engine.measurement_finished.emit(object())
    assert label.text() == f"Step 1 of 5. {line}"
    panel._on_stop()  # noqa: SLF001

    panel.set_mains_provider(lambda: None)
    panel._on_run()  # noqa: SLF001
    assert label.text() == "Step 0 of 5"
    panel._on_stop()  # noqa: SLF001


@pytest.mark.parametrize("check", ["mains_notices", "left_over_notices"])
def test_an_error_in_the_checks_before_run_is_shown(
    qapp, tmp_path, boxes, monkeypatch, check  # noqa: F811
) -> None:
    def fails() -> list[str]:
        raise ValueError("t_interval cannot be used")

    panel, engine = _panel(tmp_path, _step("ca"))
    monkeypatch.setattr(panel, check, fails)

    panel._on_run()  # noqa: SLF001

    assert boxes == [
        "Invalid Sequence | Cannot start the sequence: "
        "t_interval cannot be used"
    ]
    assert engine.started == [] and panel._runner is None  # noqa: SLF001


def test_a_step_between_two_microseconds_can_still_be_run(
    qapp, tmp_path, boxes, monkeypatch  # noqa: F811
) -> None:
    step = _step("ca", t_run=2.0, t_interval=0.0333333)
    panel, engine = _panel(tmp_path, step)
    panel.set_mains_provider(lambda: 60)
    asked = _answer(monkeypatch, "Yes")

    panel._on_run()  # noqa: SLF001

    assert "Use 0.033333 s." in asked[0] and boxes == []
    assert KEY not in engine.started[0].params
    panel._on_stop()  # noqa: SLF001
