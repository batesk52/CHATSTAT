"""The noise note says only what was judged.

Seen on the instrument: on a 21-point run the channel's verdict was
insufficient_data while the note said every channel looked clean.
"""

from __future__ import annotations

from src.agent.engine_adapter import cv_noise
from src.data.models import DataPoint, MeasurementResult


def _run(points_per_channel):
    result = MeasurementResult(technique="cv", params={}, channels=sorted(points_per_channel))
    for ch, n in points_per_channel.items():
        for i in range(n):
            result.add_point(DataPoint(
                timestamp=0.0, channel=ch,
                variables={"current": 1e-6 * i, "set_potential": 0.35 + 0.001 * i},
            ))
    return result


def test_too_few_points_is_not_called_clean():
    out = cv_noise(_run({1: 5}), [1])
    assert out["per_channel"]["1"]["verdict"] == "insufficient_data"
    assert "clean" not in out["note"]
    assert "[\'1\']" in out["note"] and "too few" in out["note"]


def test_a_mixed_run_names_each_group():
    out = cv_noise(_run({1: 5, 2: 400}), [1, 2])
    assert out["per_channel"]["2"]["verdict"] == "clean"
    assert "['2'] look clean" in out["note"]
    assert "['1'] have too few" in out["note"]


def _noisy_ca(**params):
    result = MeasurementResult(technique="ca", params=params, channels=[1])
    for i in range(200):
        scatter = 1e-7 * ((i * 7919) % 11 - 5)
        result.add_point(DataPoint(
            timestamp=0.1 * i, channel=1,
            variables={"current": 1e-6 + scatter, "set_potential": 0.2},
        ))
    return result


def test_an_averaged_ca_is_not_sent_to_a_lower_bandwidth():
    """The samples need 400 Hz, and cancelling would set it again."""
    out = cv_noise(_noisy_ca(samples_per_point=50, bw_hz=400), [1])
    assert out["per_channel"]["1"]["verdict"] == "elevated"
    assert "Lower the max bandwidth" not in out["note"]
    assert "mean of 50 fast samples" in out["note"]
    for word in ("range", "connection", "cell"):
        assert word in out["note"]

    plain = cv_noise(_noisy_ca(bw_hz=400), [1])
    assert "Lower the max bandwidth" in plain["note"]
