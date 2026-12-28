"""What the metadata of a measured current means.

The EmStat Pico sends two metadata fields with a measured value
(MethodSCRIPT manual v1.8, section 5.2, Table 4):

* **status**, one hexadecimal character of bits: 1 timing not met,
  2 overload, 4 underload, 8 overload warning; 0 is OK;
* **range**, two hexadecimal characters: the index of the current range the
  value was measured on (section B.3.4, Tables 38 and 39 for this
  instrument).

:mod:`src.comms.protocol` decodes both fields. This module names them, and
translates them into the codes a PSTrace session file uses, which are
different numbers (see :func:`pstrace_range_code`).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from src.comms.protocol import (
    STATUS_OVERLOAD,
    STATUS_OVERLOAD_WARNING,
    STATUS_TIMING_NOT_MET,
    STATUS_UNDERLOAD,
)

#: Status bits in the order of Table 4, with the name used in results.
STATUS_BITS: tuple[tuple[int, str], ...] = (
    (STATUS_TIMING_NOT_MET, "timing_not_met"),
    (STATUS_OVERLOAD, "overload"),
    (STATUS_UNDERLOAD, "underload"),
    (STATUS_OVERLOAD_WARNING, "overload_warning"),
)

#: One line for file headers and tool notes, so every place says the same.
STATUS_LEGEND = (
    "0 OK, 1 timing not met, 2 overload, 4 underload, 8 overload warning "
    "(bits, so they can add up)"
)


def status_flags(status: Optional[int]) -> list[str]:
    """Return the names of the bits set in a status value.

    Args:
        status: Status bits as sent by the instrument, or None when it
            sent none.

    Returns:
        ``[]`` for OK and for None; otherwise the names from
        :data:`STATUS_BITS`, in bit order.
    """
    if not status:
        return []
    return [name for bit, name in STATUS_BITS if status & bit]


@dataclass(frozen=True)
class CurrentRangeInfo:
    """One current range of the EmStat Pico.

    Attributes:
        range_id: Index sent in the range metadata field.
        name: Range name as the manual prints it.
        underload_a: Current below which the instrument sets the
            underload bit (4% of the converter span), in amperes.
        maximum_a: Largest current the range can measure, in amperes.
        palmsens_cr: Number of the same range in PalmSens's own
            ``CurrentRanges`` list, used for PSTrace session files.
    """

    range_id: int
    name: str
    underload_a: float
    maximum_a: float
    palmsens_cr: int


def _table(rows: list[tuple[int, str, float, float, int]]) -> dict:
    return {row[0]: CurrentRangeInfo(*row) for row in rows}


#: EmStat Pico current ranges by metadata index. Index, name, underload and
#: maximum are copied from the MethodSCRIPT manual v1.8: Table 38 (low
#: speed mode, 0x00-0x0B) and Table 39 (high speed mode, 0x80-0x89). The
#: last number is PalmSens's ``CurrentRanges`` value for the range of that
#: nominal size (the vendor names 1.95 uA "2 uA", 62.5 uA "63 uA", and so
#: on), from the type stubs of the public PalmSens SDK.
EMSTAT_PICO_RANGES: dict[int, CurrentRangeInfo] = _table([
    (0x00, "100 nA", 2.44e-9, 60.0e-9, 3),
    (0x01, "1.95 uA", 35.1e-9, 1.17e-6, 10),
    (0x02, "3.91 uA", 95.6e-9, 2.34e-6, 11),
    (0x03, "7.81 uA", 191e-9, 4.68e-6, 12),
    (0x04, "15.63 uA", 382e-9, 9.38e-6, 13),
    (0x05, "31.25 uA", 764e-9, 18.7e-6, 14),
    (0x06, "62.5 uA", 1.53e-6, 37.5e-6, 26),
    (0x07, "125 uA", 3.06e-6, 75.0e-6, 17),
    (0x08, "250 uA", 6.12e-6, 150e-6, 18),
    (0x09, "500 uA", 12.2e-6, 300e-6, 19),
    (0x0A, "1 mA", 24.4e-6, 600e-6, 7),
    (0x0B, "5 mA", 122e-6, 3.00e-3, 20),
    (0x80, "100 nA", 2.44e-9, 60.0e-9, 3),
    (0x81, "1 uA", 24.4e-9, 600e-9, 4),
    (0x82, "6.25 uA", 153e-9, 3.75e-6, 21),
    (0x83, "12.5 uA", 306e-9, 7.50e-6, 22),
    (0x84, "25 uA", 612e-9, 15.0e-6, 23),
    (0x85, "50 uA", 1.22e-6, 30.0e-6, 24),
    (0x86, "100 uA", 2.44e-6, 60.0e-6, 6),
    (0x87, "200 uA", 4.90e-6, 120e-6, 25),
    (0x88, "1 mA", 24.4e-6, 600e-6, 7),
    (0x89, "5 mA", 122e-6, 3.00e-3, 20),
])


def range_info(range_id: Optional[int]) -> Optional[CurrentRangeInfo]:
    """Return the table entry for a range index, or None if unknown."""
    if range_id is None:
        return None
    return EMSTAT_PICO_RANGES.get(int(range_id))


def range_name(range_id: Optional[int]) -> Optional[str]:
    """Return the manual's name of a range index, or None if unknown."""
    info = range_info(range_id)
    return info.name if info is not None else None


# ---------------------------------------------------------------------------
# PSTrace session-file codes
# ---------------------------------------------------------------------------

#: What ChatStat wrote in the ``C`` field of every current reading before it
#: recorded the range (PSTrace reads it as its 1 uA range). Still written
#: for a reading whose range is not known.
PSTRACE_RANGE_UNKNOWN = 3

#: PalmSens ``ReadingStatus`` values, the ``S`` field of a current reading
#: in a session file (type stubs of the public PalmSens SDK; 0, 1 and 2
#: were also read back from files PSTrace wrote).
PSTRACE_STATUS_OK = 0
PSTRACE_STATUS_OVERLOAD = 1
PSTRACE_STATUS_UNDERLOAD = 2
PSTRACE_STATUS_OVERLOAD_WARNING = 3


def pstrace_range_code(range_id: Optional[int]) -> int:
    """Translate a range index into the ``C`` field of a session file.

    A PSTrace session file does not store the instrument's range index. It
    stores PalmSens's own ``CurrentRanges`` number minus one (100 pA is
    -1, 1 nA is 0, 10 uA is 4). The minus-one rule was read back from
    files PSTrace wrote: the decade ranges from 1 uA to 100 uA on another
    PalmSens instrument, and 5 mA as the top range of an instrument of
    this family. The codes for 1.95 uA to 500 uA follow the same rule but
    were not checked against a file PSTrace wrote for an EmStat Pico.

    Args:
        range_id: Range index from the metadata, or None.

    Returns:
        The session-file code, or :data:`PSTRACE_RANGE_UNKNOWN` when the
        index is None or not in :data:`EMSTAT_PICO_RANGES`.
    """
    info = range_info(range_id)
    if info is None:
        return PSTRACE_RANGE_UNKNOWN
    return info.palmsens_cr - 1


def pstrace_status_code(status: Optional[int]) -> int:
    """Translate status bits into the ``S`` field of a session file.

    The session file holds one status per reading, not bits, so the most
    serious condition wins: overload, then underload, then overload
    warning. "Timing not met" has no place in this field; it stays in the
    status bits ChatStat stores beside the curve.

    Args:
        status: Status bits from the metadata, or None.

    Returns:
        A ``PSTRACE_STATUS_*`` value; OK for None.
    """
    if not status:
        return PSTRACE_STATUS_OK
    if status & STATUS_OVERLOAD:
        return PSTRACE_STATUS_OVERLOAD
    if status & STATUS_UNDERLOAD:
        return PSTRACE_STATUS_UNDERLOAD
    if status & STATUS_OVERLOAD_WARNING:
        return PSTRACE_STATUS_OVERLOAD_WARNING
    return PSTRACE_STATUS_OK
