"""A script start does not pass on what an earlier run still sends.

On the instrument, the run after a cut-off run began with 107 points of
the cut-off one. That run had ended with the reader far behind: the receive
buffer was full, so flow control was holding the instrument, with more
lines waiting in it. The script start purged the buffer once. The purge
made room, the instrument sent again, and the lines it had held arrived
after the purge.
"""

from __future__ import annotations

import logging
import os
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from fake_pico_port import STALE_LINE, FakePicoPort, packet_line  # noqa: E402
from src.comms import serial_connection  # noqa: E402
from src.comms.serial_connection import (  # noqa: E402
    ABORT_SETTLE_S,
    STALE_QUIET_S,
    PicoConnection,
)

_SCRIPT = ["cell_off"]
_HELD_LINES = 107  # as on the instrument


def _connection(port) -> PicoConnection:
    connection = PicoConnection("TEST")
    connection._serial = port  # noqa: SLF001 - the double takes the port's place
    return connection


def _lines(connection: PicoConnection, count: int) -> list[str]:
    return [connection.read_response(timeout=2.0) for _ in range(count)]


def _own_lines(n_points: int) -> list[str]:
    """What the instrument sends for the new run alone."""
    packets = [packet_line(i).decode("ascii").strip() for i in range(n_points)]
    return ["e", "M0007", *packets, "*", "+"]


def test_lines_the_instrument_held_do_not_reach_the_new_run(caplog) -> None:
    port = FakePicoPort(0.02, 5, held_lines=_HELD_LINES)
    connection = _connection(port)

    with caplog.at_level(logging.WARNING, logger=serial_connection.__name__):
        connection.send_script(_SCRIPT)
    lines = _lines(connection, 9)

    assert STALE_LINE.decode("ascii").strip() not in lines
    assert lines == _own_lines(5)
    # The held lines came after the purge, and the log says so.
    assert f"Discarded {_HELD_LINES * len(STALE_LINE)} bytes" in caplog.text


def test_a_start_with_nothing_left_over_takes_as_long_as_before(
    monkeypatch, caplog
) -> None:
    port = FakePicoPort(0.02, 5)
    connection = _connection(port)
    slept: list[float] = []

    class _Clock:
        """The connection module's ``time``, with every sleep noted."""

        monotonic = staticmethod(time.monotonic)

        @staticmethod
        def sleep(seconds: float) -> None:
            slept.append(seconds)
            time.sleep(seconds)

    monkeypatch.setattr(serial_connection, "time", _Clock)
    started = time.perf_counter()
    with caplog.at_level(logging.WARNING, logger=serial_connection.__name__):
        connection.send_script(_SCRIPT)
    took = time.perf_counter() - started

    # After the abort command: asleep, one purge, one read that waits the
    # quiet period and gets nothing. Together the 0.3 s of the single purge.
    assert slept[0] == pytest.approx(ABORT_SETTLE_S - STALE_QUIET_S)
    assert port.purges == 1 and port.read_calls == 1
    assert port.timeout == STALE_QUIET_S
    # Then the script: the pause after "e" and one per script line.
    assert slept[1:] == [0.05, 0.002]
    assert ABORT_SETTLE_S + 0.05 <= took < ABORT_SETTLE_S + 0.05 + 0.25
    assert caplog.text == ""
    assert _lines(connection, 9) == _own_lines(5)


def test_a_device_that_keeps_sending_does_not_hold_the_start_for_ever(
    monkeypatch, caplog
) -> None:
    monkeypatch.setattr(serial_connection, "STALE_LIMIT_S", 0.3)
    port = FakePicoPort(0.02, 5, held_lines=5000)  # 6.5 s of sending
    connection = _connection(port)

    started = time.perf_counter()
    with caplog.at_level(logging.WARNING, logger=serial_connection.__name__):
        connection.send_script(_SCRIPT)

    assert time.perf_counter() - started < 2.0
    assert "still sending" in caplog.text
    assert bytes(port._written).endswith(b"e\ncell_off\n\n")  # noqa: SLF001
