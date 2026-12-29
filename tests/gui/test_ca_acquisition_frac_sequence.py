"""The measuring share in a sequence step.

A CA step can carry ``acquisition_frac``. The step's form shows it, an
edit lands on the step, the ``*.mux16seq`` file keeps it, and the run the
step builds sends the one extra line. A step without it, and every step of
another technique, is as before. A wrong value stops Run and Save with the
number of the step.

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

KEY = "acquisition_frac"

_CA_PARAMS = {
    "t_eq": 0.0,
    "e_dc": 0.25,
    "t_run": 30.0,
    "t_interval": 0.1,
    "cr": "2u",
    "bw_hz": 400,
    "range_mode": "auto",
}

# A sequence file as an earlier version wrote it: a CV step and a CA step,
# no acquisition_frac, no electrode_setup.
_OLD_SEQUENCE_FILE = """{
  "format": "mux16-sequence",
  "version": 1,
  "name": "sequence",
  "steps": [
    {
      "preset_name": "default_cv",
      "repeat": 1,
      "delay_s": 0.0,
      "technique": "cv",
      "params": {
        "t_eq": 2.0,
        "e_begin": -0.5,
        "e_vertex1": 0.5,
        "e_vertex2": -0.5,
        "e_step": 0.01,
        "scan_rate": 0.1,
        "n_scans": 1,
        "cr": "100u",
        "bw_hz": 400
      },
      "channels": [
        1
      ],
      "electrode_config_mode": "external",
      "re_ce_channels": [],
      "channels_override": null,
      "mode_override": null
    },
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


def _ca_step(share=None, **extra) -> SequenceStep:
    params = dict(_CA_PARAMS)
    if share is not None:
        params[KEY] = share
    return SequenceStep(
        preset_name="read", technique="ca", params=params, channels=[3],
        **extra,
    )


def _cv_step() -> SequenceStep:
    return SequenceStep.from_preset(
        "cv", Preset(name="CV", technique="cv", params={}, channels=[1])
    )


def _swv_step() -> SequenceStep:
    return SequenceStep.from_preset(
        "swv", Preset(name="SWV", technique="swv", params={}, channels=[1])
    )


def _field(widget: SequenceStepWidget) -> OptionalNumberEdit:
    return widget._params._widgets[KEY]  # noqa: SLF001


def _script(config: TechniqueConfig) -> list[str]:
    return generate(
        config.technique,
        dict(config.params),
        list(config.channels),
        re_ce_channels=config.re_ce_channels or None,
    )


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
    step = _ca_step(0.373)
    widget = SequenceStepWidget(step)

    assert isinstance(_field(widget), OptionalNumberEdit)
    assert _field(widget).text() == "0.373"
    assert step.params[KEY] == 0.373  # showing it changed nothing


def test_a_ca_step_without_it_shows_an_empty_field(qapp) -> None:
    step = _ca_step()
    widget = SequenceStepWidget(step)

    assert _field(widget).text() == ""
    assert step.params == _CA_PARAMS


def test_an_edit_lands_on_the_step_and_emptying_removes_the_key(qapp) -> None:
    step = _ca_step()
    widget = SequenceStepWidget(step)

    _field(widget).setText("0.1866")
    assert step.params[KEY] == 0.1866
    assert {k: v for k, v in step.params.items() if k != KEY} == _CA_PARAMS

    _field(widget).clear()
    assert KEY not in step.params
    assert step.params == _CA_PARAMS


def test_an_edit_to_another_field_keeps_the_value(qapp) -> None:
    """The key is a field now, so editing the step no longer drops it."""
    step = _ca_step(0.373)
    widget = SequenceStepWidget(step)

    widget._params._widgets["e_dc"].setValue(0.3)  # noqa: SLF001

    assert step.params["e_dc"] == pytest.approx(0.3)
    assert step.params[KEY] == 0.373


def test_a_step_seeded_from_a_preset_takes_its_value(qapp) -> None:
    preset = Preset(
        name="read", technique="ca", params={**_CA_PARAMS, KEY: 0.373},
        channels=[3],
    )
    step = SequenceStep.from_preset("read", preset)
    widget = SequenceStepWidget(step)

    assert step.params[KEY] == 0.373
    assert _field(widget).text() == "0.373"


def test_a_step_of_another_technique_has_no_field(qapp) -> None:
    widget = SequenceStepWidget(_swv_step())

    assert KEY not in widget._params._widgets  # noqa: SLF001
    assert KEY not in widget._params.get_params()  # noqa: SLF001


# ---------------------------------------------------------------------------
# The file, and the run a step builds
# ---------------------------------------------------------------------------


def test_the_sequence_file_round_trips_the_value(qapp, tmp_path) -> None:
    panel, _ = _panel(tmp_path, _cv_step(), _ca_step(), _ca_step())
    _field(panel._step_widgets()[2]).setText("0.373")  # noqa: SLF001

    path = str(tmp_path / "seq.mux16seq")
    panel.build_sequence(name="read").save_to_path(path)

    with open(path, encoding="utf-8") as handle:
        saved = json.load(handle)["steps"]
    assert KEY not in saved[0]["params"]
    assert KEY not in saved[1]["params"]
    assert saved[2]["params"][KEY] == 0.373

    panel2, _ = _panel(tmp_path)
    panel2.load_sequence(Sequence.load_from_path(path))

    assert panel2.build_sequence(name="read") == panel.build_sequence(
        name="read"
    )
    _, plain, with_share = panel2._step_widgets()  # noqa: SLF001
    assert _field(plain).text() == ""
    assert _field(with_share).text() == "0.373"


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
    panel, _ = _panel(tmp_path, _ca_step(0.1866))

    panel._on_save_sequence()  # noqa: SLF001
    panel2, _ = _panel(tmp_path)
    panel2._on_load_sequence()  # noqa: SLF001

    assert boxes == []
    (widget,) = panel2._step_widgets()  # noqa: SLF001
    assert widget.step().params[KEY] == 0.1866
    assert _field(widget).text() == "0.1866"


def test_run_starts_the_step_with_the_value_and_one_line(
    qapp, tmp_path, boxes
) -> None:
    panel, engine = _panel(tmp_path, _ca_step(), _ca_step(0.373))

    panel._on_run()  # noqa: SLF001

    assert boxes == []
    (first,) = engine.started  # the stand-in never finishes a step
    queue = [entry.config for entry in panel._runner._queue]  # noqa: SLF001
    assert first is queue[0]
    plain, with_share = queue
    assert KEY not in plain.params
    assert with_share.params[KEY] == 0.373
    line = "set_acquisition_frac 373m"
    script = _script(with_share)
    assert [text for text in script if "acquisition" in text] == [line]
    assert script.index(line) == script.index("set_pgstat_mode 2") + 1
    assert [text for text in script if text != line] == _script(plain)
    assert not [text for text in _script(plain) if "acquisition" in text]
    panel._on_stop()  # noqa: SLF001


# ---------------------------------------------------------------------------
# A wrong value
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("text", ["1.5", "0", "abc", "25%"])
def test_run_is_refused_with_the_number_of_the_step(
    qapp, tmp_path, boxes, text: str
) -> None:
    panel, engine = _panel(tmp_path, _cv_step(), _ca_step())
    _field(panel._step_widgets()[1]).setText(text)  # noqa: SLF001
    started: list[bool] = []
    panel.sequence_started.connect(lambda: started.append(True))

    panel._on_run()  # noqa: SLF001

    assert engine.started == [] and started == []
    assert panel._runner is None  # noqa: SLF001
    (message,) = boxes
    assert "Invalid Sequence" in message
    assert "Step 2: Measuring share must be a number" in message
    assert "greater than 0 and less than 1" in message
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
    _field(panel._step_widgets()[0]).setText("1.5")  # noqa: SLF001

    panel._on_save_sequence()  # noqa: SLF001

    assert asked == [] and not path.exists()
    (message,) = boxes
    assert "Sequence Not Saved" in message
    assert "Step 1: Measuring share must be a number" in message


def test_a_wrong_value_from_a_file_is_shown_and_stops_the_run(
    qapp, tmp_path, boxes
) -> None:
    """A file edited by hand: the value is shown, never run as the default."""
    panel, engine = _panel(tmp_path, _ca_step(1.5))

    assert _field(panel._step_widgets()[0]).text() == "1.5"  # noqa: SLF001
    panel._on_run()  # noqa: SLF001

    assert engine.started == []
    assert "Step 1: Measuring share" in boxes[0]
    with pytest.raises(ValueError, match="acquisition_frac must be a number"):
        build_config(panel.build_sequence().steps[0])


def test_the_key_on_a_step_of_another_technique_is_still_refused(
    qapp, tmp_path, boxes
) -> None:
    step = _swv_step()
    step.params[KEY] = 0.373
    panel, engine = _panel(tmp_path, step)

    panel._on_run()  # noqa: SLF001

    assert engine.started == []
    (message,) = boxes
    assert "Invalid Sequence" in message
    assert "acquisition_frac is offered for ['ca', 'cv'] only" in message


def test_the_share_of_a_cv_step_reaches_the_run(qapp, tmp_path, boxes) -> None:
    panel, engine = _panel(tmp_path, _cv_step(), _cv_step())
    _field(panel._step_widgets()[1]).setText("0.386")  # noqa: SLF001

    panel._on_run()  # noqa: SLF001

    assert boxes == []
    (first,) = engine.started
    assert KEY not in first.params
    second = panel.build_sequence(name="scan").steps[1]
    assert second.params[KEY] == 0.386


# ---------------------------------------------------------------------------
# A sequence file of an earlier version
# ---------------------------------------------------------------------------


def test_an_old_sequence_file_loads_and_runs_as_before(
    qapp, tmp_path, boxes
) -> None:
    path = tmp_path / "old.mux16seq"
    path.write_text(_OLD_SEQUENCE_FILE, encoding="utf-8")
    raw_steps = json.loads(_OLD_SEQUENCE_FILE)["steps"]
    panel, engine = _panel(tmp_path)

    panel.load_sequence(Sequence.load_from_path(str(path)))

    cv, ca = panel.build_sequence().steps
    assert cv.params == raw_steps[0]["params"]
    assert ca.params == raw_steps[1]["params"]
    assert KEY not in ca.params
    assert _field(panel._step_widgets()[1]).text() == ""  # noqa: SLF001
    # Saved again, the steps are written exactly as they were.
    again = tmp_path / "again.mux16seq"
    panel.build_sequence(name="sequence").save_to_path(str(again))
    assert json.loads(again.read_text(encoding="utf-8")) == json.loads(
        _OLD_SEQUENCE_FILE
    )

    panel._on_run()  # noqa: SLF001

    assert boxes == []
    configs = [entry.config for entry in panel._runner._queue]  # noqa: SLF001
    assert [c.technique for c in configs] == ["cv", "ca", "ca"]  # repeat 2
    for config in configs:
        assert KEY not in config.params
        assert not [t for t in _script(config) if "acquisition" in t]
    assert _script(configs[1]) == generate(
        "ca", raw_steps[1]["params"], [3], re_ce_channels=[15]
    )
    panel._on_stop()  # noqa: SLF001
