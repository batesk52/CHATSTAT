"""A CV run with ``samples_per_point``: the engine stores means of samples.

Uses the scripted instrument of ``test_ca_samples_per_point_run.py``, which
covers what CA and CV share (the mean itself, range, status, overload, the
files). Here: a point never holds samples from both sides of a turn, each
scan and channel starts anew, and hum added at the time of every sample is
gone from the stored curve.
"""

from __future__ import annotations

import math

import numpy as np
import pytest

from src.agent.engine_adapter import EngineAdapter
from src.data.exporters import CSVExporter
from src.data.models import TechniqueConfig
from src.techniques.cv_sampling import CV_POTENTIAL_STEP_V as STEP
from src.techniques.mains import cv_mains_samples
from tests.engine.test_ca_samples_per_point_run import (  # noqa: F401
    _run,
    clock,
    qapp,
)

KEY = "samples_per_point"
_LATE = ",11,202"


def _packet(volts: float, amperes: float, metadata: str = ",10,202") -> str:
    potential = 2**27 + round(volts * 1e6)
    return f"Pda{potential:07X}u;ba{2**27 + round(amperes * 1e12):07X}p{metadata}"


def _sweep(steps_up: int) -> list[int]:
    """Whole steps of the potential, up and back down to 0."""
    return [*range(steps_up + 1), *range(steps_up - 1, -1, -1)]


def _config(channels=(3,), **params) -> TechniqueConfig:
    return TechniqueConfig(
        technique="cv",
        params={
            "e_begin": 0.0, "e_vertex1": 0.5, "e_vertex2": 0.0,
            "e_step": 0.005, "scan_rate": 0.1, "cr": "63u", "bw_hz": 400,
            **params,
        },
        channels=list(channels),
    )


def _scan(currents_na, steps_up: int, metadata=",10,202") -> list[str]:
    packets = [
        _packet(n * STEP, na * 1e-9, metadata)
        for n, na in zip(_sweep(steps_up), currents_na)
    ]
    return ["M0005", *packets, "*"]


def test_each_point_is_the_mean_of_its_samples(qapp) -> None:  # noqa: F811
    """0 to 8 steps up is one full point; the way down is 8 samples."""
    lines = ["e", *_scan(range(17), 8), "+"]

    engine, connection, _, _, _ = _run(qapp, lines, _config(**{KEY: 9}))

    (point,) = engine.result.data_points
    assert point.variables["set_potential"] == pytest.approx(4 * STEP, abs=1e-6)
    assert point.variables["current"] == pytest.approx(4e-9)
    assert engine.result.samples_left_out == {3: 8}
    assert any(" 537u 100m" in line for line in connection.scripts[0])


def test_no_point_holds_samples_of_both_directions(qapp) -> None:  # noqa: F811
    """+1 nA on the way up, -1 nA on the way down: no mean in between."""
    up, down = 13, 13
    lines = ["e", *_scan([1.0] * (up + 1) + [-1.0] * down, up), "+"]

    engine, *_ = _run(qapp, lines, _config(e_step=0.002, **{KEY: 4}))

    points = engine.result.data_points
    currents = [round(p.variables["current"] * 1e9, 6) for p in points]
    assert currents == [1.0] * 3 + [-1.0] * 3
    # 14 samples up and 13 down, in points of 4.
    assert engine.result.samples_left_out == {3: 2 + 1}
    first_down = points[3].variables["set_potential"]
    assert first_down == pytest.approx((12 + 11 + 10 + 9) / 4 * STEP, abs=1e-6)


def test_every_scan_and_channel_starts_a_new_point(qapp) -> None:  # noqa: F811
    scan = _scan([1.0] * 11, 5)
    lines = ["e", *scan, *scan, *scan, *scan, "+"]

    engine, *_ = _run(
        qapp, lines, _config((3, 4), n_scans=2, e_step=0.002, **{KEY: 4})
    )

    by_channel = [p.channel for p in engine.result.data_points]
    assert by_channel == [3] * 4 + [4] * 4
    assert engine.result.samples_left_out == {3: 6, 4: 6}


def test_without_it_every_sample_is_stored(qapp) -> None:  # noqa: F811
    lines = ["e", *_scan(range(17), 8), "+"]

    engine, *_ = _run(qapp, lines, _config())

    assert engine.result.num_points == 17
    assert engine.result.samples_left_out == {}
    assert engine.result.samples_late == {}


def test_late_samples_are_counted_and_said(qapp, tmp_path) -> None:  # noqa: F811
    lines = ["e", *_scan(range(37), 18, _LATE), "+"]
    config = _config(**{KEY: 9})

    engine, *_ = _run(qapp, lines, config)

    result = engine.result
    assert result.samples_late == {3: 37}
    assert "larger bandwidth" in result.late_note
    summary = EngineAdapter._summarize(result, config)  # noqa: SLF001
    assert summary["samples_late"] == {"3": 37}
    (path,) = CSVExporter().export_csv(result, str(tmp_path))
    with open(path, encoding="utf-8") as handle:
        assert "# Samples late: 37" in handle.read()


def test_the_samples_before_a_turn_are_not_announced(qapp) -> None:  # noqa: F811
    """Every CV leaves some out: a message each time would say nothing."""
    engine, *_ = _run(
        qapp, ["e", *_scan(range(17), 8), "+"], _config(**{KEY: 9})
    )

    assert engine.result.samples_left_out == {3: 8}
    assert engine.result.left_out_note == ""


def test_halt_and_resume_start_a_new_point(qapp, clock) -> None:  # noqa: F811
    """Four samples, a pause, thirteen samples: points of 9 of one side."""
    lines = ["e", *_scan([1.0] * 4 + [3.0] * 33, 18), "+"]

    engine, *_ = _run(
        qapp, lines, _config(**{KEY: 9}), clock=clock, pause=(6, 5.0)
    )

    first = engine.result.data_points[0]
    assert first.variables["current"] == pytest.approx(3e-9)


@pytest.mark.parametrize("phase", [0.0, 0.8, 2.1])
def test_mains_hum_is_gone_from_the_stored_curve(qapp, phase) -> None:  # noqa: F811
    """The whole way: the picked settings, the script's step, the mean."""
    fit = cv_mains_samples({"e_step": 0.005, "scan_rate": 0.1}, 60)
    steps = _sweep(round(0.5 / STEP))
    interval = STEP / fit.scan_rate
    hum = [
        100.0 * math.sin(2 * math.pi * 60 * k * interval + phase)
        for k in range(len(steps))
    ]
    ramp = [2.0 * n for n in steps]
    lines = [
        "e", *_scan([a + b for a, b in zip(ramp, hum)], steps[len(steps) // 2]),
        "+",
    ]

    engine, *_ = _run(
        qapp, lines, _config(scan_rate=fit.scan_rate, **{KEY: fit.samples})
    )

    points = engine.result.data_points
    assert len(points) == 206
    left = np.array(
        [
            p.variables["current"] * 1e9
            - 2.0 * p.variables["set_potential"] / STEP
            for p in points
        ]
    )
    assert np.abs(left).max() < 0.1  # of 100 nA
