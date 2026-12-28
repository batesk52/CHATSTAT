"""A fast chronoamperometry read is taken in at the speed it is measured.

One channel at ``t_interval`` 0.005 s sends 200 lines a second. On the
instrument such a read fell behind after about 15 s: 12,000 points (60 s)
took 442 s to arrive, and the data had gaps, because the full receive
buffer made flow control stop the instrument ("timing not met").

The run here goes through the real connection, the real engine thread and
the real live plot. Only the two ends are stand-ins:

* The serial port is ``FakePicoPort``: a simulated instrument that keeps
  its own clock, charges the reader what Windows charges for each driver
  call, and records what flow control did to it.
* Every repaint of the curve holds the interpreter for as long as a
  repaint did on a laptop screen (from saved runs: 80 ms plus 19 ms per
  1000 points handed to the painter). An offscreen repaint costs far less
  than a real one, so without this the test would also pass on code that
  falls behind on the bench.

The test that runs with the suite starts where a 300 s read is hardest,
its last 10 s, with the 58,000 points before them already on the plot.
``CHATSTAT_LONG_TESTS=1`` adds the whole 300 s in real time.
"""

from __future__ import annotations

import ctypes
import os
import sys
import time

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

PyQt6 = pytest.importorskip("PyQt6")

_COMMS_TESTS = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "comms"
)
if _COMMS_TESTS not in sys.path:
    sys.path.insert(0, _COMMS_TESTS)

import pyqtgraph as pg  # noqa: E402
from PyQt6.QtCore import QEventLoop, Qt, QTimer  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from fake_pico_port import FakePicoPort  # noqa: E402
from src.comms.serial_connection import PicoConnection  # noqa: E402
from src.data.models import TechniqueConfig  # noqa: E402
from src.engine.measurement_engine import MeasurementEngine  # noqa: E402
from src.gui.plot_widget import LivePlotWidget  # noqa: E402

_T_INTERVAL = 0.005
_RUN_POINTS = 60_000  # 300 s
_CHANNEL = 5

# What one repaint of the curve cost on the laptop screen.
_SCREEN_BASE_S = 0.080
_SCREEN_PER_POINT_S = 0.019 / 1000
# One change of the port's timeout on that laptop (SetCommState and three
# more driver calls), from the reading rate of the saved runs.
_RECONFIGURE_S = 0.0014

if sys.platform == "win32":
    _c_sleep_ms = ctypes.PyDLL("kernel32").Sleep

    def _hold_interpreter(seconds: float) -> None:
        """Wait without letting another Python thread run."""
        _c_sleep_ms(int(seconds * 1000))

else:
    _c_usleep = ctypes.PyDLL(None).usleep

    def _hold_interpreter(seconds: float) -> None:
        """Wait without letting another Python thread run."""
        _c_usleep(int(seconds * 1_000_000))


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication(sys.argv)
    yield app


@pytest.fixture
def laptop_screen(monkeypatch):
    """Make each repaint of new data hold the interpreter like a screen."""
    painted = pg.PlotCurveItem.paint
    seen = {"array": None, "repaints": [], "most_points": 0}

    def paint(self, painter, option, widget):
        started = time.perf_counter()
        painted(self, painter, option, widget)
        xs = self.xData
        if xs is None or xs is seen["array"]:
            return  # the same data painted again: charged once
        seen["array"] = xs
        cost = _SCREEN_BASE_S + _SCREEN_PER_POINT_S * len(xs)
        spent = time.perf_counter() - started
        if cost > spent:
            _hold_interpreter(cost - spent)
        seen["repaints"].append(time.perf_counter())
        seen["most_points"] = max(seen["most_points"], len(xs))

    monkeypatch.setattr(pg.PlotCurveItem, "paint", paint)
    return seen


def _read_run(qapp, port: FakePicoPort, n_points: int, budget_s: float):
    """Run one CA read from ``port`` through connection, engine and plot.

    Returns ``(engine, errors, ended, arrived)``: the engine with its
    result, the error messages, when the engine reported the end of the
    run, and when it stored each point. The stored time of a point is
    counted, so it cannot say how far the reader was behind. The run is
    aborted when it takes longer than ``budget_s``.
    """
    connection = PicoConnection("SIMULATED")
    connection._serial = port  # noqa: SLF001 - in place of the COM port
    connection.firmware_version = "espico1601"
    connection.serial_number = "SIMULATED"

    engine = MeasurementEngine()
    plot = LivePlotWidget()
    plot.resize(1100, 650)
    plot.set_technique("ca")
    plot.show()
    engine.data_point_ready.connect(plot.on_data_point)
    arrived: list[float] = []
    engine.data_point_ready.connect(
        lambda _point: arrived.append(time.perf_counter()),
        Qt.ConnectionType.DirectConnection,  # on the engine's thread
    )

    loop = QEventLoop()
    errors: list[str] = []
    ended: list[float] = []

    def on_finished(_result) -> None:
        ended.append(time.perf_counter())
        loop.quit()

    def on_error(message: str) -> None:
        errors.append(message)
        ended.append(time.perf_counter())
        loop.quit()

    engine.measurement_finished.connect(on_finished)
    engine.measurement_error.connect(on_error)
    watchdog = QTimer()
    watchdog.setSingleShot(True)
    watchdog.timeout.connect(engine.abort)
    watchdog.start(int(budget_s * 1000))

    config = TechniqueConfig(
        technique="ca",
        params={
            "e_dc": 0.25,
            "t_run": n_points * _T_INTERVAL,
            "t_interval": _T_INTERVAL,
            "cr": "2u",
            "bw_hz": 400,
        },
        channels=[_CHANNEL],
    )
    try:
        engine.start_measurement(connection, config)
        loop.exec()
        assert engine.wait(15000), "the engine thread did not end"
    finally:
        watchdog.stop()
        plot.close()
        plot.deleteLater()
        qapp.processEvents()
    return engine, errors, ended[0], arrived


def _check_kept_time(
    port, engine, errors, ended, arrived, screen, n_points, paced
):
    """The assertions shared by the short and the full-length run."""
    points = engine.result.data_points
    assert errors == [] and len(points) == n_points, (
        f"read {len(points)} of {n_points} points, the instrument had sent "
        f"{port.points_sent}; errors: {errors}"
    )

    # The instrument was never stopped by a full receive buffer ...
    assert port.late_points == []
    assert not any((p.current_status or 0) & 1 for p in points)
    # ... which holds 2240 lines; the reader stayed under one second's worth.
    assert port.max_backlog_lines < 200

    # The engine had the last point within a second of its measurement.
    assert ended - port.finished_at < 1.0

    # No point of the paced part arrived more than a second after its time.
    arrival = np.array(arrived[n_points - paced:])
    lag = (arrival - arrival[0]) - np.arange(paced) * _T_INTERVAL
    assert lag.max() < 1.0

    # The stored times are the instrument's: one t_interval apart.
    steps = np.diff([p.timestamp for p in points])
    assert np.allclose(steps, _T_INTERVAL, rtol=0, atol=1e-9)

    # The plot kept up as well: the painter got a screen's worth of points
    # and drew at least every other second.
    during_paced = [t for t in screen["repaints"] if t >= port.paced_from]
    assert 0 < screen["most_points"] < 5000
    assert len(during_paced) >= paced * _T_INTERVAL / 2.0


def test_the_last_ten_seconds_of_a_300_s_read_keep_time(qapp, laptop_screen) -> None:
    paced = 2000
    port = FakePicoPort(
        _T_INTERVAL,
        _RUN_POINTS,
        instant_points=_RUN_POINTS - paced,
        reconfigure_s=_RECONFIGURE_S,
    )

    engine, errors, ended, arrived = _read_run(
        qapp, port, _RUN_POINTS, budget_s=90.0
    )

    _check_kept_time(
        port, engine, errors, ended, arrived, laptop_screen, _RUN_POINTS, paced
    )


@pytest.mark.skipif(
    os.environ.get("CHATSTAT_LONG_TESTS") != "1",
    reason="takes 300 s; set CHATSTAT_LONG_TESTS=1 to run it",
)
def test_a_whole_300_s_read_at_5_ms_keeps_time(qapp, laptop_screen) -> None:
    port = FakePicoPort(_T_INTERVAL, _RUN_POINTS, reconfigure_s=_RECONFIGURE_S)
    started = time.perf_counter()

    engine, errors, ended, arrived = _read_run(
        qapp, port, _RUN_POINTS, budget_s=420.0
    )

    _check_kept_time(
        port,
        engine,
        errors,
        ended,
        arrived,
        laptop_screen,
        _RUN_POINTS,
        _RUN_POINTS,
    )
    run_s = _RUN_POINTS * _T_INTERVAL
    assert ended - started < run_s + 5.0
    # One timeout for the script start and one for the whole run, and far
    # fewer reads than bytes.
    assert port.reconfigurations == 2
    assert port.read_calls < 3 * _RUN_POINTS


def test_a_run_after_a_cut_off_run_has_only_its_own_points(qapp) -> None:
    """On the instrument such a run began with 107 points of the one before.

    The cut-off run had left the receive buffer full and more of its lines
    in the instrument, held there by flow control (``held_lines``).
    """
    n_points = 400
    port = FakePicoPort(_T_INTERVAL, n_points, held_lines=107)

    engine, errors, _ended, _arrived = _read_run(
        qapp, port, n_points, budget_s=30.0
    )

    points = engine.result.data_points
    assert errors == []
    assert len(points) == n_points
    # The lines of the earlier run carry current range 5, the run's own 2.
    assert {p.current_range for p in points} == {2}
    assert port.late_points == []
