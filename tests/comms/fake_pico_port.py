"""A stand-in for the serial port with a simulated instrument behind it.

``FakePicoPort`` takes the place of the ``serial.Serial`` object inside a
``PicoConnection``. It plays one chronoamperometry run the way the
instrument and the Windows serial driver do together:

* The instrument takes one sample every ``t_interval`` and sends one packet
  line for it, whether or not anyone is reading.
* Unread bytes wait in a receive buffer of fixed size. When it is full the
  driver's XON/XOFF flow control stops the instrument, which then cannot
  keep its sample times: the first sample after the pause carries the
  "timing not met" status bit, and every later sample is late by the length
  of the pause.
* Reading costs what it costs on Windows: each ``read`` call and each
  ``in_waiting`` query hands the interpreter lock to other threads the way
  the driver calls of pyserial do, and every change of ``timeout`` is a
  reconfiguration of the port.

There is no device thread: the instrument's side is worked out from the
clock on every call, so a reader that is kept from running still finds
the lines the instrument sent in the meantime.

``held_lines`` sets up what a cut-off run leaves behind: a full receive
buffer, and lines of that run that flow control holds in the instrument.
They arrive, at the speed of the line, once the buffer has room again, and
that is first when someone purges it.

The port counts what the reader did (``read_calls``, ``reconfigurations``)
and what the instrument saw (``late_points``, ``max_backlog_lines``), so a
test can say whether a run was read at the speed it was measured.
"""

from __future__ import annotations

import io
import time
from typing import Optional

# One CA packet: applied potential and current with status and range,
# 29 characters and a line feed, as the instrument sends it.
_POTENTIAL = f"da{2**27 + 250000:07X}u"
LINE_BYTES = 30

# The receive buffer the connection asks Windows for (65536 bytes) plus
# what the USB bridge and the instrument hold before the script stalls.
# On the instrument the first late sample came with 2213 to 2261 unread
# lines in three runs.
DEFAULT_RX_CAPACITY = 2240 * LINE_BYTES

STATUS_TIMING_NOT_MET = 1
BYTES_PER_S = 23040  # 230400 baud, ten bits a byte


def packet_line(index: int, status: int = 0, range_index: int = 2) -> bytes:
    """Return the packet line of sample ``index`` (current in pA = index)."""
    current = f"ba{2**27 + 100000 + (index % 1000):07X}p"
    return (
        f"P{_POTENTIAL};{current},1{status:X},2{range_index:02X}\n"
    ).encode("ascii")


# A line of an earlier run: told apart by its current range.
STALE_LINE = packet_line(999, range_index=5)


class FakePicoPort(io.RawIOBase):
    """Serial port double that simulates one CA run in real time.

    Args:
        t_interval: Sample interval of the run in seconds.
        n_points: Number of samples the instrument takes.
        instant_points: The first this many samples are ready at once,
            as if the run had already been going on. Flow control does
            not make these late. The rest follow one per ``t_interval``,
            from the moment the reader has taken the last of the first
            ones out of the buffer: the paced part starts with a reader
            that has kept up so far.
        rx_capacity: Bytes that fit between the instrument and the reader
            before flow control stops the instrument.
        resume_below: Buffer level at which a stopped instrument resumes.
        reconfigure_s: Time one change of ``timeout`` takes.
        handoffs_per_read: Times a ``read`` call lets other threads have
            the interpreter lock (pyserial makes four driver calls).
        held_lines: Lines of an earlier, cut-off run that flow control
            holds in the instrument. The buffer starts full of that run.
    """

    def __init__(
        self,
        t_interval: float,
        n_points: int,
        *,
        instant_points: int = 0,
        rx_capacity: int = DEFAULT_RX_CAPACITY,
        resume_below: Optional[int] = None,
        reconfigure_s: float = 0.0,
        handoffs_per_read: int = 4,
        held_lines: int = 0,
    ) -> None:
        super().__init__()
        self.is_open = True
        self._timeout: Optional[float] = 5.0
        self._t_interval = float(t_interval)
        self._n_points = int(n_points)
        self._instant = int(instant_points)
        self._capacity = int(rx_capacity)
        self._resume_below = (
            int(resume_below)
            if resume_below is not None
            else max(0, self._capacity - 4096)
        )
        self._reconfigure_s = float(reconfigure_s)
        self._handoffs = int(handoffs_per_read)

        self._rx = bytearray()
        self._held = bytearray(STALE_LINE * int(held_lines))
        self._released_at: Optional[float] = None
        if held_lines:
            self._rx += STALE_LINE * (self._capacity // LINE_BYTES)
        self._written = bytearray()
        self._loading = False
        self._running = False
        self._start: float = 0.0
        self._paced_from: Optional[float] = None
        self._slip: float = 0.0
        self._next: int = 0
        self._paused_at: Optional[float] = None
        self._tail_sent = False

        # What the reader did.
        self.read_calls = 0
        self.in_waiting_calls = 0
        self.reconfigurations = 0
        self.purges = 0
        self.bytes_read = 0
        # What the instrument saw.
        self.late_points: list[int] = []
        self.max_backlog_bytes = 0
        self.finished_at: Optional[float] = None
        self.aborted = False

    # ---- pyserial surface --------------------------------------------

    @property
    def timeout(self) -> Optional[float]:
        return self._timeout

    @timeout.setter
    def timeout(self, value: Optional[float]) -> None:
        # pyserial reconfigures the whole port on every assignment, also
        # when the value is the one already set.
        self._timeout = value
        self.reconfigurations += 1
        if self._reconfigure_s > 0:
            time.sleep(self._reconfigure_s)

    @property
    def in_waiting(self) -> int:
        self.in_waiting_calls += 1
        time.sleep(0)
        self._advance(time.perf_counter())
        return len(self._rx)

    def read(self, size: int = 1) -> bytes:
        """Return up to ``size`` bytes, waiting at most ``timeout`` for them."""
        self.read_calls += 1
        for _ in range(self._handoffs):
            time.sleep(0)
        now = time.perf_counter()
        deadline = None if self._timeout is None else now + self._timeout
        while True:
            self._advance(now)
            if len(self._rx) >= size or not self.is_open:
                break
            if deadline is not None and now >= deadline:
                break
            wake = self._next_event(now)
            if deadline is not None:
                wake = min(wake, deadline)
            time.sleep(min(max(wake - now, 0.0002), 0.05))
            now = time.perf_counter()
        data = bytes(self._rx[:size])
        del self._rx[:size]
        self.bytes_read += len(data)
        return data

    def write(self, data: bytes) -> int:
        self._written += data
        if data == b"Z\n":
            if self._running:
                self.aborted = True
                # The instrument echoes the command: a waiting read ends.
                self._rx += b"Z\n"
            self._running = False
            self._loading = False
        elif data == b"e\n":
            self._loading = True
        elif data == b"\n" and self._loading:
            self._loading = False
            self._begin()
        return len(data)

    def flush(self) -> None:
        pass

    def reset_input_buffer(self) -> None:
        self.purges += 1
        self._rx.clear()
        self._release_held(time.perf_counter())

    def set_buffer_size(self, rx_size: int = 4096, tx_size: int = 0) -> None:
        pass

    def close(self) -> None:
        self.is_open = False
        self._running = False

    # ---- what a test reads -------------------------------------------

    @property
    def max_backlog_lines(self) -> int:
        """Largest number of unread lines in the buffer in the paced part."""
        return self.max_backlog_bytes // LINE_BYTES

    @property
    def points_sent(self) -> int:
        return self._next

    @property
    def paced_from(self) -> Optional[float]:
        """When the paced part began (``time.perf_counter`` clock)."""
        return self._paced_from

    # ---- the instrument ----------------------------------------------

    def _begin(self) -> None:
        self._start = time.perf_counter()
        self._paced_from = None if self._instant else self._start
        self._slip = 0.0
        self._next = 0
        self._paused_at = None
        self._tail_sent = False
        self._running = True
        self._rx += b"e\nM0007\n"

    def _due(self, index: int) -> float:
        """When sample ``index`` is taken, pauses so far included."""
        if index < self._instant:
            return self._start
        if self._paced_from is None:
            return float("inf")
        paced = index - self._instant
        return self._paced_from + paced * self._t_interval + self._slip

    def _next_event(self, now: float) -> float:
        if not self._running or self._next >= self._n_points:
            return now + 0.05
        if self._paused_at is not None or self._paced_from is None:
            return now + 0.001
        return self._due(self._next)

    def _release_held(self, now: float) -> None:
        """Send the held lines of the earlier run once the buffer has room."""
        if not self._held:
            return
        if self._released_at is None:
            if len(self._rx) > self._resume_below:
                return
            self._released_at = now  # flow control lets go
        due = int((now - self._released_at) * BYTES_PER_S)
        count = min(len(self._held), due)
        self._rx += self._held[:count]
        del self._held[:count]
        self._released_at += count / BYTES_PER_S

    def _advance(self, now: float) -> None:
        """Bring the instrument's side up to ``now``."""
        self._release_held(now)
        if not self._running:
            return
        while self._next < self._n_points:
            index = self._next
            status = 0
            if self._paced_from is None and index == self._instant:
                # Every sample from before the test is sent. The paced
                # part starts once the reader has taken them all.
                if self._rx:
                    return
                self._paced_from = now
                self.max_backlog_bytes = 0
            if self._paused_at is not None:
                if len(self._rx) > self._resume_below:
                    return
                # Flow control lets go: the sample is taken now, late.
                self._slip += now - self._paused_at
                self._paused_at = None
                status = STATUS_TIMING_NOT_MET
            elif self._due(index) > now:
                return
            if len(self._rx) + LINE_BYTES > self._capacity:
                if index < self._instant:
                    return  # a backlog from before the test: not late
                self._paused_at = max(self._due(index), self._start)
                return
            if status:
                self.late_points.append(index)
            self._rx += packet_line(index, status)
            self._next += 1
            if len(self._rx) > self.max_backlog_bytes:
                self.max_backlog_bytes = len(self._rx)
        if not self._tail_sent:
            self._tail_sent = True
            self.finished_at = now
            self._rx += b"*\n+\n"
