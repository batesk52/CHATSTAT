"""The measuring share field of a CV, with a mains picker.

The share that averages mains hum out depends on the time a point takes,
which follows from the step and the scan rate. The small button in the field
works it out for 60 Hz or 50 Hz from the form's own values and fills it in.

The share does not follow when the step or the scan rate is changed later,
because the field may hold a number the person chose for another reason.
Instead the field gets an amber border while its share covers no whole number
of mains cycles, and its help text says how many it covers.
"""

from __future__ import annotations

from typing import Any, Callable, Mapping, Optional

from PyQt6.QtGui import QResizeEvent
from PyQt6.QtWidgets import QMenu, QToolButton, QWidget

from src.gui.optional_number_edit import OptionalNumberEdit
from src.techniques.mains import (
    MAINS_FREQUENCIES,
    covers_whole_cycles,
    cv_mains_share,
    cv_point_interval,
    mains_cycles,
)

_ADVICE_STYLE = "QLineEdit { border: 1px solid #e69f00; }"


def mains_advice(params: Mapping[str, Any], share: Any) -> Optional[str]:
    """Say so when a share covers no whole number of mains cycles.

    Args:
        params: The form's CV parameters (``e_step`` and ``scan_rate``).
        share: The value of the field.

    Returns:
        One or two sentences, or ``None`` when the share covers whole
        cycles of 60 Hz or 50 Hz, is not a number, or the point time is
        not known.
    """
    if isinstance(share, bool) or not isinstance(share, (int, float)):
        return None
    try:
        interval = cv_point_interval(params)
    except ValueError:
        return None
    cycles = {hz: mains_cycles(share, interval, hz) for hz in MAINS_FREQUENCIES}
    if any(covers_whole_cycles(n) for n in cycles.values()):
        return None
    covered = " and ".join(f"{n:.2f} cycles of {hz} Hz" for hz, n in cycles.items())
    return (
        f"At this E step and scan rate the share covers {covered}, not a "
        "whole number, so mains hum is not averaged out. Use the Mains "
        "button in the field to pick one that does."
    )


class MainsShareEdit(OptionalNumberEdit):
    """An optional number field with a button that fits it to the mains.

    Args:
        cv_params: Returns the form's current ``e_step`` and ``scan_rate``.
        check: As for :class:`OptionalNumberEdit`.
        parent: Optional Qt parent.
    """

    def __init__(
        self,
        cv_params: Callable[[], Mapping[str, Any]],
        check: Optional[Callable[[Any], Optional[str]]] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(check=check, parent=parent)
        self._cv_params = cv_params
        self._help = ""
        self.button = QToolButton(self)
        self.button.setText("Mains")
        self.button.setToolTip(
            "Fill in the share that averages mains hum out at this E step "
            "and scan rate."
        )
        self.button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.button.setMenu(QMenu(self.button))
        self.button.menu().aboutToShow.connect(self.fill_menu)
        self.setTextMargins(0, 0, self.button.sizeHint().width(), 0)

    def set_help(self, text: str) -> None:
        """Set the help text shown while there is nothing to advise."""
        self._help = text
        self._mark()

    def fill_menu(self) -> None:
        """List the share for each mains frequency, for the values now set."""
        menu = self.button.menu()
        menu.clear()
        menu.setToolTipsVisible(True)
        for hz in MAINS_FREQUENCIES:
            try:
                fit = cv_mains_share(self._cv_params(), hz)
            except ValueError as exc:
                action = menu.addAction(f"{hz} Hz: not possible here")
                action.setToolTip(str(exc))
                action.setEnabled(False)
                continue
            plural = "cycle" if fit.cycles == 1 else "cycles"
            action = menu.addAction(
                f"{hz} Hz: {fit.share:g} ({fit.cycles} whole {plural}, "
                f"{fit.averaging_s * 1e3:.1f} ms)"
            )
            action.triggered.connect(
                lambda _checked=False, share=fit.share: self.set_value(share)
            )

    def advice(self) -> Optional[str]:
        """Return what the field advises about its value, or ``None``."""
        if self.problem() is not None:
            return None
        return mains_advice(self._cv_params(), self.value())

    def resizeEvent(self, event: Optional[QResizeEvent]) -> None:  # noqa: N802
        """Keep the button at the right edge of the field."""
        super().resizeEvent(event)
        size = self.button.sizeHint()
        self.button.setGeometry(
            self.width() - size.width() - 1,
            1,
            size.width(),
            max(1, self.height() - 2),
        )

    def _mark(self) -> None:
        """Red for a value that will be refused, amber for the advice."""
        super()._mark()
        advice = self.advice()
        if advice is not None:
            self.setStyleSheet(_ADVICE_STYLE)
        self.setToolTip(advice or self._help)
