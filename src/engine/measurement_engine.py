"""Background measurement thread for the EmStat Pico MUX16.

Orchestrates electrochemical measurements in a QThread, keeping all
serial I/O off the GUI thread.  The engine builds a MethodSCRIPT from
the requested technique, parameters, and MUX channels, sends it to the
device, then reads the streaming response line-by-line, decoding data
packets in real time.  Decoded data points are emitted as Qt signals
for live plotting, and buffered into a MeasurementResult for post-run
export.

Abort, halt, and resume commands are forwarded to the device via the
thread-safe PicoConnection write methods and can be called from any
thread (typically the GUI thread).

Typical usage from the GUI layer::

    engine = MeasurementEngine()
    engine.data_point_ready.connect(plot_widget.on_data_point)
    engine.measurement_finished.connect(on_done)
    engine.start_measurement(connection, config)
"""

from __future__ import annotations

import logging
import os
import time
from datetime import datetime
from typing import Optional

from PyQt6.QtCore import QThread, pyqtSignal

from src.comms.protocol import (
    STATUS_TIMING_NOT_MET,
    LoopMarker,
    PacketParser,
    ParsedPacket,
)
from src.comms.serial_connection import (
    MEASUREMENT_TIMEOUT,
    PicoConnection,
    PicoConnectionError,
)
from src.data.incremental_writer import IncrementalCSVWriter
from src.data.models import (
    DataPoint,
    MeasurementResult,
    TechniqueConfig,
    visit_metadata,
)
from src.techniques.cv_sampling import TurnDetector
from src.techniques.scripts import (
    SAMPLES_PER_POINT_KEY,
    generate,
    sample_interval,
    validate_samples_per_point,
)

logger = logging.getLogger(__name__)

# Response line prefixes that signal the end of a measurement
_END_MARKERS = frozenset({"*", "+"})

# Device error line prefix (MethodSCRIPT errors start with '!')
_ERROR_PREFIX = "!"

# Empty-line sentinel returned when the device has nothing more to send
_EMPTY_LINE = ""

# Short read timeout used to confirm end-of-measurement once the device
# has stopped sending data. The full MEASUREMENT_TIMEOUT is only needed
# while waiting for the next data packet (slow EIS/CA inter-packet gaps);
# once a read comes back empty the device is almost certainly done, so the
# confirmation reads fail fast instead of each blocking MEASUREMENT_TIMEOUT.
# This is what stops the "save?" prompt from lagging minutes (or never
# firing) when a clean '+' END_MEAS marker isn't received.
_EMPTY_CONFIRM_TIMEOUT = 2.0  # seconds

# CA: a longer wait than this between two lines is a computer or an
# instrument that stood still, not a reader that needs this long for a line.
# The receive buffer holds more seconds of samples than this (2240 lines, 4 s
# at 500 a second), so the lines that waited, read at once, take it off again.
_LONGEST_SLOW_LINE_S = 1.0

# EIS/GEIS sweep one frequency per packet, and the device holds the serial
# line silent for the entire duration of each point. That per-point time
# climbs steeply as frequency falls — bench captures show ~1.4 s at 25 Hz,
# ~5 s at 10 Hz, ~22 s at 5 Hz, roughly quadrupling every half-decade, which
# puts a single point near 1 Hz well over 100 s. So the "expecting data"
# read timeout is scaled to the lowest swept frequency (freq_end) instead of
# the flat MEASUREMENT_TIMEOUT; otherwise a slow low-frequency point reads
# empty mid-sweep, gets mistaken for end-of-measurement, and truncates a
# multi-channel run after the first channel's sweep.
_EIS_FAST_BAND_MIN_HZ = 2.0   # at/above this every point is < ~25 s (120 s
                              # is ample) — kept identical to legacy behaviour
_EIS_POINT_S_PER_HZ = 350.0   # silent-wait budget for one point at 1 Hz
                              # (~2x the ~150 s a 1 Hz point actually takes)
_EIS_READ_TIMEOUT_MAX = 900.0  # ceiling so a stalled device still ends in
                               # <=15 min rather than hanging indefinitely


def _eis_data_read_timeout(freq_end: float) -> float:
    """Per-read timeout (seconds) for an EIS/GEIS sweep ending at ``freq_end``.

    A single EIS point keeps the serial line silent for its whole duration,
    which grows sharply at low frequency (~22 s at 5 Hz, >100 s near 1 Hz).
    The read timeout must exceed the slowest point or the engine reads empty
    mid-sweep, mistakes it for the end of the measurement, and stops before
    later channels run.

    At or above :data:`_EIS_FAST_BAND_MIN_HZ` every point finishes well inside
    :data:`MEASUREMENT_TIMEOUT`, so the flat timeout is returned unchanged
    (preserving legacy behaviour for the common high-frequency range). Below
    it, the timeout scales inversely with ``freq_end`` and is clamped to
    ``[MEASUREMENT_TIMEOUT, _EIS_READ_TIMEOUT_MAX]``.

    Args:
        freq_end: Lowest swept frequency in Hz (``params['freq_end']``).

    Returns:
        Read timeout in seconds.
    """
    if freq_end >= _EIS_FAST_BAND_MIN_HZ:
        return MEASUREMENT_TIMEOUT
    # Guard against a zero/negative freq_end from a malformed config so the
    # division can't blow up; clamping below caps the result regardless.
    safe_freq = max(freq_end, 1e-3)
    scaled = _EIS_POINT_S_PER_HZ / safe_freq
    return min(_EIS_READ_TIMEOUT_MAX, max(MEASUREMENT_TIMEOUT, scaled))


# One sample waiting to be averaged into a stored point:
# (time, values, overload, range index, status bits).
_Sample = tuple[float, dict[str, float], bool, Optional[int], Optional[int]]


def _averaged_point(
    samples: list[_Sample], channel: int, timestamp: float
) -> DataPoint:
    """Combine several samples into the one data point that is stored.

    Used for a multiplexed channel visit (``ca_alt_mux`` with
    ``samples_per_visit`` above 1) and for a CA point with
    ``samples_per_point``.

    * Every variable is the mean of its values. A sample that lacks a
      variable (a damaged line) is left out of that variable's mean.
    * ``overload`` is true if any sample was overloaded, although the mean
      itself may lie inside the range.
    * ``current_range`` and ``current_status`` come from
      :func:`src.data.models.visit_metadata`: the range index when every
      sample was measured on the same range and None otherwise (None also
      when the instrument sent none); the status bits of all samples
      combined with a bitwise or, None when no sample carried any. A late
      ("timing not met") or overloaded sample therefore stays visible on
      the stored point.

    Args:
        samples: The samples, in the order they arrived; not empty.
        channel: 1-indexed channel of the point.
        timestamp: Time of the point in seconds. The caller decides it:
            the mean arrival time for a channel visit, a counted time for
            a CA point.
    """
    names = list(samples[0][1])
    for entry in samples[1:]:
        for name in entry[1]:
            if name not in names:
                names.append(name)
    means: dict[str, float] = {}
    for name in names:
        present = [entry[1][name] for entry in samples if name in entry[1]]
        means[name] = sum(present) / len(present)
    point_range, point_status = visit_metadata(
        [entry[3] for entry in samples],
        [entry[4] for entry in samples],
    )
    return DataPoint(
        timestamp=timestamp,
        channel=channel,
        variables=means,
        overload=any(entry[2] for entry in samples),
        current_range=point_range,
        current_status=point_status,
    )


class MeasurementEngine(QThread):
    """Background QThread that executes electrochemical measurements.

    Accepts a ``PicoConnection``, a ``TechniqueConfig``, and runs the
    full measurement lifecycle: script generation, transmission, real-
    time response parsing, and result buffering.  Data flows to the GUI
    exclusively through Qt signals.

    Signals:
        data_point_ready(DataPoint): Emitted for every stored data point:
            one per decoded packet, or one per averaged group of packets
            (a ``ca_alt_mux`` channel visit, a CA or CV block of
            ``samples_per_point``).  Connect to a plot widget for live
            updates.
        measurement_started(str): Emitted once the script is sent to
            the device.  Payload is the technique name.
        measurement_finished(MeasurementResult): Emitted on normal
            completion with the full buffered result.
        measurement_error(str): Emitted when a fatal error occurs
            (serial disconnect, device error code, script error).
        channel_changed(int): Emitted when the MUX switches to a new
            channel (1-indexed).

    Attributes:
        result: The ``MeasurementResult`` being built during the run.
            Only valid after ``measurement_finished`` is emitted.
    """

    # ---- Qt signals (class-level) ----------------------------------------
    data_point_ready = pyqtSignal(object)  # DataPoint
    measurement_started = pyqtSignal(str)  # technique name
    measurement_finished = pyqtSignal(object)  # MeasurementResult
    measurement_error = pyqtSignal(str)  # error message
    channel_changed = pyqtSignal(int)  # 1-indexed channel
    auto_save_completed = pyqtSignal(str)  # output dir path

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._connection: Optional[PicoConnection] = None
        self._config: Optional[TechniqueConfig] = None
        self._abort_requested: bool = False
        self._halted: bool = False
        # How often resume() was called. The read loop compares it with
        # the number it last saw, to learn that a pause has ended.
        self._resume_count: int = 0
        self.result: Optional[MeasurementResult] = None
        self._writer: Optional[IncrementalCSVWriter] = None
        self._last_flush_index: int = 0

    # ---- Public API (called from GUI thread) -----------------------------

    def start_measurement(
        self,
        connection: PicoConnection,
        config: TechniqueConfig,
    ) -> None:
        """Configure and launch the measurement thread.

        This must be called from the GUI thread.  It stores the
        connection and config, then calls ``QThread.start()`` which
        invokes ``run()`` in the background thread.

        Args:
            connection: An already-connected ``PicoConnection``.
            config: Technique configuration (technique name, parameters,
                and channel list).

        Raises:
            RuntimeError: If the engine is already running.
        """
        if self.isRunning():
            raise RuntimeError(
                "MeasurementEngine is already running. "
                "Abort or wait for completion before starting again."
            )
        self._connection = connection
        self._config = config
        self._abort_requested = False
        self._halted = False
        self.result = None
        self.start()

    def abort(self) -> None:
        """Request measurement abort.

        Sends the 'Z' command to the device via the thread-safe
        ``PicoConnection.abort()`` method.  The run loop will detect
        the abort flag and exit cleanly.

        Safe to call from any thread (typically the GUI thread).
        """
        self._abort_requested = True
        if self._connection is not None and self._connection.is_connected:
            try:
                self._connection.abort()
                logger.info("Abort requested by user.")
            except PicoConnectionError as exc:
                logger.warning("Error sending abort: %s", exc)

    def halt(self) -> None:
        """Pause the running measurement.

        Sends the 'h' command.  The device pauses data output until
        ``resume()`` is called.

        Safe to call from any thread.
        """
        self._halted = True
        if self._connection is not None and self._connection.is_connected:
            try:
                self._connection.halt()
                logger.info("Halt requested by user.")
            except PicoConnectionError as exc:
                logger.warning("Error sending halt: %s", exc)

    def resume(self) -> None:
        """Resume a halted measurement.

        Sends the 'H' command.

        Safe to call from any thread.
        """
        self._halted = False
        self._resume_count += 1
        if self._connection is not None and self._connection.is_connected:
            try:
                self._connection.resume()
                logger.info("Resume requested by user.")
            except PicoConnectionError as exc:
                logger.warning("Error sending resume: %s", exc)

    # ---- QThread entry point (runs in background thread) -----------------

    def run(self) -> None:
        """Execute the measurement lifecycle.

        This method is invoked by ``QThread.start()`` and runs entirely
        in the background thread.  It should **never** be called
        directly.

        Lifecycle:
            1. Validate inputs
            2. Generate MethodSCRIPT
            3. Send script to device
            4. Read response lines in a loop, parsing data packets
            5. Emit signals for each data point and loop markers
            6. On completion or error, emit the appropriate signal
        """
        try:
            self._run_measurement()
        except PicoConnectionError as exc:
            self._ensure_cell_off()
            self._close_auto_save_after_error()
            msg = f"Serial communication error: {exc}"
            logger.error(msg)
            self.measurement_error.emit(msg)
        except Exception as exc:
            self._ensure_cell_off()
            self._close_auto_save_after_error()
            msg = f"Unexpected error: {exc}"
            logger.error(msg, exc_info=True)
            self.measurement_error.emit(msg)
        except BaseException:
            # Cover control-flow exceptions (KeyboardInterrupt/SystemExit)
            # so the cell is de-energized even on an abnormal thread exit;
            # re-raise — we must not swallow these.
            self._ensure_cell_off()
            raise

    # ---- Internal implementation -----------------------------------------

    def _run_measurement(self) -> None:
        """Core measurement loop (runs in background thread)."""
        connection = self._connection
        config = self._config

        # -- Validate inputs -----------------------------------------------
        if connection is None or not connection.is_connected:
            self.measurement_error.emit(
                "No active connection. Connect to the device first."
            )
            return

        if config is None:
            self.measurement_error.emit(
                "No technique configuration provided."
            )
            return

        if not config.channels:
            self.measurement_error.emit(
                "No channels selected. Select at least one channel."
            )
            return

        # Validate channel numbers (1-16)
        for ch in config.channels:
            if not isinstance(ch, int) or ch < 1 or ch > 16:
                self.measurement_error.emit(
                    f"Invalid channel number: {ch}. "
                    "Channels must be integers between 1 and 16."
                )
                return

        technique = config.technique
        params = config.params
        channels = config.channels
        # config.re_ce_channels is populated by TechniqueConfig.__post_init__
        # from electrode_config_mode; legacy callers without the attribute
        # fall back to None so generate() uses the historical default.
        re_ce_channels = getattr(config, "re_ce_channels", None) or None

        # -- Generate MethodSCRIPT -----------------------------------------
        # generate() may stash technique metadata (e.g. ``_n_rounds`` for
        # ca_alt_mux) into the params dict it receives. Pass a copy so the
        # caller's config.params (shared with the GUI) is never mutated and
        # the metadata never leaks into saved CSV/.pssession params; read
        # the metadata back from the copy below.
        gen_params = dict(params)
        try:
            script_lines = generate(
                technique, gen_params, channels,
                re_ce_channels=re_ce_channels,
            )
        except Exception as exc:
            self.measurement_error.emit(
                f"Script generation failed: {exc}"
            )
            return

        logger.info(
            "Generated %d-line MethodSCRIPT for %s on channels %s.",
            len(script_lines),
            technique,
            channels,
        )

        # -- Initialise result buffer --------------------------------------
        self.result = MeasurementResult(
            technique=technique,
            start_time=datetime.now(),
            device_info={
                "firmware": connection.firmware_version or "",
                "serial": connection.serial_number or "",
            },
            params=dict(params),
            channels=list(channels),
            re_ce_channels=list(re_ce_channels)
            if re_ce_channels is not None
            else [],
            electrode_config_mode=getattr(
                config, "electrode_config_mode", "external"
            ),
            # 0 for every channel, so a file says "none" when none was.
            samples_left_out=(
                dict.fromkeys(channels, 0)
                if SAMPLES_PER_POINT_KEY in params
                else {}
            ),
        )

        # -- Initialise auto-save writer if enabled -------------------------
        self._writer = None
        self._last_flush_index = 0
        script_save_path: Optional[str] = None
        if (
            config.auto_save is not None
            and config.auto_save.enabled
            and config.auto_save.output_dir
        ):
            self._writer = IncrementalCSVWriter()
            auto_dir = self._writer.start(
                technique=technique,
                params=params,
                device_info=self.result.device_info,
                channels=channels,
                output_dir=config.auto_save.output_dir,
                exact_dir=config.auto_save.exact_dir,
                electrode_config_mode=getattr(
                    config, "electrode_config_mode", ""
                ),
                re_ce_channels=getattr(config, "re_ce_channels", None),
                samples_left_out=self.result.samples_left_out,
                samples_late=self.result.samples_late,
            )
            logger.info("Auto-save enabled: %s", auto_dir)
            script_save_path = os.path.join(auto_dir, "_script.mscr")

        # -- Run measurement (single or continuous) -------------------------
        continuous = config.continuous
        t_run = float(params.get("t_run", 0.0))
        measurement_start_time = time.monotonic()
        parser = PacketParser()
        n_scans = int(params.get("n_scans", 1))
        # CA with samples_per_point = N: the script gives the instrument
        # the interval t_interval / N, so N samples arrive for every point
        # that is stored, and the mean of each N is stored. None when the
        # key is absent: every sample is then stored as it comes, and none
        # of the averaging below runs. generate() has checked the value.
        samples_per_point = validate_samples_per_point(technique, params)
        # In a CV the small potential step does the same (cv_sampling), and
        # a block never spans a turn of the sweep.
        sweep = TurnDetector()
        # CA only: the interval the script gives the instrument. Sample
        # times are counted in it (see the packet branch below). Every
        # other technique keeps the time a line arrived.
        counts_time = technique == "ca"
        sample_dt = sample_interval(technique, params) if counts_time else 0.0
        # CA: the time of each channel's last sample, on the clock that runs.
        last_counted: dict[int, float] = {}
        round_num = 0

        while not self._abort_requested:
            # -- Send script to device ------------------------------------
            # Persist the script only on the first round so we don't
            # overwrite the diagnostic copy during continuous runs.
            try:
                connection.send_script(
                    script_lines,
                    save_to=script_save_path if round_num == 0 else None,
                )
            except (PicoConnectionError, ValueError) as exc:
                self._close_auto_save_after_error()
                self.measurement_error.emit(
                    f"Failed to send script: {exc}"
                )
                return

            if round_num == 0:
                self.measurement_started.emit(technique)
                logger.info("Measurement started: %s", technique)

            # -- Track channels for this round ----------------------------
            current_channel_idx = 0
            current_channel = channels[current_channel_idx]
            self.channel_changed.emit(current_channel)
            channel_start_time = time.monotonic()
            parser.reset()  # reset loop_depth between rounds
            # Diagnostic: log the first raw packet for each channel so
            # the CH1-8-all-zero pattern can be distinguished between
            # device-side zero vs missing packet vs decode artefact.
            logged_first_packet: set[int] = set()

            scan_counter = 0
            loops_this_round = 0
            # Per-marker DEBUG log shows the device's exact marker
            # sequence — invaluable for script-flow debugging. Bump
            # root logger to DEBUG to capture.
            packets_since_marker = 0
            markers_seen: list[str] = []
            # ca_alt_mux uses a self-looping script: total loops =
            # n_rounds * n_channels, all in a single script run.
            # n_rounds is computed once by generate() and read back from
            # the gen_params copy (keeps config.params unmutated).
            if technique == "ca_alt_mux":
                n_rounds = int(gen_params["_n_rounds"])
                loops_expected = n_rounds * len(channels)
            else:
                loops_expected = n_scans * len(channels)
            # Per-channel-visit averaging buffer. When ca_alt_mux runs
            # with samples_per_visit > 1, the device emits N packets per
            # channel between channel switches; we buffer them and emit a
            # single averaged DataPoint on END_LOOP. Acts as a built-in
            # box-car anti-alias filter for stirrer-modulated noise.
            samples_per_visit = max(
                1, int(params.get("samples_per_visit", 1))
            )
            # Each entry: (time, values, overload, range index, status bits).
            # Also holds the samples of a block (samples_per_point); a
            # new round starts with an empty one.
            avg_buffer: list[_Sample] = []
            # CA: the time the first sample of the channel's run arrived,
            # and how many samples of that run have come. Both start
            # again with every channel and every round.
            run_t0: Optional[float] = None
            samples_counted = 0
            resumes_seen = self._resume_count
            # CA: how far the reader is behind the instrument (seconds),
            # and its largest possible value from the run's first late
            # sample on (None before that).
            reader_behind = 0.0
            most_behind: Optional[float] = None
            last_arrival = 0.0
            consecutive_empty = 0
            # Per-read timeout while expecting data. For EIS/GEIS this is
            # scaled to the lowest swept frequency, because the device stays
            # silent for the full (and at low frequency, long) duration of
            # each point; a flat 120 s timeout reads empty mid-sweep on a
            # ~1 Hz point and truncates multi-channel runs after channel 1.
            # Fast-cadence techniques (CA, CV, SWV, …) keep the flat timeout —
            # their packets arrive sub-second.
            if technique in ("eis", "geis"):
                data_read_timeout = _eis_data_read_timeout(
                    float(params.get("freq_end", 0.1))
                )
            else:
                data_read_timeout = MEASUREMENT_TIMEOUT
            read_timeout = data_read_timeout
            # Once the device has stayed silent for a whole data-read timeout
            # (already sized to outlast the slowest expected point), it is
            # almost certainly finished, so confirm end-of-measurement with
            # short reads instead of blocking another full timeout each. This
            # keeps the "save?" prompt snappy when a clean '+' is missed.
            confirm_timeout = _EMPTY_CONFIRM_TIMEOUT

            # -- Read one round of responses ------------------------------
            while not self._abort_requested:
                try:
                    line = connection.read_response(timeout=read_timeout)
                except PicoConnectionError as exc:
                    if samples_per_point is not None:
                        self._drop_unfinished_block(
                            avg_buffer, samples_per_point, current_channel
                        )
                    self._ensure_cell_off()
                    self._close_auto_save_after_error()
                    self.measurement_error.emit(
                        f"Serial read error: {exc}"
                    )
                    return

                if line == _EMPTY_LINE:
                    consecutive_empty += 1
                    if consecutive_empty >= 3:
                        # Completed via the idle fallback rather than a
                        # clean '+' END_MEAS marker. Record what the device
                        # actually sent so a dropped/absent terminator can
                        # be confirmed on hardware (firmware variance or RX
                        # buffer loss on long runs are the usual causes).
                        if LoopMarker.END_MEAS.name not in markers_seen:
                            logger.warning(
                                "Ended without '+' END_MEAS marker — used "
                                "idle fallback after %d points. Markers "
                                "seen this round: %s",
                                self.result.num_points,
                                markers_seen[-12:],
                            )
                        break
                    # Device has gone quiet — almost certainly finished but
                    # without a clean '+' marker. Confirm with short reads
                    # instead of blocking the full MEASUREMENT_TIMEOUT each
                    # (no-op for EIS/GEIS, which keep the full timeout).
                    read_timeout = confirm_timeout
                    continue
                # Real data resumed: restore the long (per-technique) timeout
                # for the next (possibly slow) inter-packet gap.
                consecutive_empty = 0
                read_timeout = data_read_timeout

                if line.startswith(_ERROR_PREFIX):
                    error_msg = f"Device error: {line}"
                    logger.error(error_msg)
                    if samples_per_point is not None:
                        self._drop_unfinished_block(
                            avg_buffer, samples_per_point, current_channel
                        )
                    self._ensure_cell_off()
                    self._close_auto_save_after_error()
                    self.measurement_error.emit(error_msg)
                    return

                result = parser.parse_line(line)

                if result is None:
                    logger.debug("Skipping unrecognised line: %r", line)
                    continue

                if isinstance(result, ParsedPacket):
                    packets_since_marker += 1
                    # Use global time for continuous or self-looping
                    # techniques (ca_alt_mux); per-channel for others
                    if continuous or technique == "ca_alt_mux":
                        elapsed = time.monotonic() - measurement_start_time
                    else:
                        elapsed = time.monotonic() - channel_start_time
                    if counts_time:
                        # CA: the time of a sample is counted, not taken
                        # from the arrival of its line. Lines come in
                        # bursts at fast rates, so arrival times give a
                        # wrong time axis and a wrong charge. Sample k
                        # (from 0) of this channel's run is at
                        # t0 + k * sample_dt, where t0 is the time the
                        # first one arrived.
                        arrived = elapsed
                        late = bool(
                            (result.current_status or 0)
                            & STATUS_TIMING_NOT_MET
                        )
                        resumed = self._resume_count != resumes_seen
                        if resumed and samples_per_point is not None:
                            # Samples from both sides of a pause do not
                            # go into one mean.
                            self._drop_unfinished_block(
                                avg_buffer, samples_per_point, current_channel
                            )
                        if run_t0 is None or resumed:
                            # Halt and Resume: the count of time starts
                            # again at this sample, so the pause shows,
                            # but never before the next sample's turn
                            # (the first sample may have arrived late).
                            # The same holds for a channel's next round.
                            resumes_seen = self._resume_count
                            run_t0 = arrived
                            if current_channel in last_counted:
                                run_t0 = max(
                                    arrived,
                                    last_counted[current_channel] + sample_dt,
                                )
                            samples_counted = 0
                            reader_behind, most_behind = 0.0, None
                        else:
                            waited = min(
                                arrived - last_arrival, _LONGEST_SLOW_LINE_S
                            )
                            behind = max(
                                0.0, reader_behind + waited - sample_dt
                            )
                            if late:
                                # "Timing not met": the instrument took
                                # this sample after its turn, so the count
                                # starts again here too, at the time it
                                # arrived. That is too late by as much as
                                # the reader was already behind, so this
                                # is taken off.
                                if most_behind is None:
                                    most_behind = reader_behind
                                run_t0 = max(
                                    arrived - reader_behind,
                                    run_t0 + samples_counted * sample_dt,
                                )
                                samples_counted = 0
                                # A long wait before a late sample can be
                                # the instrument's, a short one shows that
                                # the reader catches up.
                                reader_behind = min(reader_behind, behind)
                            elif most_behind is None:
                                reader_behind = behind
                            else:
                                # From the first late sample on the
                                # reader's delay is no longer known, only
                                # that it can shrink: never more than then.
                                reader_behind = min(behind, most_behind)
                        last_arrival = arrived
                        elapsed = run_t0 + samples_counted * sample_dt
                        samples_counted += 1
                        last_counted[current_channel] = elapsed
                        if late:
                            counts = self.result.samples_late
                            counts[current_channel] = (
                                counts.get(current_channel, 0) + 1
                            )
                    elif samples_per_point is not None:
                        # CV: a point holds samples of one sweep direction
                        # and of one side of a pause.
                        resumed = self._resume_count != resumes_seen
                        resumes_seen = self._resume_count
                        if (
                            sweep.turned(result.values.get("set_potential"))
                            or resumed
                        ):
                            self._drop_unfinished_block(
                                avg_buffer, samples_per_point, current_channel
                            )
                        if (
                            result.current_status or 0
                        ) & STATUS_TIMING_NOT_MET:
                            counts = self.result.samples_late
                            counts[current_channel] = (
                                counts.get(current_channel, 0) + 1
                            )
                    if current_channel not in logged_first_packet:
                        logged_first_packet.add(current_channel)
                        logger.debug(
                            "First packet CH%02d raw=%r decoded=%s",
                            current_channel,
                            line,
                            dict(result.values),
                        )
                    values = dict(result.values)
                    # Carry the device's hard-overload flag (current railed
                    # the pinned range) onto the point so the agent summary
                    # can detect an under-ranged run. EIS more often signals
                    # under-ranging via NaN/negative-Z values than this bit,
                    # but when the bit is set it is authoritative.
                    overload = result.has_overload
                    # The range the current was measured on and its
                    # status bits, exactly as the instrument sent them,
                    # so the saved files show a range switch.
                    current_range = result.current_range
                    current_status = result.current_status
                    # ca_alt_mux with samples_per_visit > 1: buffer the
                    # N packets per visit and emit a single averaged
                    # DataPoint on END_LOOP. CA and CV with
                    # samples_per_point: emit one for every N packets.
                    # Otherwise emit immediately.
                    if (
                        technique == "ca_alt_mux"
                        and samples_per_visit > 1
                    ):
                        avg_buffer.append(
                            (
                                elapsed,
                                values,
                                overload,
                                current_range,
                                current_status,
                            )
                        )
                    elif samples_per_point is not None:
                        # One stored point for every N samples, at the time
                        # of the block's last sample. In CA that is a
                        # counted time, so stored points are exactly
                        # t_interval apart; in a CV it is the arrival.
                        avg_buffer.append(
                            (
                                elapsed,
                                values,
                                overload,
                                current_range,
                                current_status,
                            )
                        )
                        if len(avg_buffer) >= samples_per_point:
                            data_point = _averaged_point(
                                avg_buffer, current_channel, elapsed
                            )
                            self.result.add_point(data_point)
                            self.data_point_ready.emit(data_point)
                            avg_buffer.clear()
                    else:
                        data_point = DataPoint(
                            timestamp=elapsed,
                            channel=current_channel,
                            variables=values,
                            overload=overload,
                            current_range=current_range,
                            current_status=current_status,
                        )
                        self.result.add_point(data_point)
                        self.data_point_ready.emit(data_point)

                elif isinstance(result, LoopMarker):
                    # Per-marker DEBUG log shows the device's exact marker
                    # sequence — invaluable for diagnosing multi-channel
                    # script bugs. Bump root logger to DEBUG to capture.
                    marker_name = result.name
                    markers_seen.append(marker_name)
                    logger.debug(
                        "MARKER %-9s (#%d total, +%d packets since last, "
                        "engine thinks CH%02d)",
                        marker_name,
                        len(markers_seen),
                        packets_since_marker,
                        current_channel,
                    )
                    packets_since_marker = 0

                    if result == LoopMarker.SUB_BEGIN:
                        pass  # compact loop marker, ignore

                    elif result == LoopMarker.END_LOOP:
                        # CA: the channel's run is over; the next channel
                        # counts from its own first sample.
                        run_t0 = None
                        samples_counted = 0
                        sweep = TurnDetector()
                        if samples_per_point is not None:
                            # Samples that do not fill a block are
                            # dropped, never stored as a short one.
                            self._drop_unfinished_block(
                                avg_buffer, samples_per_point, current_channel
                            )
                        elif avg_buffer:
                            # Flush per-visit averaging buffer (ca_alt_mux
                            # with samples_per_visit > 1). One averaged
                            # DataPoint per channel visit, at the mean
                            # arrival time of its samples.
                            ts_mean = sum(
                                entry[0] for entry in avg_buffer
                            ) / len(avg_buffer)
                            data_point = _averaged_point(
                                avg_buffer, current_channel, ts_mean
                            )
                            self.result.add_point(data_point)
                            self.data_point_ready.emit(data_point)
                            avg_buffer.clear()
                        scan_counter += 1
                        loops_this_round += 1
                        self._flush_auto_save()
                        # Per-cycle progress log. Skipped for ca_alt_mux
                        # because that technique can run thousands of
                        # rounds × n_channels markers — the log would
                        # drown out everything else.
                        if technique != "ca_alt_mux":
                            logger.info(
                                "Channel %d cycle %d complete",
                                current_channel,
                                scan_counter,
                            )
                        if scan_counter >= n_scans:
                            scan_counter = 0
                            if current_channel_idx + 1 < len(channels):
                                current_channel_idx += 1
                            else:
                                # Wrap to first channel (for self-
                                # looping scripts like ca_alt_mux)
                                current_channel_idx = 0
                            current_channel = channels[
                                current_channel_idx
                            ]
                            if not continuous:
                                channel_start_time = time.monotonic()
                                last_counted.clear()
                            self.channel_changed.emit(
                                current_channel
                            )
                        # Device emits END_MEAS ('+') after on_finished:
                        # runs — that's the authoritative terminator.
                        # We previously broke on a counted-marker check
                        # (loops_this_round >= loops_expected) but that
                        # is fragile when scripts use device-side loops
                        # whose marker count doesn't match Python-side
                        # n_scans (e.g., wrapped CV with n_scans > 1).
                        # The count below is a 4x-headroom safety net
                        # for the case where '+' never arrives — much
                        # higher than the natural count to avoid early
                        # termination when an extra '*' slips through.
                        if loops_this_round >= loops_expected * 4 + 8:
                            logger.warning(
                                "Safety-net break after %d markers "
                                "(expected %d) — device did not emit "
                                "END_MEAS.",
                                loops_this_round,
                                loops_expected,
                            )
                            break

                    elif result == LoopMarker.END_MEAS:
                        logger.info(
                            "End-of-measurement marker received."
                        )
                        break

                    elif result == LoopMarker.BEGIN:
                        pass

            # The round ended inside a block (an abort, a cut-off run,
            # an instrument that sent no end-of-loop marker): the samples
            # that do not fill the block are dropped.
            if samples_per_point is not None:
                self._drop_unfinished_block(
                    avg_buffer, samples_per_point, current_channel
                )

            round_num += 1
            logger.info(
                "Round %d complete: %d points total.",
                round_num,
                self.result.num_points,
            )

            # Single-run mode: exit after one round
            if not continuous:
                break

            # Continuous mode: stop after t_run elapsed
            elapsed = time.monotonic() - measurement_start_time
            if t_run > 0 and elapsed >= t_run:
                logger.info(
                    "t_run reached (%.1fs). Stopping.", t_run
                )
                break

            # Pause between rounds — send_script() handles buffer
            # clearing and device readiness internally
            time.sleep(0.5)

        # -- Cleanup -------------------------------------------------------
        self._flush_auto_save()
        self._finish_writer()

        if self._abort_requested:
            logger.info("Measurement aborted by user.")
            self.measurement_error.emit("Measurement aborted by user.")
        else:
            logger.info(
                "Measurement complete: %d data points collected.",
                self.result.num_points,
            )
            self.measurement_finished.emit(self.result)

    def _ensure_cell_off(self) -> None:
        """Best-effort: stop any running device script after an abnormal
        exit so the cell is not left energized.

        The script's ``on_finished: cell_off`` only runs on *normal*
        completion; on a read error, a device error line, or an unexpected
        exception the script is still executing with the cell driven onto
        the electrode. Sending an abort (``Z``) halts that script. Safe to
        call from the engine thread; swallows errors since we are already
        on a failure path. Not called on normal completion (where
        ``cell_off`` runs) or on user abort (where ``abort()`` already
        sent ``Z``).
        """
        conn = self._connection
        if conn is None or not conn.is_connected:
            return
        try:
            conn.abort()
            logger.info("Sent abort to de-energize cell after error.")
        except Exception as exc:  # noqa: BLE001 - best-effort cleanup
            logger.warning(
                "Best-effort cell-off after error failed: %s", exc
            )

    def _close_auto_save_after_error(self) -> None:
        """Save the points read so far and close the auto-save files.

        For a run that ends in an error, after the cell is off. Normally a
        channel's points are written when its run ends. A failure here is
        logged only: the run's own error is the one to report.
        """
        for step in (self._flush_auto_save, self._finish_writer):
            try:
                step()
            except Exception as exc:  # noqa: BLE001 - best effort
                logger.warning("Auto-save after an error failed: %s", exc)

    def _drop_unfinished_block(
        self, samples: list[_Sample], block_size: int, channel: int
    ) -> None:
        """Drop the samples of a block that was not filled, and count them.

        A run with ``samples_per_point`` stores a point only for a full
        block. What is left when a channel's run or a round ends (a run
        that was aborted or cut off), when the run was halted and resumed,
        or when the sweep of a CV turns, is never stored as a short block:
        its mean would cover another stretch of time than every other
        point. The number goes into
        ``result.samples_left_out``, from where the window, the saved files
        and the agent's result take it.

        Args:
            samples: The buffer of waiting samples; emptied here.
            block_size: Samples in a full block (``samples_per_point``).
            channel: 1-indexed channel the samples belong to.
        """
        if not samples:
            return
        logger.info(
            "Channel %d: dropped %d sample(s) that did not fill a block "
            "of %d (samples_per_point).",
            channel,
            len(samples),
            block_size,
        )
        left_out = self.result.samples_left_out
        left_out[channel] = left_out.get(channel, 0) + len(samples)
        samples.clear()

    def _flush_auto_save(self) -> None:
        """Flush new data points to the incremental writer."""
        if self._writer is None or self.result is None:
            return
        new_points = self.result.data_points[
            self._last_flush_index :
        ]
        if new_points:
            # Moved on first: rows of a write that failed half-way must not
            # be written again when the run's files are closed.
            self._last_flush_index = len(self.result.data_points)
            count = self._writer.flush_points(new_points)
            logger.debug(
                "Auto-saved %d points at loop boundary.", count
            )

    def _finish_writer(self) -> None:
        """Close the incremental writer and emit completion signal."""
        if self._writer is not None and self._writer.is_active:
            paths = self._writer.finish()
            if paths:
                self.auto_save_completed.emit(
                    self._writer.output_dir
                )
            self._writer = None
