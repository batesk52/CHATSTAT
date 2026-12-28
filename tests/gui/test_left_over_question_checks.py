"""What happens while the question about left-over samples is open.

Start and the Sequence dock's Run ask before a run whose last samples will
not fill a point. The window goes on working behind the question: an agent
can start a run, an MCP call can take the instrument, and the instrument can
be disconnected. The person's Yes must then be refused in the same words as
if it had been pressed a moment later, and a run that is going on must keep
its Stop and Halt buttons.

The window, its engine and the engine's thread are the real ones; the
instrument is simulated.
"""

from __future__ import annotations

import os
import sys
import threading
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

PyQt6 = pytest.importorskip("PyQt6")

from PyQt6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from src.data.models import TechniqueConfig  # noqa: E402
from src.data.sequence import SequenceStep  # noqa: E402
from src.gui.main_window import MCP_DRIVING_MESSAGE, MainWindow  # noqa: E402

# 20 points of 50 samples and 25 samples left over.
_CA = {"e_dc": 0.25, "t_run": 2.05, "t_interval": 0.1, "samples_per_point": 50}


class _Instrument:
    """Runs a CA script until ``release`` is set or the run is stopped."""

    firmware_version = "espico1601"
    serial_number = "TESTUNIT"

    def __init__(self) -> None:
        self.is_connected = True
        self.scripts: list[list[str]] = []
        self.release = threading.Event()

    def send_script(self, lines, save_to=None) -> None:
        self.scripts.append(list(lines))

    def read_response(self, timeout=None) -> str:
        if self.release.wait(0.01):
            return "+"
        return f"Pda{2**27 + 200000:07X}u;ba{2**27 + 1000:07X}p,10,202"

    def abort(self) -> None:
        self.release.set()

    def disconnect(self) -> None:
        self.is_connected = False


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication(sys.argv)
    yield app


@pytest.fixture()
def window(qapp, tmp_path, monkeypatch):
    win = MainWindow()
    win._connection = _Instrument()  # noqa: SLF001
    win._update_ui_connected()  # noqa: SLF001
    win._meas_panel.set_auto_save(False, str(tmp_path))  # noqa: SLF001
    shown: list[str] = []
    for name in ("warning", "critical", "information"):
        monkeypatch.setattr(
            QMessageBox,
            name,
            lambda *args, **kwargs: shown.append(" | ".join(args[1:3])),
        )
    win.shown = shown
    yield win
    win._connection.release.set()  # noqa: SLF001
    win._engine.wait(5000)  # noqa: SLF001
    qapp.processEvents()
    win.close()


def _press(window, who: str) -> None:
    """Press Start, or Run in the Sequence dock, with a CA run as above."""
    if who == "start":
        window._tech_panel.set_technique("ca")  # noqa: SLF001
        window._tech_panel.set_params(_CA)  # noqa: SLF001
        window._wiring_panel.set_pairs([3], [15])  # noqa: SLF001
        window._meas_panel._start_btn.click()  # noqa: SLF001
    else:
        window._sequence_panel.add_step(  # noqa: SLF001
            SequenceStep(
                preset_name="read", technique="ca", params=dict(_CA), channels=[3]
            )
        )
        window._sequence_panel._run_btn.click()  # noqa: SLF001


def _while_the_question_is_open(monkeypatch, happens) -> list[str]:
    """Answer Yes after ``happens()``; return the titles of the questions.

    A later question (the export of a run that has ended) gets a No.
    """
    asked: list[str] = []

    def question(*args, **kwargs):
        asked.append(args[1])
        if len(asked) > 1:
            return QMessageBox.StandardButton.No
        happens()
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, "question", question)
    return asked


def _wait_until(condition) -> None:
    end = time.monotonic() + 5.0
    while not condition():
        assert time.monotonic() < end, "timed out"
        QApplication.processEvents()
        time.sleep(0.005)


def _settle() -> None:
    """Let a thread that should not have been started show itself."""
    end = time.monotonic() + 0.1
    while time.monotonic() < end:
        QApplication.processEvents()
        time.sleep(0.005)


@pytest.mark.parametrize("who", ["start", "sequence"])
def test_a_run_that_started_meanwhile_keeps_its_buttons(
    window, monkeypatch, who
) -> None:
    engine, panel = window._engine, window._meas_panel  # noqa: SLF001

    def agent_starts_a_run() -> None:
        engine.start_measurement(
            window._connection,  # noqa: SLF001
            TechniqueConfig("ca", {"t_run": 60.0}, [1]),
        )
        _wait_until(panel._stop_btn.isEnabled)  # noqa: SLF001

    asked = _while_the_question_is_open(monkeypatch, agent_starts_a_run)
    _press(window, who)
    _settle()

    assert asked == ["Samples Will Be Left Out"]
    assert engine.isRunning()
    assert len(window._connection.scripts) == 1  # noqa: SLF001
    (box,) = window.shown
    assert box.startswith("Engine Busy | ") and "already running" in box
    assert panel._stop_btn.isEnabled()  # noqa: SLF001
    assert panel._halt_btn.isEnabled()  # noqa: SLF001
    assert not panel._start_btn.isEnabled()  # noqa: SLF001
    # And Stop stops it.
    panel._stop_btn.click()  # noqa: SLF001
    _wait_until(lambda: not engine.isRunning())


@pytest.mark.parametrize("who", ["start", "sequence"])
def test_an_mcp_call_that_took_the_instrument_meanwhile(
    window, monkeypatch, who
) -> None:
    refusals: list = []
    asked = _while_the_question_is_open(
        monkeypatch,
        lambda: refusals.append(
            window._mcp_take_driver(  # noqa: SLF001
                "request_cell_switch", "call-1", "client"
            )
        ),
    )
    _press(window, who)
    _settle()

    assert asked == ["Samples Will Be Left Out"] and refusals == [None]
    assert window.shown == [f"Instrument In Use | {MCP_DRIVING_MESSAGE}"]
    assert window._connection.scripts == []  # noqa: SLF001
    assert not window._engine.isRunning()  # noqa: SLF001
    window._mcp_give_back_driver("call-1")  # noqa: SLF001


@pytest.mark.parametrize("who", ["start", "sequence"])
def test_an_instrument_that_was_disconnected_meanwhile(
    window, monkeypatch, who
) -> None:
    def disconnected() -> None:
        window._connection.disconnect()  # noqa: SLF001
        window._update_ui_disconnected()  # noqa: SLF001

    asked = _while_the_question_is_open(monkeypatch, disconnected)
    _press(window, who)
    _settle()

    assert asked == ["Samples Will Be Left Out"]
    assert window._connection.scripts == []  # noqa: SLF001
    assert not window._meas_panel._start_btn.isEnabled()  # noqa: SLF001
    if who == "start":
        assert window.shown == []
        message = window.statusBar().currentMessage()
        assert message == "Not connected to device."
    else:
        assert window.shown == [
            "Not Connected | No active connection. Connect to the device first."
        ]
