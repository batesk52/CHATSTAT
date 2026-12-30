"""The Mains noise cancelling switch of the Technique panel.

One choice (Off, 60 Hz or 50 Hz) for every technique; the window sets it to
the saved one, 60 Hz until the person picks another. Below it a line says
what the switch does to the run set up in the form, or why it can do nothing
for it, and follows every change of the form. The form keeps the values the
person typed; the settings the switch adds are applied when a run starts
(``src/techniques/mains_cancel.py``), so a preset saved with the switch on is
the same as one saved with it off. When an agent's run says itself which hum
to cancel, the switch shows that from the start of the run, like the form.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from src.gui.parameter_form import with_form_names
from src.techniques.mains import MAINS_FREQUENCIES
from src.techniques.mains_cancel import (
    NOT_POSSIBLE,
    MainsSettings,
    cancel_mains,
)

_TOOLTIP = (
    "<qt><p>Keeps the hum of the power lines out of the measurement, while "
    "it runs. Pick your mains frequency: 60 Hz in North America (the "
    "default), 50 Hz in Europe and most other places. Your choice is "
    "kept.</p>"
    "<p>CA and the alternating CA store the mean of many fast samples over "
    "whole mains cycles. A CV measures over whole mains cycles in every "
    "potential step. SWV cancels the hum between the two halves of "
    "each pulse, at frequencies such as 30, 15 or 10 Hz for 60 Hz mains; "
    "DPV with a pulse of whole mains cycles, such as 0.05 s. "
    "EIS runs as set.</p>"
    "<p>It works for runs from this window, sequences and the agent. The "
    "line below says which settings a run will use.</p></qt>"
)
_NOTE_STYLE = "color: #888; font-size: 11px;"
_WARNING_STYLE = "color: #b26a00; font-size: 11px;"


class MainsSwitch(QWidget):
    """A drop-down for the mains frequency and a line on what it does.

    Signals:
        changed(int): The mains frequency in Hz, 0 for Off.
    """

    changed = pyqtSignal(int)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        label = QLabel("Mains noise cancelling:")
        label.setToolTip(_TOOLTIP)
        row.addWidget(label)
        self._combo = QComboBox()
        self._combo.setToolTip(_TOOLTIP)
        self._combo.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        self._combo.addItem("Off", 0)
        for hz in MAINS_FREQUENCIES:
            self._combo.addItem(f"{hz} Hz", hz)
        row.addWidget(self._combo, 1)
        layout.addLayout(row)
        self._note = QLabel()
        self._note.setWordWrap(True)
        layout.addWidget(self._note)
        self._technique = ""
        self._params: dict[str, Any] = {}
        self._n_channels: Optional[int] = None
        self._combo.currentIndexChanged.connect(self._on_changed)
        self._update_note()

    def mains_hz(self) -> Optional[int]:
        """Return the frequency to cancel, or ``None`` when it is off."""
        return self._combo.currentData() or None

    def set_mains_hz(self, mains_hz: Optional[int]) -> None:
        """Set the switch; a frequency it does not offer turns it off."""
        self._combo.setCurrentIndex(max(0, self._combo.findData(mains_hz or 0)))

    def show_run(self, mains_hz: Optional[int]) -> None:
        """Show what an agent's run cancels, without sending ``changed``."""
        self.blockSignals(True)
        try:
            self.set_mains_hz(mains_hz)
        finally:
            self.blockSignals(False)

    def note(self) -> str:
        """Return the line shown below the switch (empty when off)."""
        return self._note.text()

    def show_for(self, technique: str, params: Mapping[str, Any]) -> None:
        """Say what the switch does to a run with these settings."""
        self._technique, self._params = technique, dict(params)
        self._update_note()

    def set_channel_count(self, n_channels: int) -> None:
        """Say how many channels the run measures (0: not known yet).

        The alternating CA visits all of them within one t interval.
        """
        self._n_channels = n_channels or None
        self._update_note()

    def settings(self) -> Optional[MainsSettings]:
        """Return the settings to run for the last :meth:`show_for`."""
        mains_hz = self.mains_hz()
        if mains_hz is None or not self._technique:
            return None
        return cancel_mains(
            self._technique,
            self._params,
            mains_hz,
            n_channels=self._n_channels,
        )

    def _on_changed(self, _index: int) -> None:
        self._update_note()
        self.changed.emit(self.mains_hz() or 0)

    def _update_note(self) -> None:
        settings = self.settings()
        self._note.setVisible(settings is not None)
        if settings is None:
            self._note.clear()
            return
        text = with_form_names(settings.message)
        if settings.state == NOT_POSSIBLE:
            text = f"Not cancelled for this run. {text}"
            self._note.setStyleSheet(_WARNING_STYLE)
        else:
            self._note.setStyleSheet(_NOTE_STYLE)
        self._note.setText(text)
