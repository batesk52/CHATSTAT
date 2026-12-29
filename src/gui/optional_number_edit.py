"""A number field that may be left empty.

The other number fields of the parameter form are spin boxes, and a spin
box always holds a number. A parameter with no default (the CA measuring
share, ``acquisition_frac``, and the samples per point of CA and CV,
``samples_per_point``) needs a third state: "not set", which leaves the
key out of the run's parameters so the script does not change. This field
shows that state as an empty box.

The field never corrects what was typed and never falls back to a default.
:meth:`OptionalNumberEdit.value` returns ``None`` for an empty field, a
number for a plain number and the typed text for anything else. The text
goes on to the place that builds the run or the file, which refuses it and
says what was typed. While the field holds a value that will be refused it
has a red border.

A field made with ``integer=True`` is for a whole number: "50" is read as
the integer 50 and shown as "50". A number with a fractional part is not
rounded; it is returned as typed (2.5) and refused like any other wrong
value.
"""

from __future__ import annotations

import math
import re
from typing import Any, Callable, Optional

from PyQt6.QtWidgets import QLineEdit, QWidget

#: A plain decimal number: digits, at most one decimal point, an optional
#: exponent. ``float()`` alone also accepts "nan", "inf" and "1_0".
_PLAIN_NUMBER_RE = re.compile(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?")

#: Decimal places kept, the same as the form's spin boxes.
DEFAULT_DECIMALS = 6

_INVALID_STYLE = "QLineEdit { border: 1px solid #d62728; }"


def parse_optional_number(
    text: str, decimals: int = DEFAULT_DECIMALS, integer: bool = False
) -> int | float | str | None:
    """Return what the text of an optional number field means.

    Args:
        text: The text of the field.
        decimals: Decimal places a number is rounded to.
        integer: True for a field that holds a whole number. A number
            without a fractional part is then returned as an ``int``, and
            one with a fractional part as typed, not rounded.

    Returns:
        ``None`` for an empty field (spaces only count as empty); the
        number, rounded, for a plain decimal number (one comma with no
        point is read as the decimal point, as "0,373"); the text itself,
        without the spaces around it, for anything else.
    """
    stripped = text.strip()
    if not stripped:
        return None
    candidate = stripped
    if candidate.count(",") == 1 and "." not in candidate:
        candidate = candidate.replace(",", ".")
    if _PLAIN_NUMBER_RE.fullmatch(candidate):
        number = float(candidate)
        if not integer:
            return round(number, decimals)
        if math.isfinite(number) and number == int(number):
            return int(number)
        return number
    return stripped


def format_optional_number(value: Any, decimals: int = DEFAULT_DECIMALS) -> str:
    """Return the text an optional number field shows for a value.

    Args:
        value: ``None`` (not set), a number, or anything else a file held.
        decimals: Decimal places a number is written with, at most.

    Returns:
        ``""`` for ``None``; a number without trailing zeros (``0.373``);
        ``str(value)`` for anything else, so that a wrong value from a file
        is shown and refused instead of being dropped.
    """
    if value is None:
        return ""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return str(value)
    if not math.isfinite(value):
        return str(value)
    text = f"{value:.{decimals}f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


class OptionalNumberEdit(QLineEdit):
    """A text field for a number that may be left empty.

    Args:
        check: Called with :meth:`value`; returns a sentence that says what
            is wrong with it, or ``None``. It only decides the red border.
            The refusal itself is made where the run or the file is built.
        decimals: Decimal places a number is rounded to and shown with.
        parent: Optional Qt parent.
        integer: True for a whole number (see
            :func:`parse_optional_number`).
    """

    def __init__(
        self,
        check: Optional[Callable[[Any], Optional[str]]] = None,
        decimals: int = DEFAULT_DECIMALS,
        parent: Optional[QWidget] = None,
        integer: bool = False,
    ) -> None:
        super().__init__(parent)
        self._check = check
        self._decimals = decimals
        self._integer = integer
        self.textChanged.connect(self._mark)

    def value(self) -> int | float | str | None:
        """Return ``None`` (empty), the number, or the text as typed."""
        return parse_optional_number(
            self.text(), self._decimals, self._integer
        )

    def set_value(self, value: Any) -> None:
        """Show a value; ``None`` empties the field."""
        self.setText(format_optional_number(value, self._decimals))

    def problem(self) -> Optional[str]:
        """Return what is wrong with the value, or ``None``."""
        value = self.value()
        if value is None or self._check is None:
            return None
        return self._check(value)

    def refresh(self) -> None:
        """Check the value again and set the border.

        For a rule that also reads another field of the form (the samples
        per point depend on the t interval of a CA and on the step, scan
        rate and bandwidth of a CV): the form calls this when that other
        field changes.
        """
        self._mark()

    def _mark(self) -> None:
        """Give the field a red border while its value will be refused."""
        self.setStyleSheet(_INVALID_STYLE if self.problem() else "")
