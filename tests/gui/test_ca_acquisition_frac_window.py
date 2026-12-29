"""The measuring share in the main window: Start, presets, agent runs.

Start is pressed in a headless window. The first tests capture the run's
configuration, as the other Start tests do. The end-to-end tests go
further: the window's own engine runs the configuration against a scripted
instrument (the lines an EmStat Pico would send) on the calling thread, and
the window exports the result. So they read the script that was sent, the
``# Parameters:`` line of the CSV file and the method block of the
``.pssession`` file, the same places the agent's runs are checked in
``tests/engine/test_ca_acquisition_frac_run.py``.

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
from src.techniques.scripts import generate  # noqa: E402

KEY = "acquisition_frac"

# The CA script of the form's default values on channel 3 with RE/CE 15,
# as it was before the parameter existed (code of commit 79fa6c0).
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

# A preset file as an earlier version wrote it: the versioned wrapper, a
# CA preset with no acquisition_frac and no electrode_setup.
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

# The same preset in the oldest form: a bare map, no wrapper, no
# range_mode, no wiring fields.
_OLDEST_PRESET_FILE = """{
  "old_ca": {
    "name": "Old CA",
    "technique": "ca",
    "params": {"e_dc": 0.25, "t_run": 30.0, "t_interval": 0.1, "cr": "2u"},
    "channels": [3],
    "auto_save": false,
    "description": ""
  }
}"""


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
    """Three CA points at 0.2 V, as the instrument sends them."""
    potential = f"da{2**27 + 200000:07X}u"
    lines = ["e", "M0007"]
    lines += [
        f"P{potential};ba{2**27 + pa:07X}p,10,202"
        for pa in (150000, 149000, 148000)
    ]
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


def _field(win):
    return win._tech_panel._param_widgets[KEY]  # noqa: SLF001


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
    _field(window).setText("0.373")

    window._on_start_measurement()  # noqa: SLF001

    assert window._refused == []  # noqa: SLF001
    (config,) = window._started  # noqa: SLF001
    assert config.params[KEY] == 0.373
    script = _script(config)
    line = "set_acquisition_frac 373m"
    assert [text for text in script if "acquisition" in text] == [line]
    assert script.index(line) == script.index("set_pgstat_mode 2") + 1
    assert [text for text in script if text != line] == _CA_SCRIPT_BEFORE


def test_start_refuses_a_wrong_value_and_starts_nothing(window) -> None:
    for text in ["0", "1", "1.5", "-0.2", "abc", "nan", "25%", "0.0000001"]:
        window._refused.clear()  # noqa: SLF001
        window.statusBar().clearMessage()
        _field(window).setText(text)

        window._on_start_measurement()  # noqa: SLF001

        assert window._started == [], text  # noqa: SLF001 - nothing was sent
        (message,) = window._refused  # noqa: SLF001
        assert "Invalid Setting" in message
        assert "Measuring share must be a number" in message
        assert "greater than 0 and less than 1" in message
        assert "empty for the instrument's default, 0.25" in message
        assert window.statusBar().currentMessage().startswith(
            "Not started: Measuring share"
        )
        # The wrong value is still in the field: nothing took its place.
        assert _field(window).text() == text


def test_after_the_value_is_corrected_the_run_starts(window) -> None:
    _field(window).setText("37.3")
    window._on_start_measurement()  # noqa: SLF001
    assert window._started == []  # noqa: SLF001

    _field(window).setText("0.373")
    window._on_start_measurement()  # noqa: SLF001

    (config,) = window._started  # noqa: SLF001
    assert config.params[KEY] == 0.373


# ---------------------------------------------------------------------------
# Start, end to end: the script that is sent and the files that are saved
# ---------------------------------------------------------------------------


def _start_and_export(window, monkeypatch, out_dir):
    """Press Start, run on a scripted instrument, export through the window.

    The engine's thread is not started: its run method is called here, so
    the window's own handlers (measurement started, data points, finished,
    the export question) all run before this returns.

    Returns:
        ``(script sent, result, export folder)``.
    """
    connection = _ScriptedConnection(_stream())
    window._connection = connection  # noqa: SLF001
    engine = window._engine  # noqa: SLF001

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

    window._on_start_measurement()  # noqa: SLF001

    assert window._refused == []  # noqa: SLF001
    (script,) = connection.scripts
    result = window._last_result  # noqa: SLF001
    assert result is not None and result.num_points == 3
    (folder,) = glob.glob(os.path.join(str(out_dir), "*_ca"))
    return script, result, folder


def _parameters_line(path: str) -> str:
    with open(path, newline="", encoding="utf-8") as handle:
        rows = list(csv.reader(handle))
    comments = [",".join(r) for r in rows if r and r[0].startswith("#")]
    (line,) = [c for c in comments if c.startswith("# Parameters:")]
    return line


def _method_block(path: str) -> list[str]:
    with open(path, "rb") as handle:
        text = handle.read().decode("utf-16").replace("\ufeff", "")
    session = json.loads(text)
    return session["MethodForMeasurement"].split("\r\n")


def test_a_started_run_sends_and_saves_the_value(
    window, monkeypatch, tmp_path
) -> None:
    _field(window).setText("0.373")

    script, result, folder = _start_and_export(
        window, monkeypatch, tmp_path / "with"
    )

    # The script the instrument got: the old one plus one line.
    line = "set_acquisition_frac 373m"
    assert script.count(line) == 1
    assert script.index(line) == script.index("set_pgstat_mode 2") + 1
    assert [text for text in script if text != line] == _CA_SCRIPT_BEFORE
    # The result, the CSV file and the session file name the value.
    assert result.params[KEY] == 0.373
    parameters = _parameters_line(os.path.join(folder, "ch03.csv"))
    assert "acquisition_frac=0.373" in parameters.split(", ")
    block = _method_block(os.path.join(folder, "ca.pssession"))
    assert "ACQUISITION_FRAC=3.7300000E-01" in block


def test_a_started_run_without_it_leaves_no_trace(
    window, monkeypatch, tmp_path
) -> None:
    script, result, folder = _start_and_export(
        window, monkeypatch, tmp_path / "plain"
    )

    assert script == _CA_SCRIPT_BEFORE
    assert "\n".join(script).encode() == "\n".join(_CA_SCRIPT_BEFORE).encode()
    assert KEY not in result.params
    parameters = _parameters_line(os.path.join(folder, "ch03.csv"))
    assert "acquisition" not in parameters
    block = _method_block(os.path.join(folder, "ca.pssession"))
    assert not [line for line in block if "ACQUISITION" in line]


def test_the_two_runs_differ_in_that_one_setting_only(
    window, monkeypatch, tmp_path
) -> None:
    _, _, plain = _start_and_export(window, monkeypatch, tmp_path / "plain")
    _field(window).setText("0.1866")
    _, _, with_share = _start_and_export(
        window, monkeypatch, tmp_path / "with"
    )

    assert _parameters_line(os.path.join(with_share, "ch03.csv")) == (
        _parameters_line(os.path.join(plain, "ch03.csv"))
        + ", acquisition_frac=0.1866"
    )
    plain_block = _method_block(os.path.join(plain, "ca.pssession"))
    share_block = _method_block(os.path.join(with_share, "ca.pssession"))
    assert "ACQUISITION_FRAC=1.8660000E-01" in share_block
    # Apart from the header's time stamp, the block gained one line.
    assert [
        line for line in share_block[2:] if not line.startswith("ACQUISITION")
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
    _field(window).setText("0.373")

    window._on_save_preset()  # noqa: SLF001

    assert _saved(window)["hum_free"]["params"][KEY] == 0.373
    # A fresh manager reads the file back with the value.
    reloaded = PresetManager(path=window._preset_mgr.path)  # noqa: SLF001
    assert reloaded.get_preset("hum_free").params[KEY] == 0.373

    # Loading it fills the field, and Start runs with it.
    _field(window).clear()
    window._on_preset_selected("hum_free")  # noqa: SLF001
    assert _field(window).text() == "0.373"
    window._on_start_measurement()  # noqa: SLF001
    (config,) = window._started  # noqa: SLF001
    assert config.params[KEY] == 0.373


def test_a_preset_saved_with_the_field_empty_has_no_key(
    window, monkeypatch
) -> None:
    _name_prompt(monkeypatch, "Plain")

    window._on_save_preset()  # noqa: SLF001

    entry = _saved(window)["plain"]
    assert KEY not in entry["params"]
    assert "acquisition" not in json.dumps(entry)


def test_a_preset_without_the_key_empties_the_field(
    window, monkeypatch
) -> None:
    _name_prompt(monkeypatch, "Plain")
    window._on_save_preset()  # noqa: SLF001
    _field(window).setText("0.373")

    window._on_preset_selected("plain")  # noqa: SLF001

    assert _field(window).text() == ""
    window._on_start_measurement()  # noqa: SLF001
    (config,) = window._started  # noqa: SLF001
    assert KEY not in config.params
    assert _script(config) == _CA_SCRIPT_BEFORE


def test_the_built_in_ca_preset_empties_the_field(window) -> None:
    _field(window).setText("0.373")

    window._on_preset_selected("default_ca")  # noqa: SLF001

    assert window._tech_panel.selected_technique() == "ca"  # noqa: SLF001
    assert _field(window).text() == ""
    assert KEY not in window._tech_panel.get_params()  # noqa: SLF001


def test_a_preset_is_not_saved_with_a_wrong_value(
    window, monkeypatch
) -> None:
    asked = _name_prompt(monkeypatch, "Wrong")
    _field(window).setText("1.5")

    window._on_save_preset()  # noqa: SLF001

    assert asked == []  # refused before a name was asked
    assert "wrong" not in _saved(window)
    (message,) = window._refused  # noqa: SLF001
    assert "Preset Not Saved" in message
    assert "Measuring share must be a number" in message


def test_a_wrong_value_in_a_preset_file_is_shown_and_refused(window) -> None:
    """A file edited by hand: the value is shown, never run as the default."""
    preset = Preset(
        name="edited",
        technique="ca",
        params={"e_dc": 0.1, "cr": "100u", KEY: 1.5},
        channels=[3],
    )
    window._preset_mgr.get_preset = lambda key: preset  # noqa: SLF001

    window._on_preset_selected("edited")  # noqa: SLF001

    assert _field(window).text() == "1.5"
    window._on_start_measurement()  # noqa: SLF001
    assert window._started == []  # noqa: SLF001
    assert "Measuring share" in window._refused[0]  # noqa: SLF001


# ---------------------------------------------------------------------------
# Preset files of earlier versions
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "content", [_OLD_PRESET_FILE, _OLDEST_PRESET_FILE], ids=["wrapper", "bare"]
)
def test_an_old_preset_file_loads_and_runs_as_before(
    window, tmp_path, content: str
) -> None:
    path = tmp_path / "old.mux16"
    path.write_text(content, encoding="utf-8")
    raw = json.loads(content)
    raw_entry = raw.get("presets", raw)["old_ca"]

    window._preset_mgr.load_from_path(str(path))  # noqa: SLF001
    preset = window._preset_mgr.get_preset("old_ca")  # noqa: SLF001

    # The preset is what the file holds: nothing was added to it.
    assert preset.params == raw_entry["params"]
    assert KEY not in preset.params
    assert path.read_text(encoding="utf-8") == content  # loading writes nothing

    _field(window).setText("0.373")  # left over from an earlier run
    window._on_preset_selected("old_ca")  # noqa: SLF001

    assert _field(window).text() == ""
    window._on_start_measurement()  # noqa: SLF001
    (config,) = window._started  # noqa: SLF001
    assert KEY not in config.params
    assert config.channels == [3]
    assert config.params["cr"] == "2u"
    assert config.params["e_dc"] == pytest.approx(0.25)
    script = _script(config)
    assert not [line for line in script if "acquisition" in line]
    assert script == generate(
        "ca",
        {"e_dc": 0.25, "t_run": 30.0, "t_interval": 0.1, "cr": "2u"},
        [3],
        re_ce_channels=[15],
    )


def test_saving_next_to_an_old_preset_leaves_it_as_it_was(
    window, tmp_path, monkeypatch
) -> None:
    path = tmp_path / "old.mux16"
    path.write_text(_OLD_PRESET_FILE, encoding="utf-8")
    window._preset_mgr.load_from_path(str(path))  # noqa: SLF001
    window._load_presets_into_ui()  # noqa: SLF001
    _name_prompt(monkeypatch, "New one")
    _field(window).setText("0.373")

    window._on_save_preset()  # noqa: SLF001

    saved = json.loads(path.read_text(encoding="utf-8"))["presets"]
    assert saved["old_ca"] == json.loads(_OLD_PRESET_FILE)["presets"]["old_ca"]
    assert saved["new_one"]["params"][KEY] == 0.373


# ---------------------------------------------------------------------------
# A run the agent started shows its own value
# ---------------------------------------------------------------------------


def _agent_run_starts(window, config) -> None:
    window._show_agent_run_settings(config)  # noqa: SLF001
    window._agent_adapter._agent_run_active = True  # noqa: SLF001
    window._on_measurement_started("ca")  # noqa: SLF001


def test_an_agent_run_with_it_shows_it_in_the_field(window) -> None:
    _agent_run_starts(
        window, build_technique_config("ca", {KEY: 0.1866, "cr": "2u"})
    )

    assert _field(window).text() == "0.1866"
    assert window._tech_panel.get_params()[KEY] == 0.1866  # noqa: SLF001


def test_an_agent_run_without_it_empties_the_field(window) -> None:
    """The field must not show a share the run did not use."""
    _field(window).setText("0.373")

    _agent_run_starts(window, build_technique_config("ca", {"cr": "2u"}))

    assert _field(window).text() == ""
    assert KEY not in window._tech_panel.get_params()  # noqa: SLF001
