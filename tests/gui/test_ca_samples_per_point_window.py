"""The samples per point in the main window: Start, presets, agent runs.

Start is pressed in a headless window. The first tests capture the run's
configuration, as the other Start tests do. The end-to-end tests go
further: the window's own engine runs the configuration against a scripted
instrument (the lines an EmStat Pico would send, five samples for every
stored point) on the calling thread, and the window exports the result. So
they read the script that was sent, what the live plot was given, the rows
and the ``# Parameters:`` line of the CSV file and the method block of the
``.pssession`` file.

The instrument is simulated. Nothing here opens a serial port.
"""

from __future__ import annotations

import csv
import glob
import json
import os
import sys

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

PyQt6 = pytest.importorskip("PyQt6")

import PyQt6.QtWidgets as QtWidgets  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from src.agent.engine_adapter import build_technique_config  # noqa: E402
from src.data import app_settings  # noqa: E402
from src.data.electrode_presets import ElectrodePresetManager  # noqa: E402
from src.data.models import TechniqueConfig  # noqa: E402
from src.data.presets import Preset, PresetManager  # noqa: E402
from src.gui.main_window import MainWindow  # noqa: E402
from src.gui.parameter_form import left_over_notice  # noqa: E402
from src.techniques.scripts import generate  # noqa: E402

KEY = "samples_per_point"

# The CA script of the form's default values on channel 3 with RE/CE 15,
# as it was before the parameter existed (the same lines as in
# test_ca_acquisition_frac_window.py).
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
_LOOP_BEFORE = "meas_loop_ca p c 200m 100m 10"


def _script_with(interval: str) -> list[str]:
    """The old script with one value changed: the loop's interval."""
    script = list(_CA_SCRIPT_BEFORE)
    script[script.index(_LOOP_BEFORE)] = f"meas_loop_ca p c 200m {interval} 10"
    return script


# A preset file as an earlier version wrote it: a CA preset with no
# samples_per_point.
_OLD_PRESET_FILE = """{
  "format": "mux16-presets",
  "version": 1,
  "presets": {
    "old_ca": {
      "name": "Old CA",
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
      "auto_save": false,
      "description": "User preset: Old CA",
      "electrode_config_mode": "external",
      "re_ce_channels": []
    }
  }
}"""

# Fifteen samples for three points of five: currents in pA. The block
# means, worked out by hand, are 150, 140 and 130 nA.
_SAMPLES = [
    148000, 149000, 150000, 151000, 152000,
    140000, 140000, 140000, 139000, 141000,
    110000, 120000, 130000, 140000, 150000,
]
_MEANS_NA = [150.0, 140.0, 130.0]


class _ScriptedConnection:
    """Stands in for the serial connection: replays a list of lines."""

    is_connected = True
    firmware_version = "espico1601"
    serial_number = "TESTUNIT"

    def __init__(self, lines=()) -> None:
        self._lines = list(lines)
        self.scripts: list[list[str]] = []

    def send_script(self, lines, save_to=None) -> None:
        self.scripts.append(list(lines))

    def read_response(self, timeout=None) -> str:
        return self._lines.pop(0) if self._lines else ""

    def abort(self) -> None:  # pragma: no cover - not reached
        pass

    def disconnect(self) -> None:
        self.is_connected = False


def _stream() -> list[str]:
    """Fifteen CA samples at 0.2 V, as the instrument sends them."""
    potential = f"da{2**27 + 200000:07X}u"
    lines = ["e", "M0007"]
    lines += [f"P{potential};ba{2**27 + pa:07X}p,10,202" for pa in _SAMPLES]
    lines += ["*", "+"]
    return lines


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication(sys.argv)
    yield app


@pytest.fixture()
def window(qapp, tmp_path, monkeypatch):
    # These tests are about what the form holds: no hum cancelling on top.
    app_settings.set_mains_cancelling_hz(None)
    win = MainWindow()
    # Stores of its own: the person's files are never written.
    win._electrode_mgr = ElectrodePresetManager(  # noqa: SLF001
        str(tmp_path / "e.mux16el")
    )
    win._load_electrode_presets_into_ui()  # noqa: SLF001
    win._preset_mgr = PresetManager(path=str(tmp_path / "store.mux16"))  # noqa: SLF001
    win._load_presets_into_ui()  # noqa: SLF001
    win._connection = _ScriptedConnection()  # noqa: SLF001
    win._meas_panel.set_auto_save(False, str(tmp_path))  # noqa: SLF001
    started: list[TechniqueConfig] = []
    win._engine.start_measurement = (  # noqa: SLF001
        lambda conn, cfg: started.append(cfg)
    )
    win._started = started  # noqa: SLF001
    refused: list[str] = []
    for name in ("warning", "critical"):
        monkeypatch.setattr(
            QtWidgets.QMessageBox,
            name,
            lambda *args, **kwargs: refused.append(" | ".join(args[1:3])),
        )
    win._refused = refused  # noqa: SLF001
    win._tech_panel.set_technique("ca")  # noqa: SLF001
    win._wiring_panel.set_pairs([3], [15])  # noqa: SLF001
    yield win
    win.close()


def _widget(win, name: str):
    return win._tech_panel._param_widgets[name]  # noqa: SLF001


def _field(win):
    return _widget(win, KEY)


def _script(config: TechniqueConfig) -> list[str]:
    return generate(
        config.technique,
        dict(config.params),
        list(config.channels),
        re_ce_channels=config.re_ce_channels or None,
    )


def _name_prompt(monkeypatch, name: str) -> list[int]:
    """Answer the preset name prompt; the list counts how often it opened."""
    asked: list[int] = []

    def get_text(*args, **kwargs):
        asked.append(1)
        return name, True

    monkeypatch.setattr(QtWidgets.QInputDialog, "getText", get_text)
    return asked


# ---------------------------------------------------------------------------
# Start: what the run is built with
# ---------------------------------------------------------------------------


def test_start_with_the_field_empty_builds_the_old_run(window) -> None:
    assert _field(window).text() == ""

    window._on_start_measurement()  # noqa: SLF001

    assert window._refused == []  # noqa: SLF001
    (config,) = window._started  # noqa: SLF001
    assert KEY not in config.params
    assert _script(config) == _CA_SCRIPT_BEFORE


def test_start_with_a_value_carries_it_into_the_run(window) -> None:
    _field(window).setText("50")

    window._on_start_measurement()  # noqa: SLF001

    assert window._refused == []  # noqa: SLF001
    (config,) = window._started  # noqa: SLF001
    assert config.params[KEY] == 50
    assert type(config.params[KEY]) is int
    assert config.params["t_interval"] == pytest.approx(0.1)
    # 0.1 s points, 50 samples each: the instrument samples every 2 ms.
    assert _script(config) == _script_with("2m")


def test_start_refuses_a_wrong_value_and_starts_nothing(window) -> None:
    cases = {
        "0": "must be a whole number of 2 or more",
        "1": "must be a whole number of 2 or more",
        "2.5": "must be a whole number of 2 or more",
        "-5": "must be a whole number of 2 or more",
        "abc": "must be a whole number of 2 or more",
        "100": "the largest Samples per point for this t interval is 50",
        "51": "the largest Samples per point for this t interval is 50",
        "3": "does not divide t interval 0.1 s",
    }
    for text, words in cases.items():
        window._refused.clear()  # noqa: SLF001
        window.statusBar().clearMessage()
        _field(window).setText(text)

        window._on_start_measurement()  # noqa: SLF001

        assert window._started == [], text  # noqa: SLF001 - nothing was sent
        (message,) = window._refused  # noqa: SLF001
        assert "Invalid Setting" in message
        assert "Samples per point" in message
        assert words in message
        assert "Leave the field empty to store every sample." in message
        assert window.statusBar().currentMessage().startswith(
            "Not started: Samples per point"
        )
        # The wrong value is still in the field: nothing took its place.
        assert _field(window).text() == text


def test_start_refuses_a_value_the_t_interval_no_longer_takes(window) -> None:
    _field(window).setText("50")
    _widget(window, "t_interval").setValue(0.05)

    window._on_start_measurement()  # noqa: SLF001

    assert window._started == []  # noqa: SLF001
    (message,) = window._refused  # noqa: SLF001
    assert "Samples per point 50 with t interval 0.05 s" in message
    assert "is 25." in message
    assert "border" in _field(window).styleSheet()


def test_after_the_value_is_corrected_the_run_starts(window) -> None:
    _field(window).setText("500")
    window._on_start_measurement()  # noqa: SLF001
    assert window._started == []  # noqa: SLF001

    _field(window).setText("50")
    window._on_start_measurement()  # noqa: SLF001

    (config,) = window._started  # noqa: SLF001
    assert config.params[KEY] == 50


# ---------------------------------------------------------------------------
# A run whose last samples will not fill a point
# ---------------------------------------------------------------------------


def _answer(monkeypatch, button: str) -> list[str]:
    """Answer every question box with *button*; return what was asked."""
    asked: list[str] = []

    def question(*args, **kwargs):
        asked.append(" | ".join(args[1:3]))
        return getattr(QtWidgets.QMessageBox.StandardButton, button)

    monkeypatch.setattr(QtWidgets.QMessageBox, "question", question)
    return asked


def test_start_says_when_the_run_will_leave_samples_out(
    window, monkeypatch
) -> None:
    _field(window).setText("50")
    _widget(window, "t_run").setValue(2.05)
    asked = _answer(monkeypatch, "No")

    window._on_start_measurement()  # noqa: SLF001

    assert asked == [
        "Samples Will Be Left Out | t run 2.05 s does not divide into "
        "t intervals of 0.1 s: about 25 sample(s) at the end will not fill a "
        "point of 50 samples and will be left out. Each channel will store "
        "20 point(s).\n\nStart anyway?"
    ]
    assert window._started == []  # noqa: SLF001
    assert window.statusBar().currentMessage().startswith("Not started: t run")

    asked = _answer(monkeypatch, "Yes")
    window._on_start_measurement()  # noqa: SLF001

    assert len(asked) == 1
    (config,) = window._started  # noqa: SLF001
    assert config.params["t_run"] == pytest.approx(2.05)


@pytest.mark.parametrize(
    ("t_run", "t_interval", "count", "words"),
    [
        (86400.05, 0.1, 50, "86400.05 s does not divide into t intervals of 0.1 s"),
        (1000000.05, 0.1, 50, "1000000.05 s does not divide into"),
        (3000.5, 1234.5675, 5, "does not divide into t intervals of 1234.5675 s"),
    ],
)
def test_the_question_gives_the_times_as_entered(
    t_run, t_interval, count, words
) -> None:
    """86400.05 s rounded to 86400.1 s would divide evenly."""
    notice = left_over_notice(
        "ca", {"t_run": t_run, "t_interval": t_interval, KEY: count}
    )

    assert words in notice


def test_start_asks_nothing_when_every_sample_is_stored(
    window, monkeypatch
) -> None:
    asked = _answer(monkeypatch, "No")
    _field(window).setText("50")
    window._on_start_measurement()  # noqa: SLF001 - 10 s at 0.1 s
    _field(window).setText("")
    _widget(window, "t_run").setValue(2.05)
    window._on_start_measurement()  # noqa: SLF001 - nothing is averaged

    assert asked == []
    assert len(window._started) == 2  # noqa: SLF001


def _run_through_the_window(window, monkeypatch, tmp_path, lines) -> list[str]:
    """Run the form's setting over *lines*; return the questions asked."""
    connection = _ScriptedConnection(lines)
    window._connection = connection  # noqa: SLF001
    engine = window._engine  # noqa: SLF001

    def run_now(conn, config) -> None:
        engine._connection = conn  # noqa: SLF001
        engine._config = config  # noqa: SLF001
        engine._run_measurement()  # noqa: SLF001

    engine.start_measurement = run_now
    asked = _answer(monkeypatch, "No")
    window._on_start_measurement()  # noqa: SLF001
    return asked


def test_the_window_says_how_many_samples_were_left_out(
    window, monkeypatch, tmp_path
) -> None:
    _field(window).setText("5")
    lines = _stream()
    del lines[-4:-2]  # thirteen samples: two points, three left over
    note = "(3 sample(s) left out: they did not fill a point of 5 samples)"

    asked = _run_through_the_window(window, monkeypatch, tmp_path, lines)

    assert window.statusBar().currentMessage() == (
        f"Measurement complete: 2 points across 1 channel(s) {note}"
    )
    # So does the question whether to export, and the plot tab's hover text.
    (question,) = asked
    assert f"Measurement complete (2 points) {note}." in question
    tabs = window._plot_tabs  # noqa: SLF001
    assert note in tabs.tabToolTip(tabs.count() - 1)


def test_a_run_that_ends_in_an_error_says_it_too(
    window, monkeypatch, tmp_path
) -> None:
    _field(window).setText("5")
    lines = [*_stream()[:9], "!0004"]  # seven samples, then a device error

    _run_through_the_window(window, monkeypatch, tmp_path, lines)

    message = window.statusBar().currentMessage()
    assert message.startswith("Error: Device error")
    assert message.endswith(
        "(2 sample(s) left out: they did not fill a point of 5 samples)"
    )


def test_the_window_says_how_many_samples_were_late(
    window, monkeypatch, tmp_path
) -> None:
    lines = _stream()
    for index in (5, 6):  # status 1: timing not met
        lines[index] = lines[index].replace("p,10,", "p,11,")
    note = (
        "(2 sample(s) late: the instrument did not keep the interval, and "
        "the times from the first one on are estimates)"
    )

    asked = _run_through_the_window(window, monkeypatch, tmp_path, lines)

    assert window.statusBar().currentMessage() == (
        f"Measurement complete: 15 points across 1 channel(s) {note}"
    )
    (question,) = asked
    assert f"Measurement complete (15 points) {note}." in question
    tabs = window._plot_tabs  # noqa: SLF001
    assert note in tabs.tabToolTip(tabs.count() - 1)


def test_a_full_run_reads_as_before(window, monkeypatch, tmp_path) -> None:
    _field(window).setText("5")

    (question,) = _run_through_the_window(
        window, monkeypatch, tmp_path, _stream()
    )

    assert window.statusBar().currentMessage() == (
        "Measurement complete: 3 points across 1 channel(s)"
    )
    assert "Measurement complete (3 points).\n" in question


# ---------------------------------------------------------------------------
# Start, end to end: the script, the plot and the files
# ---------------------------------------------------------------------------


def _start_and_export(window, monkeypatch, out_dir):
    """Press Start, run on a scripted instrument, export through the window.

    The engine's thread is not started: its run method is called here, so
    the window's own handlers (measurement started, data points, finished,
    the export question) all run before this returns.

    Returns:
        ``(script sent, result, points the window was sent, export folder)``.
    """
    connection = _ScriptedConnection(_stream())
    window._connection = connection  # noqa: SLF001
    engine = window._engine  # noqa: SLF001
    sent: list = []
    engine.data_point_ready.connect(sent.append)

    def run_now(conn, config) -> None:
        engine._connection = conn  # noqa: SLF001
        engine._config = config  # noqa: SLF001
        engine._run_measurement()  # noqa: SLF001

    engine.start_measurement = run_now
    monkeypatch.setattr(
        QtWidgets.QMessageBox,
        "question",
        lambda *args, **kwargs: QtWidgets.QMessageBox.StandardButton.Yes,
    )
    monkeypatch.setattr(
        QtWidgets.QFileDialog,
        "getExistingDirectory",
        lambda *args, **kwargs: str(out_dir),
    )

    try:
        window._on_start_measurement()  # noqa: SLF001
    finally:
        engine.data_point_ready.disconnect(sent.append)

    assert window._refused == []  # noqa: SLF001
    (script,) = connection.scripts
    result = window._last_result  # noqa: SLF001
    assert result is not None
    (folder,) = glob.glob(os.path.join(str(out_dir), "*_ca"))
    return script, result, sent, folder


def _csv(path: str) -> tuple[list[str], list[str], list[list[str]]]:
    """Return (comment lines, header row, data rows)."""
    with open(path, newline="", encoding="utf-8") as handle:
        rows = list(csv.reader(handle))
    comments = [",".join(r) for r in rows if r and r[0].startswith("#")]
    data = [r for r in rows if not (r and r[0].startswith("#"))]
    return comments, data[0], data[1:]


def _parameters_line(path: str) -> str:
    comments, _, _ = _csv(path)
    (line,) = [c for c in comments if c.startswith("# Parameters:")]
    return line


def _session(path: str) -> dict:
    with open(path, "rb") as handle:
        text = handle.read().decode("utf-16").replace("\ufeff", "")
    return json.loads(text)


def test_a_started_run_stores_and_saves_the_block_means(
    window, monkeypatch, tmp_path
) -> None:
    _field(window).setText("5")

    script, result, sent, folder = _start_and_export(
        window, monkeypatch, tmp_path / "with"
    )

    # The script the instrument got: the old one with the interval 20 ms.
    assert script == _script_with("20m")
    # Three stored points, each the mean of five samples: in the result,
    # and nothing else was sent on to the plot.
    assert [
        p.variables["current"] * 1e9 for p in result.data_points
    ] == pytest.approx(_MEANS_NA, rel=1e-12)
    assert sent == result.data_points
    plot = window._plot_container.nyquist  # noqa: SLF001 - the live plot
    assert plot.point_counts() == {3: 3}
    # The CSV file has the three points and names the setting.
    _, header, rows = _csv(os.path.join(folder, "ch03.csv"))
    current = header.index("current")
    assert [float(row[current]) * 1e9 for row in rows] == pytest.approx(
        _MEANS_NA, rel=1e-9
    )
    assert result.params[KEY] == 5
    parameters = _parameters_line(os.path.join(folder, "ch03.csv"))
    assert "samples_per_point=5" in parameters.split(", ")
    assert "t_interval=0.1" in parameters.split(", ")
    # So does the session file; its interval is the stored spacing.
    session = _session(os.path.join(folder, "ca.pssession"))
    block = session["MethodForMeasurement"].split("\r\n")
    assert "SAMPLES_PER_POINT=5" in block
    assert "T_INTERVAL=1.0000000E-01" in block
    (curve,) = session["Measurements"][0]["Curves"]
    assert len(curve["YAxisDataArray"]["DataValues"]) == 3


def test_a_started_run_without_it_stores_every_sample(
    window, monkeypatch, tmp_path
) -> None:
    script, result, sent, folder = _start_and_export(
        window, monkeypatch, tmp_path / "plain"
    )

    assert script == _CA_SCRIPT_BEFORE
    assert "\n".join(script).encode() == "\n".join(_CA_SCRIPT_BEFORE).encode()
    assert KEY not in result.params
    assert result.num_points == 15 and len(sent) == 15
    _, _, rows = _csv(os.path.join(folder, "ch03.csv"))
    assert len(rows) == 15
    assert "samples_per_point" not in _parameters_line(
        os.path.join(folder, "ch03.csv")
    )
    block = _session(os.path.join(folder, "ca.pssession"))[
        "MethodForMeasurement"
    ].split("\r\n")
    assert not [line for line in block if "SAMPLES" in line]


def test_the_two_runs_differ_in_that_one_setting_only(
    window, monkeypatch, tmp_path
) -> None:
    _, _, _, plain = _start_and_export(window, monkeypatch, tmp_path / "plain")
    _field(window).setText("5")
    _, _, _, averaged = _start_and_export(
        window, monkeypatch, tmp_path / "with"
    )

    assert _parameters_line(os.path.join(averaged, "ch03.csv")) == (
        _parameters_line(os.path.join(plain, "ch03.csv"))
        + ", samples_per_point=5"
    )
    plain_block = _session(os.path.join(plain, "ca.pssession"))[
        "MethodForMeasurement"
    ].split("\r\n")
    block = _session(os.path.join(averaged, "ca.pssession"))[
        "MethodForMeasurement"
    ].split("\r\n")
    # Apart from the header's time stamp, the block gained one line.
    assert [
        line for line in block[2:] if not line.startswith("SAMPLES")
    ] == plain_block[2:]


# ---------------------------------------------------------------------------
# Presets saved from the window
# ---------------------------------------------------------------------------


def _saved(window) -> dict:
    with open(window._preset_mgr.path, encoding="utf-8") as handle:  # noqa: SLF001
        return json.load(handle)["presets"]


def test_a_preset_saved_with_a_value_keeps_it_and_loads_it(
    window, monkeypatch
) -> None:
    _name_prompt(monkeypatch, "Hum free")
    _field(window).setText("50")

    window._on_save_preset()  # noqa: SLF001

    assert _saved(window)["hum_free"]["params"][KEY] == 50
    assert _saved(window)["hum_free"]["params"]["t_interval"] == 0.1
    # A fresh manager reads the file back with the value.
    reloaded = PresetManager(path=window._preset_mgr.path)  # noqa: SLF001
    assert reloaded.get_preset("hum_free").params[KEY] == 50

    # Loading it fills the field, and Start runs with it.
    _field(window).clear()
    window._on_preset_selected("hum_free")  # noqa: SLF001
    assert _field(window).text() == "50"
    window._on_start_measurement()  # noqa: SLF001
    (config,) = window._started  # noqa: SLF001
    assert config.params[KEY] == 50
    assert _script(config) == _script_with("2m")


def test_a_preset_with_a_longer_interval_loads_without_a_red_border(
    window, monkeypatch
) -> None:
    """100 samples fit 0.2 s but not the form's 0.1 s default."""
    _name_prompt(monkeypatch, "Slow")
    _widget(window, "t_interval").setValue(0.2)
    _field(window).setText("100")
    window._on_save_preset()  # noqa: SLF001
    _widget(window, "t_interval").setValue(0.1)
    _field(window).clear()

    window._on_preset_selected("slow")  # noqa: SLF001

    assert _field(window).text() == "100"
    assert _widget(window, "t_interval").value() == pytest.approx(0.2)
    assert _field(window).styleSheet() == ""
    window._on_start_measurement()  # noqa: SLF001
    assert window._refused == []  # noqa: SLF001
    (config,) = window._started  # noqa: SLF001
    assert config.params[KEY] == 100


def test_a_preset_saved_with_the_field_empty_has_no_key(
    window, monkeypatch
) -> None:
    _name_prompt(monkeypatch, "Plain")

    window._on_save_preset()  # noqa: SLF001

    entry = _saved(window)["plain"]
    assert KEY not in entry["params"]
    assert "samples_per_point" not in json.dumps(entry)


def test_a_preset_without_the_key_empties_the_field(
    window, monkeypatch
) -> None:
    _name_prompt(monkeypatch, "Plain")
    window._on_save_preset()  # noqa: SLF001
    _field(window).setText("50")

    window._on_preset_selected("plain")  # noqa: SLF001

    assert _field(window).text() == ""
    window._on_start_measurement()  # noqa: SLF001
    (config,) = window._started  # noqa: SLF001
    assert KEY not in config.params
    assert _script(config) == _CA_SCRIPT_BEFORE


def test_the_built_in_ca_preset_empties_the_field(window) -> None:
    _field(window).setText("50")

    window._on_preset_selected("default_ca")  # noqa: SLF001

    assert window._tech_panel.selected_technique() == "ca"  # noqa: SLF001
    assert _field(window).text() == ""
    assert KEY not in window._tech_panel.get_params()  # noqa: SLF001


def test_a_preset_is_not_saved_with_a_wrong_value(
    window, monkeypatch
) -> None:
    asked = _name_prompt(monkeypatch, "Wrong")
    _field(window).setText("51")

    window._on_save_preset()  # noqa: SLF001

    assert asked == []  # refused before a name was asked
    assert "wrong" not in _saved(window)
    (message,) = window._refused  # noqa: SLF001
    assert "Preset Not Saved" in message
    assert "Samples per point 51 with t interval 0.1 s" in message


def test_a_wrong_value_in_a_preset_file_is_shown_and_refused(window) -> None:
    """A file edited by hand: the value is shown, never run without it."""
    preset = Preset(
        name="edited",
        technique="ca",
        params={"e_dc": 0.1, "cr": "100u", "t_interval": 0.1, KEY: 2.5},
        channels=[3],
    )
    window._preset_mgr.get_preset = lambda key: preset  # noqa: SLF001

    window._on_preset_selected("edited")  # noqa: SLF001

    assert _field(window).text() == "2.5"
    window._on_start_measurement()  # noqa: SLF001
    assert window._started == []  # noqa: SLF001
    assert "Samples per point" in window._refused[0]  # noqa: SLF001


def test_an_old_preset_file_loads_and_runs_as_before(window, tmp_path) -> None:
    path = tmp_path / "old.mux16"
    path.write_text(_OLD_PRESET_FILE, encoding="utf-8")
    raw_entry = json.loads(_OLD_PRESET_FILE)["presets"]["old_ca"]

    window._preset_mgr.load_from_path(str(path))  # noqa: SLF001
    preset = window._preset_mgr.get_preset("old_ca")  # noqa: SLF001

    # The preset is what the file holds: nothing was added to it.
    assert preset.params == raw_entry["params"]
    assert KEY not in preset.params
    assert path.read_text(encoding="utf-8") == _OLD_PRESET_FILE

    _field(window).setText("50")  # left over from an earlier run
    window._on_preset_selected("old_ca")  # noqa: SLF001

    assert _field(window).text() == ""
    window._on_start_measurement()  # noqa: SLF001
    (config,) = window._started  # noqa: SLF001
    assert KEY not in config.params
    assert _script(config) == generate(
        "ca",
        {"e_dc": 0.25, "t_run": 30.0, "t_interval": 0.1, "cr": "2u"},
        [3],
        re_ce_channels=[15],
    )


# ---------------------------------------------------------------------------
# A run the agent started shows its own value
# ---------------------------------------------------------------------------


def _agent_run_starts(window, config) -> None:
    window._show_agent_run_settings(config)  # noqa: SLF001
    window._agent_adapter._agent_run_active = True  # noqa: SLF001
    window._on_measurement_started("ca")  # noqa: SLF001


def test_an_agent_run_with_it_shows_it_in_the_field(window) -> None:
    _agent_run_starts(
        window, build_technique_config("ca", {KEY: 25, "cr": "2u"})
    )

    assert _field(window).text() == "25"
    assert window._tech_panel.get_params()[KEY] == 25  # noqa: SLF001


def test_an_agent_run_without_it_empties_the_field(window) -> None:
    """The field must not show a setting the run did not use."""
    _field(window).setText("50")

    _agent_run_starts(window, build_technique_config("ca", {"cr": "2u"}))

    assert _field(window).text() == ""
    assert KEY not in window._tech_panel.get_params()  # noqa: SLF001
