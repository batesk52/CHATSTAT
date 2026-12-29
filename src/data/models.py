"""Data models for measurements and configuration.

Provides dataclasses for technique configuration, individual data points,
full measurement results with metadata, and per-channel filtered views.
These models form the data layer shared between the engine, GUI, and
export modules.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Optional

from src.techniques.scripts import (
    ACQUISITION_FRAC_KEY,
    SAMPLES_PER_POINT_KEY,
    validate_acquisition_frac,
    validate_range_mode,
    validate_samples_per_point,
)

#: A MethodSCRIPT current-range token: integer mantissa plus an optional
#: SI prefix (``100n``, ``2u``, ``1m``). The value is pasted verbatim into
#: ``set_cr`` / ``set_range`` / ``set_autoranging`` lines, so anything else
#: (whitespace, a line break, a second command) must be refused here, the
#: single construction point for every run - GUI, presets, sequences and
#: the agent's tools alike (audit 2026-10-08).
_CR_TOKEN_RE = re.compile(r"^[0-9]+[pnum]?$")


# ---------------------------------------------------------------------------
# Electrode configuration constants
# ---------------------------------------------------------------------------

# Default RE/CE position for the "external" wiring mode: the external
# reference and counter electrodes are wired into MUX RE/CE position 15
# so the user-facing CH1–CH14 stay free for working electrodes.
EXTERNAL_RE_CE_CHANNEL = 15

# Default RE/CE position for the "on-board" wiring mode: the on-board
# RE/CE shorting is routed via MUX RE/CE position 16.
ON_BOARD_RE_CE_CHANNEL = 16

# When the working electrodes do not all share position 15 or 16 (the
# "manual" label), both WE and RE/CE must stay within CH1-CH14, because
# CH15 and CH16 are reserved as the shared RE/CE positions.
MODE_C_MAX_CHANNEL = 14

# Allowed electrode-config labels (lower-case canonical form). The person
# never picks one: a setup is a per-WE RE/CE table and the label is
# derived from it (see ``wiring_mode_for``). The label is kept because the
# validation rules and the exported provenance use it.
ELECTRODE_CONFIG_MODES = ("external", "on_board", "manual")


def wiring_mode_for(re_ce_channels: list[int]) -> str:
    """Return the internal wiring label of a per-WE RE/CE table.

    Every RE/CE at position 15 is ``"external"``, every one at 16 is
    ``"on_board"``, anything else is ``"manual"``. These are exactly the
    tables the three labels used to produce, so a table and its label
    always agree and the label never has to be chosen by hand.

    Args:
        re_ce_channels: One RE/CE position per working electrode.

    Returns:
        One of ``ELECTRODE_CONFIG_MODES``.
    """
    positions = set(re_ce_channels)
    if positions == {EXTERNAL_RE_CE_CHANNEL}:
        return "external"
    if positions == {ON_BOARD_RE_CE_CHANNEL}:
        return "on_board"
    return "manual"


def default_re_ce_channel(electrode_config_mode: str) -> int:
    """Return the RE/CE channel implied by an electrode-config mode.

    Used as a fallback by exporters when an explicit per-channel
    ``re_ce_channels`` list is unavailable (e.g. legacy/directly
    constructed results). Mirrors ``TechniqueConfig.__post_init__`` so
    exported provenance stays consistent with the wiring the mode
    implies, instead of the historical hardcoded ``1``.

    Note: ``manual`` mode has no single mode-implied RE/CE position (it
    is per-channel), so it falls through to the external default (15).
    A manual result should always carry an explicit ``re_ce_channels``
    list, so this fallback is only a last resort for malformed/legacy
    inputs and is not expected on the normal engine path.

    Args:
        electrode_config_mode: One of ``ELECTRODE_CONFIG_MODES``.

    Returns:
        The RE/CE MUX channel for that mode (on_board -> 16, otherwise
        -> 15).
    """
    if electrode_config_mode == "on_board":
        return ON_BOARD_RE_CE_CHANNEL
    return EXTERNAL_RE_CE_CHANNEL


@dataclass
class AutoSaveConfig:
    """Configuration for incremental auto-save during measurement.

    When enabled, CSV data is flushed to disk at each MUX loop
    boundary so that data is preserved even if the application
    crashes or the user aborts mid-experiment.

    Attributes:
        enabled: Whether auto-save is active.
        output_dir: Base directory for auto-saved files. A timestamped
            subdirectory is created automatically unless ``exact_dir``
            is set.
        exact_dir: When True, ``output_dir`` IS the run directory —
            no timestamped subdirectory is created. Used by the
            sequencer to give every step run (repeats included) its own
            collision-free ``stepNN_<technique>`` folder.
    """

    enabled: bool = False
    output_dir: str = ""
    exact_dir: bool = False


@dataclass
class TechniqueConfig:
    """Configuration for an electrochemical technique.

    Bundles the technique name, its parameters, the list of MUX
    channels to measure on, and the electrode-config wiring policy.

    Attributes:
        technique: Lowercase technique identifier (e.g., 'cv', 'dpv',
            'eis'). Must match a key in the technique script registry.
        params: Technique-specific parameter dictionary. Keys and
            expected types vary by technique (e.g., ``e_begin``,
            ``scan_rate``, ``freq_start``).
        channels: 1-indexed MUX channel numbers to include in the
            measurement (e.g., ``[1, 2, 5]``).
        auto_save: Optional auto-save configuration. When provided and
            enabled, measurement data is written incrementally to CSV.
        re_ce_channels: Optional parallel list of 1-indexed RE/CE
            positions, one per entry in ``channels``. When empty, the
            list is populated from ``electrode_config_mode`` in
            ``__post_init__``.
        electrode_config_mode: One of ``"external"`` (RE/CE on
            position 15), ``"on_board"`` (RE/CE on position 16), or
            ``"manual"`` (operator-supplied per-step RE/CE within
            CH1–CH14).
        mains_hz: The mains frequency an agent asked to cancel for this
            run (0: none), so the window's switch can show it. ``None``
            when it did not say. The run itself is set by ``params``.
    """

    technique: str
    params: dict[str, Any]
    channels: list[int]
    auto_save: Optional[AutoSaveConfig] = None
    continuous: bool = False
    re_ce_channels: list[int] = field(default_factory=list)
    electrode_config_mode: str = "external"
    mains_hz: Optional[int] = None

    def __post_init__(self) -> None:
        """Normalise technique + mode and populate / validate RE/CE.

        Mode-driven defaults:
            * ``external`` -> ``[EXTERNAL_RE_CE_CHANNEL] * N``
            * ``on_board`` -> ``[ON_BOARD_RE_CE_CHANNEL] * N``
            * ``manual``   -> caller must supply ``re_ce_channels``

        Raises:
            ValueError: If the mode is unknown, the RE/CE list length
                does not match channels, or channel ranges violate
                the mode's wiring rules.
        """
        self.technique = self.technique.lower()
        self.electrode_config_mode = self.electrode_config_mode.lower()

        cr = self.params.get("cr") if isinstance(self.params, dict) else None
        if cr is not None and (
            not isinstance(cr, str) or not _CR_TOKEN_RE.fullmatch(cr)
        ):
            raise ValueError(
                "cr must be a MethodSCRIPT current-range token such as "
                f"'100n', '2u' or '1m'; got {cr!r}"
            )

        # A wrong range_mode must be refused here, not run as autoranging.
        validate_range_mode(self.technique, self.params)

        # A wrong acquisition fraction is refused here too. A good one is
        # kept as the value the script will carry (six decimal places),
        # so the saved parameters match the script. The caller's dict is
        # left alone: the config gets its own copy when the value changes.
        frac = validate_acquisition_frac(self.technique, self.params)
        if frac is not None and self.params[ACQUISITION_FRAC_KEY] != frac:
            self.params = {**self.params, ACQUISITION_FRAC_KEY: frac}

        # The same for the number of samples averaged into one stored
        # point: refused here when it or its t_interval cannot be run, and
        # kept as an integer (50, not 50.0) so the saved parameters read
        # as the setting that was made.
        count = validate_samples_per_point(self.technique, self.params)
        if count is not None and not isinstance(
            self.params[SAMPLES_PER_POINT_KEY], int
        ):
            self.params = {**self.params, SAMPLES_PER_POINT_KEY: count}

        if self.electrode_config_mode not in ELECTRODE_CONFIG_MODES:
            raise ValueError(
                "electrode_config_mode must be one of "
                f"'external'/'on_board'/'manual', "
                f"got {self.electrode_config_mode!r}"
            )

        if not self.re_ce_channels:
            if self.electrode_config_mode == "external":
                self.re_ce_channels = [
                    EXTERNAL_RE_CE_CHANNEL
                ] * len(self.channels)
            elif self.electrode_config_mode == "on_board":
                self.re_ce_channels = [
                    ON_BOARD_RE_CE_CHANNEL
                ] * len(self.channels)
            else:  # manual
                raise ValueError(
                    "Per-electrode wiring ('manual') needs an explicit "
                    "re_ce_channels list; it cannot be empty"
                )

        if len(self.re_ce_channels) != len(self.channels):
            raise ValueError(
                "re_ce_channels length must match channels length "
                f"(got {len(self.re_ce_channels)} vs "
                f"{len(self.channels)})"
            )

        if self.electrode_config_mode in ("external", "on_board"):
            for ch in self.channels:
                if not isinstance(ch, int) or ch < 1 or ch > 16:
                    raise ValueError(
                        f"WE channel {ch!r} not allowed: when every "
                        "working electrode shares RE/CE position "
                        f"{default_re_ce_channel(self.electrode_config_mode)}, "
                        "WE must be an integer in range 1-16"
                    )
        else:  # manual
            for ch in self.channels:
                if (
                    not isinstance(ch, int)
                    or ch < 1
                    or ch > MODE_C_MAX_CHANNEL
                ):
                    raise ValueError(
                        f"WE channel {ch} not allowed when the working "
                        "electrodes do not all share RE/CE position 15 or "
                        f"16; must be in range 1-{MODE_C_MAX_CHANNEL} "
                        "(CH15 and CH16 are the shared RE/CE positions)"
                    )
            for ch in self.re_ce_channels:
                if (
                    not isinstance(ch, int)
                    or ch < 1
                    or ch > MODE_C_MAX_CHANNEL
                ):
                    raise ValueError(
                        f"RE/CE channel {ch} not allowed unless every "
                        "working electrode uses it; when the RE/CE "
                        "positions differ they must be in range "
                        f"1-{MODE_C_MAX_CHANNEL} (CH15 and CH16 are the "
                        "shared RE/CE positions)"
                    )


@dataclass
class DataPoint:
    """A single decoded measurement sample.

    Represents one data packet from the device, containing one or more
    named measurement values (potential, current, impedance, etc.).

    Attributes:
        timestamp: Time of acquisition in seconds relative to
            measurement start. ``None`` if not yet assigned. In CA it is
            counted in sample intervals from the first sample of the
            channel's run; in other techniques it is the time the point
            reached the computer.
        channel: 1-indexed MUX channel that produced this sample.
        variables: Mapping of variable names to float values
            (e.g., ``{'set_potential': 0.5, 'current': 1.2e-6}``).
        overload: True when the device flagged a hard current overload
            for this sample (the reading railed the pinned current
            range). Carried from the packet's status metadata so the
            agent layer can detect an under-ranged run and re-range.
            Defaults to False (no overload / status not reported).
        current_range: Index of the current range the instrument
            measured this sample's current on, as it sent it (for the
            EmStat Pico see ``src.comms.reading_metadata``). None when
            the instrument sent none, and for a point averaged from
            several samples (a multiplexed channel visit, or a CA point
            with ``samples_per_point``) that were not all on one range.
        current_status: Status bits the instrument sent with this
            sample's current (1 timing not met, 2 overload, 4 underload,
            8 overload warning; 0 OK). None when it sent none. For a
            point averaged from several samples, the bits of all of them
            combined.
    """

    timestamp: Optional[float]
    channel: int
    variables: dict[str, float] = field(default_factory=dict)
    overload: bool = False
    current_range: Optional[int] = None
    current_status: Optional[int] = None

    def get(self, name: str, default: float = 0.0) -> float:
        """Return the value of a named variable.

        Args:
            name: Variable name (e.g., 'current', 'set_potential').
            default: Value to return if the variable is not present.

        Returns:
            The float value, or *default* if not found.
        """
        return self.variables.get(name, default)


def visit_metadata(
    ranges: list[Optional[int]],
    statuses: list[Optional[int]],
) -> tuple[Optional[int], Optional[int]]:
    """Combine the metadata of the samples averaged into one data point.

    A multiplexed channel visit can average several samples into one
    point, and so can a CA point with ``samples_per_point``. One point can
    carry only one range, so a point whose samples were not all on the
    same range gets None: no single index would be true for it. The
    status bits of all samples are combined (bitwise or), so a flag on any
    sample, such as "timing not met" or an overload, stays visible on the
    stored point.

    Args:
        ranges: Range index of each sample (None where none was sent).
        statuses: Status bits of each sample (None where none was sent).

    Returns:
        ``(current_range, current_status)`` for the averaged point.
    """
    distinct = set(ranges)
    visit_range = distinct.pop() if len(distinct) == 1 else None
    known = [status for status in statuses if status is not None]
    visit_status: Optional[int] = None
    if known:
        visit_status = 0
        for status in known:
            visit_status |= status
    return visit_range, visit_status


@dataclass
class MeasurementResult:
    """Complete result of a measurement run.

    Collects all data points from a single measurement execution along
    with metadata describing the run.

    Attributes:
        data_points: Ordered list of all decoded data points.
        technique: Lowercase technique identifier used for this run.
        start_time: Wall-clock time when the measurement started.
        device_info: Optional dict with device metadata (e.g.,
            ``{'firmware': '...', 'serial': '...'}``).
        params: Copy of the technique parameters used.
        channels: List of channels that were measured.
        re_ce_channels: Parallel list of 1-indexed RE/CE positions, one
            per entry in ``channels``. Empty when the run was performed
            without explicit per-channel RE/CE addressing.
        electrode_config_mode: Wiring mode in effect for the run
            (``"external"`` / ``"on_board"`` / ``"manual"``). Defaults
            to ``"external"`` to match ``TechniqueConfig``.
        samples_left_out: For a CA or CV run with ``samples_per_point``:
            per channel, how many samples were measured but not stored
            because they did not fill a point (0 when none). A CV always
            has some, before each turn and at the end of a scan. Empty for
            every other run.
        samples_late: For a CA run, and a CV run with
            ``samples_per_point``: per channel, how many samples the
            instrument flagged "timing not met" (with ``samples_per_point``
            the fast samples, also those that are averaged away). Holds
            only channels that had one, so it is empty for a run that kept
            time and for every other technique.
    """

    data_points: list[DataPoint] = field(default_factory=list)
    technique: str = ""
    start_time: Optional[datetime] = None
    device_info: dict[str, str] = field(default_factory=dict)
    params: dict[str, Any] = field(default_factory=dict)
    channels: list[int] = field(default_factory=list)
    re_ce_channels: list[int] = field(default_factory=list)
    electrode_config_mode: str = "external"
    samples_left_out: dict[int, int] = field(default_factory=dict)
    samples_late: dict[int, int] = field(default_factory=dict)

    @property
    def left_out_note(self) -> str:
        """Return a sentence about samples left out, or ``""`` for none.

        Also ``""`` for a CV, which leaves some out in every run.
        """
        total = sum(self.samples_left_out.values())
        if not total or self.technique.lower() == "cv":
            return ""
        return (
            f"{total} sample(s) left out: they did not fill a point of "
            f"{self.params.get(SAMPLES_PER_POINT_KEY)} samples"
        )

    @property
    def late_note(self) -> str:
        """Return a sentence about late samples, or ``""`` for none."""
        total = sum(self.samples_late.values())
        if not total:
            return ""
        if self.technique.lower() == "cv":
            return (
                f"{total} sample(s) late: the instrument did not keep the "
                "interval, so points cover more time than planned and mains "
                "hum may not average out (try a larger bandwidth)"
            )
        return (
            f"{total} sample(s) late: the instrument did not keep the "
            "interval, and the times from the first one on are estimates"
        )

    def add_point(self, point: DataPoint) -> None:
        """Append a data point to the result.

        Args:
            point: The decoded data point to add.
        """
        self.data_points.append(point)

    def channel_data(self, channel: int) -> ChannelData:
        """Return a filtered view for a single channel.

        Args:
            channel: 1-indexed channel number.

        Returns:
            A ``ChannelData`` instance containing only the data points
            from the specified channel.
        """
        filtered = [
            dp for dp in self.data_points if dp.channel == channel
        ]
        return ChannelData(
            channel=channel,
            data_points=filtered,
            technique=self.technique,
            params=self.params,
        )

    @property
    def num_points(self) -> int:
        """Return the total number of data points."""
        return len(self.data_points)

    @property
    def measured_channels(self) -> list[int]:
        """Return sorted list of channels that have data points."""
        return sorted({dp.channel for dp in self.data_points})


@dataclass
class ChannelData:
    """Filtered view of measurement data for a single channel.

    Provides convenient access to the data points belonging to one
    MUX channel within a ``MeasurementResult``.

    Attributes:
        channel: 1-indexed channel number.
        data_points: Data points for this channel only.
        technique: Technique identifier.
        params: Technique parameters.
    """

    channel: int
    data_points: list[DataPoint] = field(default_factory=list)
    technique: str = ""
    params: dict[str, Any] = field(default_factory=dict)

    @property
    def num_points(self) -> int:
        """Return the number of data points for this channel."""
        return len(self.data_points)

    def values(self, name: str) -> list[float]:
        """Extract a list of values for a named variable.

        Args:
            name: Variable name (e.g., 'current').

        Returns:
            List of float values in acquisition order. Points that
            lack the variable are skipped.
        """
        return [
            dp.variables[name]
            for dp in self.data_points
            if name in dp.variables
        ]

    def timestamps(self) -> list[float]:
        """Return timestamps for all data points in this channel.

        Returns:
            List of timestamp floats. Points with ``None`` timestamps
            are excluded.
        """
        return [
            dp.timestamp
            for dp in self.data_points
            if dp.timestamp is not None
        ]
