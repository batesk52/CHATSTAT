"""The samples per point in a sequence step.

A CA step can carry ``samples_per_point``. The step's form shows it, an
edit lands on the step, the ``*.mux16seq`` file keeps it, and the run the
step builds gives the instrument ``t_interval / samples_per_point``. A
step without it, and every step of another technique, is as before. A
wrong value stops Run and Save with the number of the step.

The engine is a stand-in that records what it is asked to start. No
instrument is involved.
"""

from __future__ import annotations

import json
import os
import sys

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

PyQt6 = pytest.importorskip("PyQt6")

import PyQt6.QtWidgets as QtWidgets  # noqa: E402
from PyQt6.QtCore import QObject, pyqtSignal  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from src.data.models import TechniqueConfig  # noqa: E402
from src.data.presets import Preset, PresetManager  # noqa: E402
from src.data.sequence import Sequence, SequenceStep, build_config  # noqa: E402
from src.gui.optional_number_edit import OptionalNumberEdit  # noqa: E402
from src.gui.sequence_panel import SequencePanel  # noqa: E402
from src.gui.sequence_step_widget import SequenceStepWidget  # noqa: E402
from src.techniques.scripts import generate  # noqa: E402

KEY = "samples_per_point"

_CA_PARAMS = {
    "t_eq": 0.0,
    "e_dc": 0.25,
    "t_run": 30.0,
    "t_interval": 0.1,
    "cr": "2u",
    "bw_hz": 400,
    "range_mode": "auto",
}

# A sequence file as an earlier version wrote it: one CA step, no
# samples_per_point.
_OLD_SEQUENCE_FILE = """{
  "format": "mux16-sequence",
  "version": 1,
  "name": "sequence",
  "steps": [
    {
      "preset_name": "read",
      "repeat": 2,
      "delay_s": 1.0,
      "technique": "ca",
      "params": {
        "t_eq": 0.0,
        "e_dc": 0.25,
        "t_run": 30.0,
        "t_interval": 0.1,
        "cr": "2u",
        "bw_hz": 400,
        "range_mode": "auto"
      },
      "channels": [
        3
      ],
      "electrode_config_mode": "external",
      "re_ce_channels": [],
      "channels_override": null,
      "mode_override": null
    }
  ]
}"""


class _Engine(QObject):
    """Records each run it is asked to start; never runs one."""

    measurement_finished = pyqtSignal(object)
    measurement_error = pyqtSignal(str)

    def __init__(self) -> None:
        super().__init__()
        self.started: list[TechniqueConfig] = []

    def start_measurement(self, connection, config) -> None:
        self.started.append(config)

    def isRunning(self) -> bool:  # noqa: N802 - Qt naming
        return False

    def abort(self) -> None:
        pass


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication(sys.argv)
    yield app


@pytest.fixture()
def boxes(monkeypatch):
    """Catch the panel's message boxes as "title | text"."""
    shown: list[str] = []
    for name in ("warning", "critical", "information"):
        monkeypatch.setattr(
            QtWidgets.QMessageBox,
            name,
            lambda *args, **kwargs: shown.append(" | ".join(args[1:3])),
        )
    return shown


def _ca_step(samples=None, **params) -> SequenceStep:
    step_params = {**_CA_PARAMS, **params}
    if samples is not None:
        step_params[KEY] = samples
    return SequenceStep(
        preset_name="read", technique="ca", params=step_params, channels=[3]
    )


def _swv_step() -> SequenceStep:
    return SequenceStep.from_preset(
        "swv", Preset(name="SWV", technique="swv", params={}, channels=[1])
    )


def _widget(widget: SequenceStepWidget, name: str):
    return widget._params._widgets[name]  # noqa: SLF001


def _field(widget: SequenceStepWidget) -> OptionalNumberEdit:
    return _widget(widget, KEY)


def _script(config: TechniqueConfig) -> list[str]:
    return generate(
        config.technique,
        dict(config.params),
        list(config.channels),
        re_ce_channels=config.re_ce_channels or None,
    )


def _loops(config: TechniqueConfig) -> list[str]:
    return [line.strip() for line in _script(config) if "meas_loop_ca" in line]


def _panel(tmp_path, *steps: SequenceStep) -> tuple[SequencePanel, _Engine]:
    engine = _Engine()
    panel = SequencePanel(
        preset_manager=PresetManager(path=str(tmp_path / "store.mux16")),
        engine=engine,
        connection_provider=lambda: object(),
    )
    for step in steps:
        panel.add_step(step)
    return panel, engine


# ---------------------------------------------------------------------------
# The step's form
# ---------------------------------------------------------------------------


def test_a_ca_step_shows_its_value_in_the_form(qapp) -> None:
    step = _ca_step(50)
    widget = SequenceStepWidget(step)

    assert isinstance(_field(widget), OptionalNumberEdit)
    assert _field(widget).text() == "50"
    assert _field(widget).styleSheet() == ""
    assert step.params[KEY] == 50  # showing it changed nothing


def test_a_ca_step_without_it_shows_an_empty_field(qapp) -> None:
    step = _ca_step()
    widget = SequenceStepWidget(step)

    assert _field(widget).text() == ""
    assert step.params == _CA_PARAMS


def test_an_edit_lands_on_the_step_and_emptying_removes_the_key(qapp) -> None:
    step = _ca_step()
    widget = SequenceStepWidget(step)

    _field(widget).setText("25")
    assert step.params[KEY] == 25
    assert type(step.params[KEY]) is int
    assert {k: v for k, v in step.params.items() if k != KEY} == _CA_PARAMS

    _field(widget).clear()
    assert KEY not in step.params
    assert step.params == _CA_PARAMS


def test_an_edit_to_another_field_keeps_the_value(qapp) -> None:
    step = _ca_step(50)
    widget = SequenceStepWidget(step)

    _widget(widget, "e_dc").setValue(0.3)

    assert step.params["e_dc"] == pytest.approx(0.3)
    assert step.params[KEY] == 50


def test_a_step_with_a_longer_interval_shows_no_red_border(qapp) -> None:
    """100 samples fit this step's 0.2 s, not the 0.1 s of a new form."""
    widget = SequenceStepWidget(_ca_step(100, t_interval=0.2))

    assert _field(widget).text() == "100"
    assert _field(widget).styleSheet() == ""


def test_the_red_border_follows_the_steps_t_interval(qapp) -> None:
    step = _ca_step(50)
    widget = SequenceStepWidget(step)

    _widget(widget, "t_interval").setValue(0.05)

    assert "border" in _field(widget).styleSheet()
    assert step.params[KEY] == 50  # kept, to be refused at Run


def test_a_step_seeded_from_a_preset_takes_its_value(qapp) -> None:
    preset = Preset(
        name="read", technique="ca", params={**_CA_PARAMS, KEY: 50},
        channels=[3],
    )
    step = SequenceStep.from_preset("read", preset)
    widget = SequenceStepWidget(step)

    assert step.params[KEY] == 50
    assert _field(widget).text() == "50"


def test_a_step_of_another_technique_has_no_field(qapp) -> None:
    widget = SequenceStepWidget(_swv_step())

    assert KEY not in widget._params._widgets  # noqa: SLF001
    assert KEY not in widget._params.get_params()  # noqa: SLF001


# ---------------------------------------------------------------------------
# The file, and the run a step builds
# ---------------------------------------------------------------------------


def test_the_sequence_file_round_trips_the_value(qapp, tmp_path) -> None:
    panel, _ = _panel(tmp_path, _swv_step(), _ca_step(), _ca_step())
    _field(panel._step_widgets()[2]).setText("50")  # noqa: SLF001

    path = str(tmp_path / "seq.mux16seq")
    panel.build_sequence(name="read").save_to_path(path)

    with open(path, encoding="utf-8") as handle:
        saved = json.load(handle)["steps"]
    assert KEY not in saved[0]["params"]
    assert KEY not in saved[1]["params"]
    assert saved[2]["params"][KEY] == 50
    assert saved[2]["params"]["t_interval"] == 0.1

    panel2, _ = _panel(tmp_path)
    panel2.load_sequence(Sequence.load_from_path(path))

    assert panel2.build_sequence(name="read") == panel.build_sequence(
        name="read"
    )
    _, plain, averaged = panel2._step_widgets()  # noqa: SLF001
    assert _field(plain).text() == ""
    assert _field(averaged).text() == "50"


def test_save_and_load_buttons_keep_the_value(
    qapp, tmp_path, monkeypatch, boxes
) -> None:
    path = str(tmp_path / "buttons.mux16seq")
    monkeypatch.setattr(
        QtWidgets.QFileDialog, "getSaveFileName", lambda *a, **k: (path, "")
    )
    monkeypatch.setattr(
        QtWidgets.QFileDialog, "getOpenFileName", lambda *a, **k: (path, "")
    )
    panel, _ = _panel(tmp_path, _ca_step(25))

    panel._on_save_sequence()  # noqa: SLF001
    panel2, _ = _panel(tmp_path)
    panel2._on_load_sequence()  # noqa: SLF001

    assert boxes == []
    (widget,) = panel2._step_widgets()  # noqa: SLF001
    assert widget.step().params[KEY] == 25
    assert _field(widget).text() == "25"


def test_run_starts_the_step_with_the_instruments_interval(
    qapp, tmp_path, boxes
) -> None:
    panel, engine = _panel(tmp_path, _ca_step(), _ca_step(50))

    panel._on_run()  # noqa: SLF001

    assert boxes == []
    (first,) = engine.started  # the stand-in never finishes a step
    queue = [entry.config for entry in panel._runner._queue]  # noqa: SLF001
    assert first is queue[0]
    plain, averaged = queue
    assert KEY not in plain.params
    assert averaged.params[KEY] == 50
    assert averaged.params["t_interval"] == 0.1
    assert _loops(plain) == ["meas_loop_ca p c 250m 100m 30"]
    assert _loops(averaged) == ["meas_loop_ca p c 250m 2m 30"]
    # Nothing else in the script differs.
    assert [
        line.replace(" 2m 30", " 100m 30") for line in _script(averaged)
    ] == _script(plain)
    panel._on_stop()  # noqa: SLF001


# ---------------------------------------------------------------------------
# A wrong value
# ---------------------------------------------------------------------------


def test_run_names_the_step_that_will_leave_samples_out(
    qapp, tmp_path, boxes, monkeypatch
) -> None:
    panel, engine = _panel(
        tmp_path, _ca_step(50), _ca_step(50, t_run=2.05), _ca_step(t_run=2.05)
    )
    asked: list[str] = []
    answer = [QtWidgets.QMessageBox.StandardButton.No]

    def question(*args, **kwargs):
        asked.append(args[2])
        return answer[0]

    monkeypatch.setattr(QtWidgets.QMessageBox, "question", question)

    panel._on_run()  # noqa: SLF001

    # Only step 2 averages and does not divide evenly. "No" starts nothing.
    (text,) = asked
    assert text.startswith("Step 2: t run 2.05 s does not divide into")
    assert "about 25 sample(s)" in text and "Step 1" not in text
    assert text.endswith("Start anyway?")
    assert engine.started == [] and boxes == []

    answer[0] = QtWidgets.QMessageBox.StandardButton.Yes
    panel._on_run()  # noqa: SLF001

    assert len(asked) == 2
    assert len(engine.started) == 1
    panel._on_stop()  # noqa: SLF001


@pytest.mark.parametrize(
    ("steps", "named", "more"),
    [
        (3, 3, None),
        (4, 3, "... and 1 more step(s)."),
        (16, 3, "... and 13 more step(s)."),
    ],
)
def test_the_question_names_the_first_steps_only(
    qapp, tmp_path, boxes, monkeypatch, steps, named, more
) -> None:
    panel, _ = _panel(tmp_path, *[_ca_step(50, t_run=2.05)] * steps)
    asked: list[str] = []

    def question(*args, **kwargs):
        asked.append(args[2])
        return QtWidgets.QMessageBox.StandardButton.No

    monkeypatch.setattr(QtWidgets.QMessageBox, "question", question)
    panel._on_run()  # noqa: SLF001

    (text,) = asked
    parts = text.split("\n\n")
    assert [part.split(":")[0] for part in parts[:named]] == [
        f"Step {n}" for n in range(1, named + 1)
    ]
    assert parts[named:] == ([more] if more else []) + ["Start anyway?"]


@pytest.mark.parametrize(
    ("text", "words"),
    [
        ("1", "Samples per point must be a whole number of 2 or more"),
        ("2.5", "Samples per point must be a whole number of 2 or more"),
        ("abc", "Samples per point must be a whole number of 2 or more"),
        ("100", "Samples per point 100 with t interval 0.1 s"),
        ("3", "Samples per point 3 does not divide t interval 0.1 s"),
    ],
)
def test_run_is_refused_with_the_number_of_the_step(
    qapp, tmp_path, boxes, text: str, words: str
) -> None:
    panel, engine = _panel(tmp_path, _swv_step(), _ca_step())
    _field(panel._step_widgets()[1]).setText(text)  # noqa: SLF001
    started: list[bool] = []
    panel.sequence_started.connect(lambda: started.append(True))

    panel._on_run()  # noqa: SLF001

    assert engine.started == [] and started == []
    assert panel._runner is None  # noqa: SLF001
    (message,) = boxes
    assert "Invalid Sequence" in message
    assert f"Step 2: {words}" in message
    # The wrong value is still on the step and in its field.
    assert _field(panel._step_widgets()[1]).text() == text  # noqa: SLF001


def test_save_is_refused_and_writes_no_file(
    qapp, tmp_path, monkeypatch, boxes
) -> None:
    path = tmp_path / "wrong.mux16seq"
    asked: list[int] = []

    def save_name(*args, **kwargs):
        asked.append(1)
        return str(path), ""

    monkeypatch.setattr(QtWidgets.QFileDialog, "getSaveFileName", save_name)
    panel, _ = _panel(tmp_path, _ca_step())
    _field(panel._step_widgets()[0]).setText("51")  # noqa: SLF001

    panel._on_save_sequence()  # noqa: SLF001

    assert asked == [] and not path.exists()
    (message,) = boxes
    assert "Sequence Not Saved" in message
    assert "Step 1: Samples per point 51 with t interval 0.1 s" in message


def test_a_wrong_value_from_a_file_is_shown_and_stops_the_run(
    qapp, tmp_path, boxes
) -> None:
    """A file edited by hand: the value is shown, never run without it."""
    panel, engine = _panel(tmp_path, _ca_step(2.5))

    assert _field(panel._step_widgets()[0]).text() == "2.5"  # noqa: SLF001
    panel._on_run()  # noqa: SLF001

    assert engine.started == []
    assert "Step 1: Samples per point" in boxes[0]
    with pytest.raises(
        ValueError, match="samples_per_point must be a whole number"
    ):
        build_config(panel.build_sequence().steps[0])


def test_a_step_whose_interval_was_shortened_is_refused(
    qapp, tmp_path, boxes
) -> None:
    panel, engine = _panel(tmp_path, _ca_step(50))
    (widget,) = panel._step_widgets()  # noqa: SLF001

    _widget(widget, "t_interval").setValue(0.05)
    panel._on_run()  # noqa: SLF001

    assert engine.started == []
    (message,) = boxes
    assert "Step 1: Samples per point 50 with t interval 0.05 s" in message
    assert "is 25." in message


def test_the_key_on_a_step_of_another_technique_is_still_refused(
    qapp, tmp_path, boxes
) -> None:
    step = _swv_step()
    step.params[KEY] = 50
    panel, engine = _panel(tmp_path, step)

    panel._on_run()  # noqa: SLF001

    assert engine.started == []
    (message,) = boxes
    assert "Invalid Sequence" in message
    assert "samples_per_point is offered for ['ca', 'cv'] only" in message


# ---------------------------------------------------------------------------
# A sequence file of an earlier version
# ---------------------------------------------------------------------------


def test_an_old_sequence_file_loads_and_runs_as_before(
    qapp, tmp_path, boxes
) -> None:
    path = tmp_path / "old.mux16seq"
    path.write_text(_OLD_SEQUENCE_FILE, encoding="utf-8")
    raw_steps = json.loads(_OLD_SEQUENCE_FILE)["steps"]
    panel, _ = _panel(tmp_path)

    panel.load_sequence(Sequence.load_from_path(str(path)))

    (ca,) = panel.build_sequence().steps
    assert ca.params == raw_steps[0]["params"]
    assert KEY not in ca.params
    assert _field(panel._step_widgets()[0]).text() == ""  # noqa: SLF001
    # Saved again, the step is written exactly as it was.
    again = tmp_path / "again.mux16seq"
    panel.build_sequence(name="sequence").save_to_path(str(again))
    assert json.loads(again.read_text(encoding="utf-8")) == json.loads(
        _OLD_SEQUENCE_FILE
    )

    panel._on_run()  # noqa: SLF001

    assert boxes == []
    configs = [entry.config for entry in panel._runner._queue]  # noqa: SLF001
    assert [c.technique for c in configs] == ["ca", "ca"]  # repeat 2
    for config in configs:
        assert KEY not in config.params
        assert _loops(config) == ["meas_loop_ca p c 250m 100m 30"]
    assert _script(configs[0]) == generate(
        "ca", raw_steps[0]["params"], [3], re_ce_channels=[15]
    )
    panel._on_stop()  # noqa: SLF001
