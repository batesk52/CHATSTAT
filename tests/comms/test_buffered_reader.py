"""``PicoConnection.read_response`` reads the port in blocks.

A chronoamperometry run at 0.005 s sends 200 lines of 30 bytes every
second. Reading them one byte per driver call, and changing the port's
timeout before and after every line, could not keep up with that. These
tests pin down what the block reader does instead, and that it still hands
out the same lines.

No instrument: a small double stands in for ``serial.Serial``.
"""

from __future__ import annotations

import threading
from typing import Optional

import pytest
import serial

from fake_pico_port import LINE_BYTES, FakePicoPort, packet_line
from src.comms.serial_connection import (
    COMMAND_TIMEOUT,
    MEASUREMENT_TIMEOUT,
    PicoConnection,
    PicoConnectionError,
)


class _ChunkPort:
    """Serial port double: bytes arrive in the chunks a test lists.

    One chunk arrives each time the reader has to wait for data. ``None``
    in the list is a wait that ends in a timeout.
    """

    is_open = True

    def __init__(self, chunks: list[Optional[bytes]]) -> None:
        self._chunks = list(chunks)
        self._held = bytearray()
        self._timeout: Optional[float] = COMMAND_TIMEOUT
        self.timeouts_set: list[Optional[float]] = []
        self.timeout_at_read: list[Optional[float]] = []
        self.read_sizes: list[int] = []
        self.written = bytearray()

    @property
    def timeout(self) -> Optional[float]:
        return self._timeout

    @timeout.setter
    def timeout(self, value: Optional[float]) -> None:
        self._timeout = value
        self.timeouts_set.append(value)

    @property
    def in_waiting(self) -> int:
        return len(self._held)

    def _wait_for_data(self) -> None:
        if not self._held and self._chunks:
            chunk = self._chunks.pop(0)
            if chunk is not None:
                self._held += chunk

    def read(self, size: int = 1) -> bytes:
        self.timeout_at_read.append(self._timeout)
        self.read_sizes.append(size)
        self._wait_for_data()
        data = bytes(self._held[:size])
        del self._held[:size]
        return data

    def readline(self) -> bytes:
        self.timeout_at_read.append(self._timeout)
        self._wait_for_data()
        end = self._held.find(b"\n")
        end = len(self._held) if end < 0 else end + 1
        data = bytes(self._held[:end])
        del self._held[:end]
        return data

    def write(self, data: bytes) -> int:
        self.written += data
        return len(data)

    def flush(self) -> None:
        pass

    def reset_input_buffer(self) -> None:
        self._held.clear()


def _connection(port) -> PicoConnection:
    connection = PicoConnection("TEST")
    connection._serial = port  # noqa: SLF001 - the double takes the port's place
    return connection


def _read_all(connection: PicoConnection, count: int, timeout=None) -> list[str]:
    return [connection.read_response(timeout=timeout) for _ in range(count)]


_STREAM = b"e\nM0007\nPda8030D40u;ba8018704p,10,202\n*\n+\n"
_LINES = ["e", "M0007", "Pda8030D40u;ba8018704p,10,202", "*", "+"]


@pytest.mark.parametrize(
    "chunks",
    [
        [_STREAM],
        [bytes([b]) for b in _STREAM],
        [_STREAM[:12], _STREAM[12:30], _STREAM[30:]],
        [_STREAM[:8], _STREAM[8:9], _STREAM[9:]],
    ],
    ids=["one block", "byte by byte", "split inside a line", "split at a line end"],
)
def test_lines_come_out_whole_and_in_order(chunks) -> None:
    connection = _connection(_ChunkPort(chunks))

    assert _read_all(connection, 5, timeout=MEASUREMENT_TIMEOUT) == _LINES


def test_a_carriage_return_before_the_line_feed_is_dropped() -> None:
    connection = _connection(_ChunkPort([b"M0007\r\n*\r\n"]))

    assert _read_all(connection, 2) == ["M0007", "*"]


def test_a_blank_line_and_a_silent_port_both_read_as_empty() -> None:
    connection = _connection(_ChunkPort([b"\n+\n", None]))

    assert connection.read_response() == ""  # the blank line
    assert connection.read_response() == "+"
    assert connection.read_response() == ""  # nothing arrived in time


def test_the_start_of_a_line_waits_for_its_end() -> None:
    port = _ChunkPort([b"Pda8030", None, b"D40u\n"])
    connection = _connection(port)

    # The timeout comes with half a line read: nothing is handed out, and
    # the half is not lost.
    assert connection.read_response(timeout=2.0) == ""
    assert connection.read_response(timeout=2.0) == "Pda8030D40u"


def test_a_run_is_read_in_blocks_with_one_change_of_timeout() -> None:
    lines = 2000
    port = FakePicoPort(0.005, lines, instant_points=lines)
    connection = _connection(port)
    port.write(b"e\n")
    port.write(b"\n")  # the script starts; every line is ready to be read

    got = _read_all(connection, lines + 4, timeout=MEASUREMENT_TIMEOUT)

    assert got[:2] == ["e", "M0007"]
    assert got[2] == packet_line(0).decode("ascii").rstrip("\n")
    assert got[lines + 1] == packet_line(lines - 1).decode("ascii").rstrip("\n")
    assert got[-2:] == ["*", "+"]
    assert port.bytes_read == lines * LINE_BYTES + len(b"e\nM0007\n*\n+\n")
    # One read call per byte would be 60,012 calls, and a timeout swap
    # around every line 4,008 reconfigurations of the port.
    assert port.read_calls < lines // 10
    assert port.reconfigurations == 1


def test_the_port_timeout_is_touched_only_when_it_changes() -> None:
    port = _ChunkPort([b"a\n", b"b\n", b"c\n", b"d\n", b"e\nf\n"])
    connection = _connection(port)

    connection.read_response(timeout=120.0)
    connection.read_response(timeout=120.0)
    connection.read_response(timeout=2.0)
    connection.read_response(timeout=2.0)
    connection.read_response(timeout=120.0)

    assert port.timeouts_set == [120.0, 2.0, 120.0]
    # A line that is already here is handed out without the port.
    assert connection.read_response(timeout=2.0) == "f"
    assert port.timeouts_set == [120.0, 2.0, 120.0]


def test_a_read_without_a_timeout_uses_the_command_timeout() -> None:
    port = _ChunkPort([b"a\n", b"b\n", b"c\n", b"d\n"])
    connection = _connection(port)

    connection.read_response()
    assert port.timeouts_set == []  # the port already had it
    assert port.timeout_at_read[-1] == COMMAND_TIMEOUT

    connection.set_timeout(1.5)
    connection.read_response()
    assert port.timeout_at_read[-1] == 1.5

    connection.read_response(timeout=120.0)
    assert port.timeout_at_read[-1] == 120.0
    connection.read_response()  # back to the one set_timeout() chose
    assert port.timeout_at_read[-1] == 1.5
    assert port.timeouts_set == [1.5, 120.0, 1.5]


def test_a_command_after_a_measurement_waits_the_command_timeout() -> None:
    port = _ChunkPort([b"+\n", b"tespico1601\n*\n"])
    connection = _connection(port)
    assert connection.read_response(timeout=MEASUREMENT_TIMEOUT) == "+"
    assert port.timeout == MEASUREMENT_TIMEOUT

    assert connection.send_command("t") == "espico1601"

    # Left at the measurement timeout, a command to a silent device
    # would block for two minutes.
    assert port.timeout_at_read[-1] == COMMAND_TIMEOUT


def test_a_command_does_not_get_lines_left_from_a_measurement() -> None:
    port = _ChunkPort([b"+\nleft over\n", b"tespico1601\n*\n"])
    connection = _connection(port)
    assert connection.read_response() == "+"  # "left over" is now buffered

    assert connection.send_command("t") == "espico1601"
    port._chunks.append(b"next\n")  # noqa: SLF001
    assert connection.read_response() == "next"


def test_a_new_script_drops_lines_left_from_the_last_run() -> None:
    port = _ChunkPort([b"+\nleft over\n"])
    connection = _connection(port)
    assert connection.read_response() == "+"

    connection.send_script(["cell_off"])
    port._chunks.append(b"e\nM0007\n")  # noqa: SLF001

    assert _read_all(connection, 2) == ["e", "M0007"]
    assert bytes(port.written) == b"Z\ne\ncell_off\n\n"


def test_abort_can_be_sent_while_a_read_is_waiting() -> None:
    reading = threading.Event()
    release = threading.Event()

    class _WaitingPort(_ChunkPort):
        def read(self, size: int = 1) -> bytes:
            reading.set()
            release.wait(10.0)
            return super().read(size)

    port = _WaitingPort([b"+\n"])
    connection = _connection(port)
    got: list[str] = []
    reader = threading.Thread(
        target=lambda: got.append(
            connection.read_response(timeout=MEASUREMENT_TIMEOUT)
        )
    )
    reader.start()
    try:
        assert reading.wait(5.0), "the reader never reached the port"

        sender = threading.Thread(target=connection.abort)
        sender.start()
        sender.join(2.0)

        assert not sender.is_alive(), "abort() waited for the read to end"
        assert bytes(port.written) == b"Z\n"
    finally:
        release.set()
        reader.join(5.0)
    assert got == ["+"]


def test_a_port_error_is_reported_as_a_connection_error() -> None:
    class _BrokenPort(_ChunkPort):
        def read(self, size: int = 1) -> bytes:
            raise serial.SerialException("device removed")

    connection = _connection(_BrokenPort([]))

    with pytest.raises(PicoConnectionError, match="device removed"):
        connection.read_response()


def test_reading_without_a_port_is_a_connection_error() -> None:
    with pytest.raises(PicoConnectionError, match="Not connected"):
        PicoConnection("TEST").read_response()
