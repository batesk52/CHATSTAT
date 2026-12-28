"""Serial connection manager for the PalmSens EmStat Pico.

Handles UART communication at 230400 baud with XON/XOFF software flow
control (per the PalmSens comm protocol). Provides methods for sending
commands, loading MethodSCRIPT scripts, and reading device responses.

Response lines are read in blocks: ``read_response`` takes every byte the
driver already holds in one call and hands out complete lines from its own
buffer. Reading one byte per call, as ``serial.Serial.readline`` does, costs
four driver calls per byte on Windows and could not keep up with a
chronoamperometry run at 200 points per second.

A script start discards what an earlier run still sends until the line has
been quiet for a moment (``_discard_stale_input_locked``). One purge is not
enough when flow control was holding the instrument: the purge lets it send
again, and the lines it held would be read as the start of the new run.
"""

from __future__ import annotations

import hashlib
import logging
import os
import threading
import time
from typing import Optional

import serial

logger = logging.getLogger(__name__)

# Default serial settings per EmStat Pico communication protocol
BAUDRATE = 230400
BYTESIZE = serial.EIGHTBITS
PARITY = serial.PARITY_NONE
STOPBITS = serial.STOPBITS_ONE
COMMAND_TIMEOUT = 5.0  # seconds for idle commands
MEASUREMENT_TIMEOUT = 120.0  # seconds during measurements

# Script start, after the abort command: the wait before the first purge
# plus one quiet period is the 0.3 s the device has always been given.
ABORT_SETTLE_S = 0.3
STALE_QUIET_S = 0.1  # nothing received for this long: the line is quiet
STALE_LIMIT_S = 3.0  # stop waiting for a quiet line after this long
_STALE_CHUNK = 4096  # bytes taken per discarding read

# Device response markers
RESPONSE_OK = "*\n"
RESPONSE_END = "\n"
PROMPT_IDLE = "\n"


class PicoConnectionError(Exception):
    """Raised when a serial communication error occurs."""


class PicoConnection:
    """Manages the serial connection to an EmStat Pico device.

    Provides connect/disconnect lifecycle, raw command sending, script
    loading, and firmware/serial-number queries. Thread-safe for
    concurrent write access (e.g., abort from GUI thread while engine
    thread reads).

    Attributes:
        port: The COM/serial port path (e.g., 'COM3' or '/dev/ttyUSB0').
        firmware_version: Firmware version string, populated on connect.
        serial_number: Device serial number, populated on connect.
        is_connected: Whether the serial port is currently open.
    """

    def __init__(self, port: Optional[str] = None) -> None:
        """Initialize PicoConnection.

        Args:
            port: Serial port path. Can also be set later via connect().
        """
        self.port: Optional[str] = port
        self.firmware_version: Optional[str] = None
        self.serial_number: Optional[str] = None
        self._serial: Optional[serial.Serial] = None
        self._lock = threading.Lock()
        # Bytes read from the port and not yet handed out as lines
        # (see read_response). Touched only by the thread that reads.
        self._rx = bytearray()
        # The read timeout of commands and of read_response() without an
        # argument. The port's own timeout is changed only when a read
        # needs another value: pyserial reconfigures the whole port on
        # every assignment (SetCommState on Windows).
        self._default_timeout: float = COMMAND_TIMEOUT
        # Provenance for the agent's session log: how many scripts this
        # connection has sent and the digest of the last one.
        self.scripts_sent = 0
        self.last_script_digest: Optional[str] = None

    @property
    def is_connected(self) -> bool:
        """Return True if the serial port is open and ready."""
        return self._serial is not None and self._serial.is_open

    def connect(self, port: Optional[str] = None) -> None:
        """Open the serial connection and query device identity.

        Configures the port for 230400/8N1 with XON/XOFF software flow
        control, then queries firmware version and serial number.

        Args:
            port: Serial port path. Overrides port set in constructor.

        Raises:
            PicoConnectionError: If the port cannot be opened or the
                device does not respond to identity queries.
        """
        if port is not None:
            self.port = port
        if self.port is None:
            raise PicoConnectionError("No serial port specified.")
        if self.is_connected:
            logger.warning("Already connected to %s, disconnecting first.", self.port)
            self.disconnect()

        try:
            self._serial = serial.Serial(
                port=self.port,
                baudrate=BAUDRATE,
                bytesize=BYTESIZE,
                parity=PARITY,
                stopbits=STOPBITS,
                timeout=COMMAND_TIMEOUT,
                xonxoff=True,
                rtscts=False,
                dsrdtr=False,
                write_timeout=2,
            )
            # Increase receive buffer to prevent data loss on long
            # multi-scan sequences (Windows default is only 4096).
            self._serial.set_buffer_size(rx_size=65536, tx_size=4096)
            logger.info("Opened serial port %s at %d baud.", self.port, BAUDRATE)
        except serial.SerialException as exc:
            self._serial = None
            raise PicoConnectionError(
                f"Failed to open port {self.port}: {exc}"
            ) from exc

        # Flush any stale data left in the serial buffer (e.g. from a
        # previous aborted measurement) before querying device identity.
        self._serial.reset_input_buffer()
        self._rx.clear()
        self._default_timeout = COMMAND_TIMEOUT

        # Query device identity
        try:
            self.firmware_version = self.get_firmware_version()
            self.serial_number = self.get_serial_number()
            logger.info(
                "Connected — firmware: %s, serial: %s",
                self.firmware_version,
                self.serial_number,
            )
        except PicoConnectionError:
            self.disconnect()
            raise
        except Exception as exc:
            # Any other failure during the identity handshake (e.g. a
            # malformed response) must still close the port — otherwise
            # the open handle leaks. Normalize to PicoConnectionError.
            self.disconnect()
            raise PicoConnectionError(
                f"Device identity query failed: {exc}"
            ) from exc

    def disconnect(self) -> None:
        """Close the serial connection and reset device info.

        Safe to call even if not connected.
        """
        if self._serial is not None:
            try:
                if self._serial.is_open:
                    self._serial.close()
                    logger.info("Disconnected from %s.", self.port)
            except serial.SerialException as exc:
                logger.warning("Error closing port: %s", exc)
            finally:
                self._serial = None
                self._rx.clear()
                self.firmware_version = None
                self.serial_number = None

    def send_command(self, cmd: str) -> str:
        """Send a single-character command and return the response.

        The device echoes the first character of any command. This echo
        is stripped from the returned response.

        Args:
            cmd: A single command character (e.g., 't', 'i', 'v').

        Returns:
            The device response with the echo character stripped.

        Raises:
            PicoConnectionError: If not connected or communication fails.
        """
        self._ensure_connected()
        with self._lock:
            try:
                # Lines left over from an earlier read are not part of
                # this command's answer.
                self._rx.clear()
                self._set_port_timeout_locked(self._default_timeout)
                # Commands are terminated with LF only
                self._serial.write(f"{cmd}\n".encode("ascii"))
                self._serial.flush()
                logger.debug("Sent command: %r", cmd)

                response = self._read_until_prompt()
                # Strip the device's leading echo of the command's first
                # character. Guard on len > 1 so a legitimate 1-character
                # response is never truncated to empty. NOTE: this is a
                # heuristic — it cannot distinguish a real response that
                # happens to start with the command letter from the echo.
                # Safe for the commands actually used (t, i), whose
                # responses never start with their own command char.
                if len(response) > 1 and response[0] == cmd[0]:
                    response = response[1:]
                return response.strip()
            except serial.SerialException as exc:
                raise PicoConnectionError(
                    f"Communication error sending '{cmd}': {exc}"
                ) from exc

    def send_script(
        self,
        lines: list[str],
        save_to: Optional[str] = None,
    ) -> None:
        """Load a MethodSCRIPT onto the device for execution.

        Sends the 'e' command to enter script mode, then sends each
        script line terminated with LF. An empty line signals end of
        script and starts execution.

        No empty lines are allowed within the script body (the device
        interprets them as end-of-script).

        Args:
            lines: MethodSCRIPT lines to send. Must not contain empty
                strings (use the returned lines from script generators).
            save_to: Optional path to persist the exact script bytes
                sent to the device (one line per file line, LF-terminated).
                Useful for diagnostics — diff against the expected
                template to rule out transport-layer mutation.

        Raises:
            PicoConnectionError: If not connected or communication fails.
            ValueError: If any line in the script is empty.
        """
        self._ensure_connected()
        # Validate: no empty lines in script body, and no line break
        # hidden inside a line (it would reach the device as a second
        # script line; audit 2026-10-08).
        for i, line in enumerate(lines):
            if not line.strip():
                raise ValueError(
                    f"Empty line at index {i} — empty lines terminate "
                    "MethodSCRIPT; remove or fix the script generator."
                )
            if "\n" in line or "\r" in line:
                raise ValueError(
                    f"Line break inside script line {i} ({line!r}); "
                    "one list item must be exactly one MethodSCRIPT line."
                )

        # Digest the exact bytes we'll transmit so the log can be
        # cross-referenced with a saved copy or captured serial dump.
        joined = "".join(f"{line}\n" for line in lines)
        digest = hashlib.sha256(joined.encode("ascii")).hexdigest()[:16]
        logger.info(
            "Script digest=%s lines=%d bytes=%d",
            digest,
            len(lines),
            len(joined),
        )
        self.last_script_digest = digest
        self.scripts_sent += 1
        if save_to is not None:
            try:
                os.makedirs(os.path.dirname(save_to), exist_ok=True)
                with open(save_to, "w", encoding="ascii", newline="") as fh:
                    fh.write(joined)
                logger.info("Script persisted to %s", save_to)
            except OSError as exc:
                logger.warning(
                    "Could not persist script to %s: %s", save_to, exc
                )

        with self._lock:
            try:
                # Abort any running script, then clear stale data
                self._serial.write(b"Z\n")
                self._serial.flush()
                self._discard_stale_input_locked()

                # Enter script-loading mode
                self._serial.write(b"e\n")
                self._serial.flush()
                # Give device time to transition to script-loading
                # mode before sending lines — without this, early
                # lines can arrive before the device is ready,
                # causing e!4001 "unknown command" errors.
                time.sleep(0.05)
                logger.debug("Entered script-loading mode ('e' command).")

                # Send each script line with small inter-line
                # delay to avoid USB serial buffer overrun
                for line in lines:
                    self._serial.write(f"{line}\n".encode("ascii"))
                    self._serial.flush()
                    time.sleep(0.002)

                # Empty line terminates script and starts execution
                self._serial.write(b"\n")
                self._serial.flush()
                logger.info(
                    "Script loaded and execution started (%d lines).",
                    len(lines),
                )
            except serial.SerialException as exc:
                raise PicoConnectionError(
                    f"Error loading script: {exc}"
                ) from exc

    def read_response(self, timeout: Optional[float] = None) -> str:
        """Read a single line from the device.

        Lines come out of a buffer that is filled with everything the
        driver holds, so a line costs a fraction of a driver call instead
        of several per byte. A line is returned only when it is complete;
        the start of a line that has not ended yet stays in the buffer for
        the next call.

        Args:
            timeout: Longest silence to wait through, in seconds. Defaults
                to the connection's command timeout (see ``set_timeout``).

        Returns:
            A single response line with trailing newline stripped, or an
            empty string when nothing arrived within ``timeout``.

        Raises:
            PicoConnectionError: If not connected or a read error occurs.
        """
        self._ensure_connected()
        wait = self._default_timeout if timeout is None else timeout
        try:
            raw = self._read_line(wait)
        except serial.SerialException as exc:
            raise PicoConnectionError(
                f"Error reading response: {exc}"
            ) from exc
        if not raw:
            return ""
        return raw.decode("ascii", errors="replace").rstrip("\r\n")

    def _read_line(self, wait: float) -> Optional[bytes]:
        """Return the next complete line without its line feed.

        Returns None when the port stayed silent for ``wait`` seconds.
        The blocking read stays OUTSIDE the lock, so a GUI-thread
        abort()/halt() can still write while a read is in flight.
        """
        buffer = self._rx
        searched = 0
        while True:
            end = buffer.find(b"\n", searched)
            if end >= 0:
                line = bytes(buffer[:end])
                del buffer[: end + 1]
                return line
            searched = len(buffer)
            port = self._serial
            if port is None:
                raise PicoConnectionError(
                    "Not connected. Call connect() first."
                )
            if port.timeout != wait:
                with self._lock:
                    self._set_port_timeout_locked(wait)
            # Take what has arrived in one call; with nothing waiting,
            # block for the first byte of the next block.
            waiting = port.in_waiting
            chunk = port.read(waiting if waiting > 0 else 1)
            if not chunk:
                return None
            buffer += chunk

    def _discard_stale_input_locked(self) -> int:
        """Throw away what an earlier run still sends. Hold the lock.

        Called at a script start, after the abort command. A run that was
        cut off while the reader was behind leaves the receive buffer full
        and the instrument held by flow control, with more lines waiting
        in it. The purge is what lets the instrument send again, so those
        lines arrive after the purge: with one purge they were read as the
        first points of the new run. Purge, then read and discard until
        nothing has come for ``STALE_QUIET_S``. With nothing left over
        this takes ``ABORT_SETTLE_S``, as the single purge did.

        Returns:
            Number of bytes that arrived after the purge.
        """
        port = self._serial
        time.sleep(ABORT_SETTLE_S - STALE_QUIET_S)
        port.reset_input_buffer()
        self._rx.clear()
        self._set_port_timeout_locked(STALE_QUIET_S)
        late = 0
        deadline = time.monotonic() + STALE_LIMIT_S
        while True:
            chunk = port.read(_STALE_CHUNK)
            if not chunk:
                break
            late += len(chunk)
            if time.monotonic() >= deadline:
                logger.warning(
                    "The device was still sending %.1f s after the abort; "
                    "starting the script anyway.",
                    STALE_LIMIT_S,
                )
                break
        if late:
            logger.warning(
                "Discarded %d bytes of an earlier run that arrived after "
                "the receive buffer was cleared.",
                late,
            )
        return late

    def _set_port_timeout_locked(self, timeout: Optional[float]) -> None:
        """Set the port's read timeout if it differs. Hold the lock.

        Every reader states the timeout it needs before it reads, and the
        port is touched only when that value changes. Assigning
        ``Serial.timeout`` reconfigures the port even for an unchanged
        value, so a swap around every line (set, read, restore) cost two
        port reconfigurations per data point.
        """
        if self._serial is not None and self._serial.timeout != timeout:
            self._serial.timeout = timeout

    def read_responses(
        self, timeout: Optional[float] = None
    ) -> list[str]:
        """Read all available response lines until an empty read.

        Useful for collecting streaming data during measurements. Call
        repeatedly or use read_response() for line-by-line processing.

        Args:
            timeout: Per-line read timeout in seconds.

        Returns:
            List of response lines.
        """
        responses: list[str] = []
        while True:
            line = self.read_response(timeout=timeout)
            if not line:
                break
            responses.append(line)
        return responses

    def get_firmware_version(self) -> str:
        """Query the device firmware version.

        Sends the 't' command (version query).

        Returns:
            Firmware version string (e.g., 'espico 1.6 lr202307').

        Raises:
            PicoConnectionError: If the query fails.
        """
        response = self.send_command("t")
        if not response:
            raise PicoConnectionError(
                "No firmware version response from device."
            )
        # Response may be multi-line; first line is version
        return response.splitlines()[0] if response else ""

    def get_serial_number(self) -> str:
        """Query the device serial number.

        Sends the 'i' command (device info/serial number).

        Returns:
            Device serial number string.

        Raises:
            PicoConnectionError: If the query fails.
        """
        response = self.send_command("i")
        if not response:
            raise PicoConnectionError(
                "No serial number response from device."
            )
        return response.splitlines()[0] if response else ""

    def abort(self) -> None:
        """Abort the currently running measurement.

        Sends the 'Z' command. Thread-safe — can be called from the GUI
        thread while the engine thread reads measurement data.
        """
        self._ensure_connected()
        with self._lock:
            try:
                self._serial.write(b"Z\n")
                self._serial.flush()
                logger.info("Abort command sent.")
            except serial.SerialException as exc:
                raise PicoConnectionError(
                    f"Error sending abort: {exc}"
                ) from exc

    def halt(self) -> None:
        """Halt (pause) the currently running measurement.

        Sends the 'h' command. The measurement can be resumed with
        resume().
        """
        self._ensure_connected()
        with self._lock:
            try:
                self._serial.write(b"h\n")
                self._serial.flush()
                logger.info("Halt command sent.")
            except serial.SerialException as exc:
                raise PicoConnectionError(
                    f"Error sending halt: {exc}"
                ) from exc

    def resume(self) -> None:
        """Resume a halted measurement.

        Sends the 'H' command.
        """
        self._ensure_connected()
        with self._lock:
            try:
                self._serial.write(b"H\n")
                self._serial.flush()
                logger.info("Resume command sent.")
            except serial.SerialException as exc:
                raise PicoConnectionError(
                    f"Error sending resume: {exc}"
                ) from exc

    def set_timeout(self, timeout: float) -> None:
        """Update the read timeout of commands and plain reads.

        This is the timeout ``send_command`` and ``read_response()``
        without an argument use. A ``read_response(timeout=...)`` call
        waits as long as it is told and does not change this value.

        Args:
            timeout: New timeout in seconds.
        """
        self._ensure_connected()
        self._default_timeout = timeout
        # Lock the shared-port mutation so it can't tear against a
        # concurrent read_response() timeout change.
        with self._lock:
            self._set_port_timeout_locked(timeout)

    def _ensure_connected(self) -> None:
        """Raise if the serial port is not open."""
        if not self.is_connected:
            raise PicoConnectionError(
                "Not connected. Call connect() first."
            )

    def wait_until_idle(self, timeout: float = 5.0) -> bool:
        """Block until the device is idle and ready for a new script.

        Polls the device with the version command ('t') until it
        responds, confirming it has finished any running script and
        returned to command mode.

        Args:
            timeout: Maximum seconds to wait before giving up.

        Returns:
            True if the device is idle, False if timed out.
        """
        self._ensure_connected()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self._lock:
                old_timeout = self._serial.timeout
                try:
                    # Flush any residual data
                    self._serial.reset_input_buffer()
                    self._rx.clear()
                    # Send version query — device only responds in
                    # command mode (idle), not during script execution
                    self._serial.write(b"t\n")
                    self._serial.flush()
                    self._serial.timeout = 1.0
                    response = self._serial.readline()
                    if response and response.strip():
                        # Drain any remaining response lines
                        self._serial.timeout = 0.1
                        while self._serial.readline():
                            pass
                        logger.debug("Device idle confirmed.")
                        return True
                except serial.SerialException:
                    pass
                finally:
                    # Always restore the original timeout, even if a
                    # SerialException fired mid-probe (else the port is
                    # left at 1.0/0.1s and later reads end prematurely).
                    self._serial.timeout = old_timeout
            time.sleep(0.1)
        logger.warning("Timed out waiting for device idle.")
        return False

    def _read_until_prompt(self) -> str:
        """Read lines from the device until an empty line or timeout.

        Returns:
            All response text concatenated.
        """
        lines: list[str] = []
        while True:
            raw = self._serial.readline()
            if not raw:
                break  # Timeout
            decoded = raw.decode("ascii", errors="replace").rstrip("\r\n")
            if decoded == "*":
                break  # Response-complete marker
            if not decoded and lines:
                break  # Empty line signals end of response
            if decoded:
                lines.append(decoded)
        return "\n".join(lines)

    def __enter__(self) -> "PicoConnection":
        """Context manager entry — connect if port is set."""
        if self.port and not self.is_connected:
            self.connect()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        """Context manager exit — disconnect."""
        self.disconnect()

    def __repr__(self) -> str:
        state = "connected" if self.is_connected else "disconnected"
        return f"PicoConnection(port={self.port!r}, {state})"
