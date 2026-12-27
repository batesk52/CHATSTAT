"""Live pyqtgraph plot widget with per-channel curves.

Provides a ``PlotWidget`` subclass that renders real-time
electrochemical measurement data with technique-aware axis labels
and a 16-color palette for distinguishing MUX channels.

Typical usage from the main window::

    plot = LivePlotWidget()
    plot.set_technique("cv")
    engine.data_point_ready.connect(plot.on_data_point)
    engine.measurement_finished.connect(plot.on_measurement_finished)
"""

from __future__ import annotations

import logging
import time
from typing import Optional

import numpy as np
import pyqtgraph as pg
from PyQt6.QtCore import QTimer, pyqtSlot

from src.data.models import DataPoint

logger = logging.getLogger(__name__)

# -----------------------------------------------------------------------
# 16-color palette (visually distinct, suitable for dark background)
# -----------------------------------------------------------------------

CHANNEL_COLORS: list[str] = [
    "#1f77b4",  # CH1  - muted blue
    "#ff7f0e",  # CH2  - orange
    "#2ca02c",  # CH3  - green
    "#d62728",  # CH4  - red
    "#9467bd",  # CH5  - purple
    "#8c564b",  # CH6  - brown
    "#e377c2",  # CH7  - pink
    "#7f7f7f",  # CH8  - grey
    "#bcbd22",  # CH9  - olive
    "#17becf",  # CH10 - cyan
    "#aec7e8",  # CH11 - light blue
    "#ffbb78",  # CH12 - light orange
    "#98df8a",  # CH13 - light green
    "#ff9896",  # CH14 - light red
    "#c5b0d5",  # CH15 - light purple
    "#c49c94",  # CH16 - light brown
]

# -----------------------------------------------------------------------
# 16-symbol palette for EIS per-channel markers
# -----------------------------------------------------------------------

CHANNEL_SYMBOLS: list[str] = [
    "o", "s", "d", "t", "+", "x", "star", "p",
    "h", "t1", "t2", "t3", "o", "s", "d", "t",
]

# -----------------------------------------------------------------------
# EIS technique identifiers (single source of truth)
# -----------------------------------------------------------------------

EIS_TECHNIQUES: frozenset[str] = frozenset({"eis", "geis"})

# -----------------------------------------------------------------------
# Technique axis presets
# -----------------------------------------------------------------------

# Maps technique name to (x_label, y_label, x_unit, y_unit, x_var, y_var).
# x_var and y_var are the variable names in DataPoint.variables to plot.
_TECHNIQUE_AXES: dict[str, tuple[str, str, str, str, str, str]] = {
    # Voltammetric: I vs E
    "cv": ("Potential", "Current", "V", "A", "set_potential", "current"),
    "lsv": ("Potential", "Current", "V", "A", "set_potential", "current"),
    "dpv": ("Potential", "Current", "V", "A", "set_potential", "current"),
    "swv": ("Potential", "Current", "V", "A", "set_potential", "current"),
    "npv": ("Potential", "Current", "V", "A", "set_potential", "current"),
    "acv": ("Potential", "Current", "V", "A", "set_potential", "current"),
    "fcv": ("Potential", "Current", "V", "A", "set_potential", "current"),
    "lsp": ("Potential", "Current", "V", "A", "set_potential", "current"),
    "pad": ("Potential", "Current", "V", "A", "set_potential", "current"),
    # Amperometric: I vs t
    "ca": ("Time", "Current", "s", "A", "time", "current"),
    "fca": ("Time", "Current", "s", "A", "time", "current"),
    "ca_alt_mux": (
        "Time", "Current", "s", "A", "time", "current",
    ),
    # Potentiometric: E vs t
    "cp": (
        "Time", "Potential", "s", "V", "time", "potential",
    ),
    "ocp": (
        "Time", "Potential", "s", "V", "time", "potential",
    ),
    # Impedance: -Z'' vs Z' (Nyquist)
    "eis": (
        "Z' (real)", "-Z'' (imag)", "\u03a9", "\u03a9",
        "zreal", "zimag",
    ),
    "geis": (
        "Z' (real)", "-Z'' (imag)", "\u03a9", "\u03a9",
        "zreal", "zimag",
    ),
}

# Default axis config for unknown techniques
_DEFAULT_AXES = ("X", "Y", "", "", "", "")

# -----------------------------------------------------------------------
# Redraw budget
# -----------------------------------------------------------------------

# A redraw runs on the GUI thread and holds the interpreter while it does,
# so the engine thread cannot read the serial port in that time. The live
# plot therefore redraws at most ~30 times a second, and no sooner after a
# redraw than REDRAW_PAUSE_FACTOR times what that redraw cost: a slow
# screen gets fewer frames, never a starved reader.
MIN_REDRAW_INTERVAL_MS = 33
MAX_REDRAW_INTERVAL_MS = 2000
REDRAW_PAUSE_FACTOR = 4.0

# Points a curve starts with room for; the room doubles when it is used up.
_INITIAL_CAPACITY = 1024


class _CurveBuffer:
    """Growing X/Y arrays of one channel.

    Appending is constant time and ``arrays()`` returns views, so a
    redraw never converts the whole curve again.
    """

    __slots__ = ("x", "y", "size", "x_increasing")

    def __init__(self) -> None:
        self.x = np.empty(_INITIAL_CAPACITY)
        self.y = np.empty(_INITIAL_CAPACITY)
        self.size = 0
        # True while every X is at or after the one before it.
        self.x_increasing = True

    def append(self, x: float, y: float) -> None:
        n = self.size
        if n == len(self.x):
            self.x = np.concatenate([self.x, np.empty(n)])
            self.y = np.concatenate([self.y, np.empty(n)])
        if n and x < self.x[n - 1]:
            self.x_increasing = False
        self.x[n] = x
        self.y[n] = y
        self.size = n + 1

    def arrays(self) -> tuple[np.ndarray, np.ndarray]:
        return self.x[: self.size], self.y[: self.size]


class _LiveCurve(pg.PlotDataItem):
    """A curve whose auto-range follows all of its data.

    pyqtgraph takes the bounds for auto-range from what the curve last
    drew. Drawn reduced (see ``_set_reduced_drawing``), that is not the
    data: the reduced points sit at the middle of their pixel column, so
    the bounds move a little with every repaint, the view follows, the
    curve is reduced again for the new view and repainted, and one data
    update costs several full repaints. Bounds taken from the data do not
    depend on the view, so the range settles at once.
    """

    def dataBounds(self, ax, frac=1.0, orthoRange=None):  # noqa: N802,N803
        """Return the range of the data along ``ax`` (0 = X, 1 = Y)."""
        reduced = self.opts.get("autoDownsample") or self.opts.get("clipToView")
        rect = self.dataRect() if reduced else None
        if rect is None or frac < 1.0 or orthoRange is not None:
            return super().dataBounds(ax, frac, orthoRange)
        if ax == 0:
            return (rect.left(), rect.right())
        return (rect.top(), rect.bottom())


class LivePlotWidget(pg.PlotWidget):
    """Real-time plot widget with per-channel curves.

    Subclasses ``pyqtgraph.PlotWidget`` to provide:

    * A 16-color palette for per-channel curve identification
    * Technique-aware axis labels (I vs E, I vs t, Nyquist, etc.)
    * ``add_point()`` for streaming real-time data from the engine
    * ``on_data_point()`` slot for direct signal connection
    * Auto-range that defers to manual zoom/pan when the user
      interacts with the plot

    Attributes:
        technique: Current technique identifier (lowercase).
        x_var: Name of the DataPoint variable mapped to the X axis.
        y_var: Name of the DataPoint variable mapped to the Y axis.
    """

    def __init__(self, parent=None) -> None:
        super().__init__(parent=parent, background="w")

        self.technique: str = ""
        self.x_var: str = ""
        self.y_var: str = ""

        # Per-channel data buffers: channel (1-indexed) -> X/Y arrays
        self._buffers: dict[int, _CurveBuffer] = {}
        # True while curves are drawn clipped to the view and reduced to
        # one low/high pair per pixel column (time axes only).
        self._reduced_drawing: bool = False

        # Per-channel curve items
        self._curves: dict[int, pg.PlotDataItem] = {}

        # Auto-range management
        self._auto_range_enabled: bool = True
        self._user_interacted: bool = False

        # Throttled rendering: add_point() only appends + marks the channel
        # dirty; the redraw happens on this timer, which runs only while
        # there is something to draw (an idle plot tab costs nothing). The
        # wait before the next redraw follows what the last one cost (see
        # _schedule_next_redraw). A trailing flush keeps the final point
        # visible.
        self._dirty_channels: set[int] = set()
        self._render_timer = QTimer(self)
        self._render_timer.setInterval(MIN_REDRAW_INTERVAL_MS)
        self._render_timer.timeout.connect(self._flush_dirty)
        # Cost of the last redraw: handing the data to the curves, and
        # the repaint that followed.
        self._flush_cost_s: float = 0.0
        self._awaiting_paint: bool = False
        self.last_redraw_cost_s: float = 0.0

        # Configure plot appearance
        self._setup_plot()

        # Detect user zoom/pan to disable auto-range
        self.getPlotItem().getViewBox().sigRangeChangedManually.connect(
            self._on_manual_range_change
        )

    # ---- Setup -----------------------------------------------------------

    def _setup_plot(self) -> None:
        """Configure initial plot appearance."""
        plot_item = self.getPlotItem()
        plot_item.showGrid(x=True, y=True, alpha=0.3)
        plot_item.setLabel("bottom", "X")
        plot_item.setLabel("left", "Y")

        # Add a legend for channel identification
        self._legend = plot_item.addLegend(
            offset=(10, 10), labelTextSize="9pt"
        )

    # ---- Properties --------------------------------------------------------

    @property
    def _is_eis(self) -> bool:
        """Return True if the current technique is EIS or GEIS."""
        return self.technique in EIS_TECHNIQUES

    # ---- Public API ------------------------------------------------------

    def set_technique(self, technique: str) -> None:
        """Configure axis labels and variable mappings for a technique.

        Updates the X/Y axis labels and records which ``DataPoint``
        variable names to extract for plotting.

        Args:
            technique: Lowercase technique identifier (e.g., 'cv',
                'eis', 'ca').
        """
        self.technique = technique.lower()
        axes = _TECHNIQUE_AXES.get(self.technique, _DEFAULT_AXES)
        x_label, y_label, x_unit, y_unit, self.x_var, self.y_var = axes

        plot_item = self.getPlotItem()
        plot_item.setLabel(
            "bottom", x_label, units=x_unit if x_unit else None
        )
        plot_item.setLabel(
            "left", y_label, units=y_unit if y_unit else None
        )
        self._set_reduced_drawing(self.x_var == "time")
        logger.debug(
            "Plot configured for %s: %s vs %s",
            technique,
            x_label,
            y_label,
        )

    def set_axes(self, x_label: str, y_label: str) -> None:
        """Manually set axis labels.

        Args:
            x_label: Label for the X (bottom) axis.
            y_label: Label for the Y (left) axis.
        """
        plot_item = self.getPlotItem()
        plot_item.setLabel("bottom", x_label)
        plot_item.setLabel("left", y_label)

    def add_point(self, channel: int, x: float, y: float) -> None:
        """Append a data point to the specified channel's curve.

        Creates the curve on first use for the channel. Updates the
        plot in place for efficient real-time rendering.

        Args:
            channel: 1-indexed MUX channel number (1-16).
            x: X-axis value.
            y: Y-axis value.
        """
        # Initialise channel data and curve if needed
        if channel not in self._curves:
            self._init_channel(channel)

        self._buffers[channel].append(x, y)

        # Defer the actual redraw to the throttled timer (see __init__).
        self._dirty_channels.add(channel)
        if not self._render_timer.isActive():
            self._render_timer.start()

    def point_counts(self) -> dict[int, int]:
        """Return how many points each channel's curve holds.

        Counts every point added since the plot was cleared, drawn yet
        or not.
        """
        return {ch: buffer.size for ch, buffer in self._buffers.items()}

    def _flush_dirty(self) -> None:
        """Redraw any channels that gained points since the last tick.

        Called by the render timer and directly on completion so the
        final point is never left unrendered.
        """
        if not self._dirty_channels:
            # Nothing new: stop ticking until the next point arrives.
            self._render_timer.stop()
            return
        started = time.perf_counter()
        for channel in self._dirty_channels:
            curve = self._curves.get(channel)
            buffer = self._buffers.get(channel)
            if curve is None or buffer is None:
                continue
            if self._reduced_drawing and not buffer.x_increasing:
                # Clipping and reduction need X in increasing order.
                self._set_reduced_drawing(False)
            curve.setData(*buffer.arrays())
        self._dirty_channels.clear()

        # Auto-range if the user hasn't manually zoomed/panned
        if self._auto_range_enabled and not self._user_interacted:
            self.getPlotItem().enableAutoRange()

        # Bring the view range up to date now. Left to the paint event,
        # the range change asks for a second full repaint after the
        # first (two repaints for every data update).
        self.scene().prepareForPaint()

        self._flush_cost_s = time.perf_counter() - started
        self._awaiting_paint = True
        # A hidden plot gets no paint event, so schedule on what is
        # known now; paintEvent() schedules again with the full cost.
        self._schedule_next_redraw(self._flush_cost_s)

    def _schedule_next_redraw(self, cost_s: float) -> None:
        """Start the wait for the next redraw from the last one's cost.

        The wait is ``REDRAW_PAUSE_FACTOR`` times the cost, within
        ``MIN_REDRAW_INTERVAL_MS`` and ``MAX_REDRAW_INTERVAL_MS``. It
        starts now, when the redraw has ended, so the plot takes at most
        one part in ``REDRAW_PAUSE_FACTOR + 1`` of the GUI thread however
        slow a redraw is.
        """
        self.last_redraw_cost_s = cost_s
        wait_ms = int(cost_s * 1000.0 * REDRAW_PAUSE_FACTOR)
        wait_ms = max(MIN_REDRAW_INTERVAL_MS, min(MAX_REDRAW_INTERVAL_MS, wait_ms))
        self._render_timer.start(wait_ms)

    def _set_reduced_drawing(self, enabled: bool) -> None:
        """Draw long time series as what the screen can show, or in full.

        A time axis only grows along a curve, so pyqtgraph can draw just
        the part in view, as one low/high pair per pixel column. The
        painter then gets a few thousand points however long the run is
        (a 300 s read at 0.005 s is 60,000), and zooming in still shows
        every point. Not for CV/FCV: there X is the swept potential,
        forward and back, and clipping to the view renders a wedge.

        Set on the plot item, not on a curve: the plot item copies its
        own setting onto every curve that is added to it.
        """
        plot_item = self.getPlotItem()
        if enabled:
            plot_item.setDownsampling(ds=True, auto=True, mode="peak")
        else:
            plot_item.setDownsampling(ds=False, auto=False)
        plot_item.setClipToView(enabled)
        self._reduced_drawing = enabled

    def paintEvent(self, ev) -> None:  # noqa: N802 - Qt method name
        """Repaint, and time it when it follows a data update."""
        started = time.perf_counter()
        super().paintEvent(ev)
        if self._awaiting_paint:
            self._awaiting_paint = False
            self._schedule_next_redraw(
                self._flush_cost_s + time.perf_counter() - started
            )

    def clear_plot(self) -> None:
        """Clear all curves and data, resetting for a new measurement.

        Removes all channel curves from the plot, clears data buffers,
        and resets auto-range behaviour.
        """
        for curve in self._curves.values():
            self.removeItem(curve)
        self._curves.clear()
        self._buffers.clear()
        self._dirty_channels.clear()
        self._render_timer.stop()
        self._awaiting_paint = False
        self._user_interacted = False
        self._auto_range_enabled = True

        # Clear and re-add legend
        if self._legend is not None:
            self._legend.clear()

        logger.debug("Plot cleared.")

    def reset(self) -> None:
        """Full reset: clear data and reset technique/axes.

        Clears all data and resets axis labels to defaults.
        """
        self.clear_plot()
        self.technique = ""
        self.x_var = ""
        self.y_var = ""
        self._set_reduced_drawing(False)
        plot_item = self.getPlotItem()
        plot_item.setLabel("bottom", "X")
        plot_item.setLabel("left", "Y")

    def enable_auto_range(self) -> None:
        """Re-enable auto-range after manual zoom/pan."""
        self._user_interacted = False
        self._auto_range_enabled = True
        self.getPlotItem().enableAutoRange()

    # ---- Slots for engine signals ----------------------------------------

    @pyqtSlot(object)
    def on_data_point(self, data_point: DataPoint) -> None:
        """Handle a ``data_point_ready`` signal from the engine.

        Extracts the X and Y values from the ``DataPoint`` based on
        the current technique's variable mapping and calls
        ``add_point()``.

        Args:
            data_point: The decoded data point from the engine.
        """
        channel = data_point.channel

        # Extract x and y values from the data point
        x = self._extract_x(data_point)
        y = self._extract_y(data_point)

        if x is not None and y is not None:
            self.add_point(channel, x, y)

    @pyqtSlot()
    def on_measurement_finished(self) -> None:
        """Handle measurement completion.

        Re-enables auto-range so the full dataset is visible.
        """
        # Render any points still pending from the throttle timer so the
        # finished plot shows every collected point.
        self._flush_dirty()
        self.enable_auto_range()
        logger.debug("Measurement finished — auto-range restored.")

    # ---- Internal --------------------------------------------------------

    def _init_channel(self, channel: int) -> None:
        """Create a curve and data buffers for a new channel.

        Args:
            channel: 1-indexed channel number.
        """
        color_idx = (channel - 1) % len(CHANNEL_COLORS)
        color = CHANNEL_COLORS[color_idx]
        pen = pg.mkPen(color=color, width=2)

        plot_kwargs: dict = {
            "pen": pen,
            "name": f"CH{channel}",
        }
        if self._is_eis:
            sym_idx = (channel - 1) % len(CHANNEL_SYMBOLS)
            plot_kwargs["symbol"] = CHANNEL_SYMBOLS[sym_idx]
            plot_kwargs["symbolSize"] = 8
            plot_kwargs["symbolBrush"] = pg.mkBrush(color)
            plot_kwargs["symbolPen"] = pg.mkPen(color)

        if self._reduced_drawing:
            # One low/high pair per pixel column (the default is five).
            plot_kwargs["autoDownsampleFactor"] = 1.0

        curve = _LiveCurve([], [], **plot_kwargs)
        self.getPlotItem().addItem(curve)
        self._curves[channel] = curve
        self._buffers[channel] = _CurveBuffer()
        logger.debug(
            "Initialised curve for CH%d (color: %s)",
            channel,
            color,
        )

    def _extract_x(self, dp: DataPoint) -> Optional[float]:
        """Extract the X-axis value from a data point.

        For time-based techniques, uses the data point timestamp.
        For potential-based, uses set_potential. For EIS, uses
        the impedance real component.

        Args:
            dp: The data point to extract from.

        Returns:
            The X value, or ``None`` if unavailable.
        """
        if self.x_var == "time":
            # Prefer the variable dict value, fall back to timestamp
            val = dp.variables.get("time")
            if val is not None:
                return val
            return dp.timestamp
        if self.x_var:
            return dp.variables.get(self.x_var)
        # Fallback: use timestamp
        return dp.timestamp

    def _extract_y(self, dp: DataPoint) -> Optional[float]:
        """Extract the Y-axis value from a data point.

        For EIS/GEIS Nyquist plots, the imaginary impedance is
        negated to follow the standard -Z'' convention.

        Args:
            dp: The data point to extract from.

        Returns:
            The Y value, or ``None`` if unavailable.
        """
        if self.y_var:
            val = dp.variables.get(self.y_var)
            if val is None:
                return None
            # Negate Z'' for standard Nyquist convention (-Z'' vs Z')
            if self.y_var == "zimag":
                return -val
            return val
        return None

    def _on_manual_range_change(self) -> None:
        """Disable auto-range when the user manually zooms or pans."""
        self._user_interacted = True
