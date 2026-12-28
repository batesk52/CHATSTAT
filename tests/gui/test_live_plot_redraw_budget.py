"""The live plot costs the same to redraw however long the run is.

A redraw runs on the GUI thread and holds the interpreter, so the engine
thread reads nothing from the serial port while it lasts. Drawing every
point of a growing curve 30 times a second made that time grow with the
run, until a fast chronoamperometry read fell behind the instrument.

These tests pin down what keeps the cost flat: a time series reaches the
painter as what the screen can show, the wait before the next redraw
follows what the last one cost, and a data update is painted once.
"""

from __future__ import annotations

import os
import sys
import time

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

PyQt6 = pytest.importorskip("PyQt6")

import pyqtgraph as pg  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from src.gui.plot_widget import LivePlotWidget  # noqa: E402

_CHANNEL = 5
_T_INTERVAL = 0.005
# A 300 s read at 0.005 s.
_LONG_RUN = 60_000


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication(sys.argv)
    yield app


@pytest.fixture
def plot(qapp):
    widget = LivePlotWidget()
    widget.resize(1100, 650)
    widget.show()
    qapp.processEvents()
    yield widget
    widget.close()
    widget.deleteLater()
    qapp.processEvents()


def _redraw(qapp, widget: LivePlotWidget) -> None:
    """One data update, the way the timer does it, and its repaint."""
    widget._flush_dirty()  # noqa: SLF001
    for _ in range(3):
        qapp.processEvents()


def _sent_to_painter(widget: LivePlotWidget) -> tuple[np.ndarray, np.ndarray]:
    """The X and Y arrays the curve of the test channel last painted."""
    item = widget._curves[_CHANNEL].curve  # noqa: SLF001
    return np.asarray(item.xData), np.asarray(item.yData)


def _add_time_series(widget: LivePlotWidget, count: int, spike_at=None) -> None:
    for i in range(count):
        y = 1e-7 + 1e-9 * np.sin(i / 50.0)
        if i == spike_at:
            y = 5e-7
        widget.add_point(_CHANNEL, i * _T_INTERVAL, y)


def test_a_long_time_series_reaches_the_painter_reduced(qapp, plot) -> None:
    plot.set_technique("ca")
    _add_time_series(plot, _LONG_RUN, spike_at=30_001)

    _redraw(qapp, plot)

    x, y = _sent_to_painter(plot)
    width_px = plot.getPlotItem().getViewBox().width()
    # A low and a high per pixel column, not 60,000 points.
    assert 0 < len(x) <= 4 * width_px
    # ... that still span the whole run (300 s is 0.3 s per pixel column).
    assert x[0] == pytest.approx(0.0, abs=0.5)
    assert x[-1] == pytest.approx((_LONG_RUN - 1) * _T_INTERVAL, abs=0.5)
    # A spike of one sample is still on the screen.
    assert y.max() == 5e-7


def test_zooming_in_shows_every_point_in_view(qapp, plot) -> None:
    plot.set_technique("ca")
    _add_time_series(plot, _LONG_RUN)
    _redraw(qapp, plot)

    plot._on_manual_range_change()  # noqa: SLF001 - as a mouse zoom does
    plot.getPlotItem().setXRange(100.0, 100.5, padding=0)
    _redraw(qapp, plot)
    plot.add_point(_CHANNEL, _LONG_RUN * _T_INTERVAL, 1e-7)
    _redraw(qapp, plot)

    x, _ = _sent_to_painter(plot)
    in_view = x[(x >= 100.0) & (x <= 100.5)]
    # 0.5 s at 0.005 s: the 101 samples from index 20,000 to 20,100.
    assert len(in_view) == 101
    assert np.allclose(np.diff(in_view), _T_INTERVAL)
    assert len(x) < 1000


def test_a_voltammogram_is_drawn_in_full(qapp, plot) -> None:
    plot.set_technique("cv")
    up = np.linspace(-0.2, 0.6, 2000)
    sweep = np.concatenate([up, up[::-1]])
    for potential in sweep:
        plot.add_point(_CHANNEL, float(potential), float(potential) * 1e-6)

    _redraw(qapp, plot)

    x, _ = _sent_to_painter(plot)
    # X runs forward and back: clipping to the view would cut a wedge out.
    assert len(x) == 4000
    assert np.array_equal(x, sweep)


def test_time_that_runs_backwards_is_drawn_in_full(qapp, plot) -> None:
    plot.set_technique("ca")
    xs = [i * 0.1 for i in range(3000)] + [i * 0.1 for i in range(3000)]
    for x in xs:
        plot.add_point(_CHANNEL, x, 1e-7)

    _redraw(qapp, plot)

    x, _ = _sent_to_painter(plot)
    assert len(x) == 6000
    assert np.array_equal(x, np.array(xs))


def test_a_new_technique_gets_its_own_drawing_mode(qapp, plot) -> None:
    plot.set_technique("ca")
    _add_time_series(plot, 20_000)
    _redraw(qapp, plot)
    assert len(_sent_to_painter(plot)[0]) < 20_000

    plot.clear_plot()
    plot.set_technique("cv")
    for i in range(20_000):
        plot.add_point(_CHANNEL, np.sin(i / 3000.0), 1e-6)
    _redraw(qapp, plot)

    assert len(_sent_to_painter(plot)[0]) == 20_000


@pytest.mark.parametrize(
    ("cost_s", "wait_ms"),
    [
        (0.001, 33),    # a cheap redraw: about 30 a second, as before
        (0.050, 200),   # four times what the redraw cost
        (0.150, 600),
        (10.0, 2000),   # never slower than one redraw in two seconds
    ],
)
def test_the_wait_is_four_times_the_cost_of_the_last_redraw(
    plot, cost_s, wait_ms
) -> None:
    plot._schedule_next_redraw(cost_s)  # noqa: SLF001

    assert plot._render_timer.interval() == wait_ms  # noqa: SLF001
    assert plot._render_timer.isActive()  # noqa: SLF001
    assert plot.last_redraw_cost_s == cost_s


def test_the_time_the_repaint_takes_counts_as_cost(qapp, plot, monkeypatch) -> None:
    painted = pg.PlotCurveItem.paint

    def slow_paint(self, painter, option, widget):
        time.sleep(0.060)
        painted(self, painter, option, widget)

    plot.set_technique("ca")
    _add_time_series(plot, 500)
    monkeypatch.setattr(pg.PlotCurveItem, "paint", slow_paint)

    _redraw(qapp, plot)

    assert plot.last_redraw_cost_s >= 0.060
    assert plot._render_timer.interval() >= 240  # noqa: SLF001


@pytest.mark.parametrize(
    ("already_drawn", "per_update"),
    [(2000, 200), (30_000, 160), (58_000, 200)],
)
def test_a_data_update_is_painted_once(
    qapp, plot, monkeypatch, already_drawn, per_update
) -> None:
    painted = pg.PlotCurveItem.paint
    paints = []

    def counting_paint(self, painter, option, widget):
        paints.append(1)
        painted(self, painter, option, widget)

    plot.set_technique("ca")
    _add_time_series(plot, already_drawn)
    _redraw(qapp, plot)
    monkeypatch.setattr(pg.PlotCurveItem, "paint", counting_paint)

    updates = 10
    n = already_drawn
    for _ in range(updates):
        # Each update moves the end of the time axis, so the view changes.
        for _ in range(per_update):
            plot.add_point(_CHANNEL, n * _T_INTERVAL, 1e-7 + 1e-9 * (n % 7))
            n += 1
        _redraw(qapp, plot)

    # Two things used to add repaints. Left to the paint event, the new
    # axis range asked for a second full repaint (two paints for every
    # update). And a view that follows the reduced curve moves again
    # after a repaint of it (three paints for two updates on a long run).
    assert updates <= len(paints) <= updates + 1


def test_the_view_follows_the_data_not_the_reduced_curve(qapp, plot) -> None:
    plot.set_technique("ca")
    _add_time_series(plot, _LONG_RUN, spike_at=59_999)

    _redraw(qapp, plot)

    last_x = (_LONG_RUN - 1) * _T_INTERVAL
    curve = plot._curves[_CHANNEL]  # noqa: SLF001
    # The reduced curve starts and ends half a pixel column inside the
    # data, and leaves out the samples after the last full column ...
    drawn_low, drawn_high = curve.curve.dataBounds(0)
    assert drawn_low > 0.0 and drawn_high < last_x
    assert curve.curve.dataBounds(1)[1] < 5e-7
    # ... but the bounds the view is given are those of the data.
    assert curve.dataBounds(0) == (0.0, last_x)
    assert curve.dataBounds(1)[1] == 5e-7
    (x_low, x_high), (_, y_high) = plot.getPlotItem().getViewBox().viewRange()
    assert x_low <= 0.0 and x_high >= last_x
    assert y_high >= 5e-7


def test_point_counts_are_per_channel_and_include_undrawn_points(plot) -> None:
    plot.set_technique("ca")
    assert plot.point_counts() == {}

    for i in range(1500):  # more than the arrays start with room for
        plot.add_point(3, i * _T_INTERVAL, 1e-7)
    plot.add_point(7, 0.0, 2e-7)

    assert plot.point_counts() == {3: 1500, 7: 1}
    plot.clear_plot()
    assert plot.point_counts() == {}


def test_a_plot_with_nothing_new_does_not_tick(qapp, plot) -> None:
    timer = plot._render_timer  # noqa: SLF001
    assert not timer.isActive()

    plot.set_technique("ca")
    plot.add_point(_CHANNEL, 0.0, 1e-7)
    assert timer.isActive()

    plot._flush_dirty()  # noqa: SLF001 - draws the point, waits for more
    assert timer.isActive()
    plot._flush_dirty()  # noqa: SLF001 - nothing came
    assert not timer.isActive()

    plot.add_point(_CHANNEL, 0.005, 1e-7)
    assert timer.isActive()
    plot.clear_plot()
    assert not timer.isActive()


def test_the_finished_run_shows_its_last_point(qapp, plot) -> None:
    plot.set_technique("ca")
    _add_time_series(plot, 1000)
    _redraw(qapp, plot)
    plot.add_point(_CHANNEL, 1000 * _T_INTERVAL, 3e-7)

    plot.on_measurement_finished()
    for _ in range(3):
        qapp.processEvents()

    x, y = _sent_to_painter(plot)
    assert x[-1] == pytest.approx(1000 * _T_INTERVAL)
    assert y[-1] == 3e-7

