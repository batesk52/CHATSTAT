"""The ``range_status`` block of a CA result, and ``range_mode`` on ``run_ca``.

The block tells the reader of a tool result which current range and which
status the instrument sent with every point, without one entry per point.
"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import asyncio  # noqa: E402
import json  # noqa: E402
import threading  # noqa: E402

import pytest  # noqa: E402

pytest.importorskip("PyQt6")

from PyQt6.QtCore import QCoreApplication, QMetaObject, Qt, QTimer  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from src.agent import bridge  # noqa: E402
from src.agent.engine_adapter import (  # noqa: E402
    EngineAdapter,
    build_technique_config,
)
from src.agent.mock_engine import MockConnection, MockMeasurementEngine  # noqa: E402
from src.agent.range_status import (  # noqa: E402
    MAX_RUNS,
    MAX_SWITCHES,
    ca_range_status,
)
from src.agent.tools import build_registry, build_tool_defs, dispatch_tool  # noqa: E402
from src.data.models import DataPoint, MeasurementResult  # noqa: E402


def _points(channel: int, rows) -> list[DataPoint]:
    """rows: (current in A, range index, status bits)."""
    return [
        DataPoint(
            timestamp=i * 0.1,
            channel=channel,
            variables={"set_potential": 0.25, "current": current},
            current_range=range_id,
            current_status=status,
        )
        for i, (current, range_id, status) in enumerate(rows)
    ]


def _result(points: list[DataPoint]) -> MeasurementResult:
    return MeasurementResult(
        data_points=points,
        technique="ca",
        params={"cr": "2u", "e_dc": 0.25},
        channels=sorted({p.channel for p in points}),
    )


def test_runs_cover_every_point_in_time_order() -> None:
    rows = [(2e-7, 3, 0)] * 3 + [(1.8e-7, 3, 4)] + [(1.5e-7, 2, 0)] * 5
    block = ca_range_status(_result(_points(1, rows)), [1])["per_channel"]["1"]

    assert block["range_runs"] == [[3, 4], [2, 5]]
    assert block["status_runs"] == [[0, 3], [4, 1], [0, 5]]
    assert sum(count for _, count in block["range_runs"]) == block["points"] == 9
    assert "range_runs_truncated" not in block


def test_switch_reports_where_and_the_step_across_it() -> None:
    """A fall to 182 nA on range 3, then 143 nA on range 2: a -39 nA step."""
    rows = [(2.0e-7, 3, 0), (1.82e-7, 3, 4), (1.43e-7, 2, 0), (1.42e-7, 2, 0)]
    block = ca_range_status(_result(_points(4, rows)), [4])["per_channel"]["4"]

    assert block["range_switch_count"] == 1
    (switch,) = block["range_switches"]
    assert switch["index"] == 2
    assert switch["t_s"] == pytest.approx(0.2)
    assert (switch["from_range_id"], switch["to_range_id"]) == (3, 2)
    assert switch["current_before_a"] == pytest.approx(1.82e-7)
    assert switch["current_at_a"] == pytest.approx(1.43e-7)
    assert switch["step_a"] == pytest.approx(-3.9e-8)


def test_a_held_range_has_no_switch() -> None:
    rows = [(1.5e-7, 2, 0)] * 4 + [(9.0e-8, 2, 4)] * 4
    block = ca_range_status(_result(_points(1, rows)), [1])["per_channel"]["1"]

    assert block["range_runs"] == [[2, 8]]
    assert block["range_switch_count"] == 0
    assert block["range_switches"] == []
    assert block["status_counts"]["underload"] == 4
    assert block["status_counts"]["ok"] == 4


def test_ranges_seen_names_each_range_with_its_levels() -> None:
    rows = [(2e-7, 3, 0), (1e-7, 2, 0), (1e-7, 2, 0), (1e-8, 0x7F, 0)]
    seen = ca_range_status(_result(_points(1, rows)), [1])["per_channel"]["1"][
        "ranges_seen"
    ]

    assert [(s["range_id"], s["range"], s["points"]) for s in seen] == [
        (2, "3.91 uA", 2), (3, "7.81 uA", 1), (0x7F, None, 1),
    ]
    assert seen[0]["underload_below_a"] == pytest.approx(95.6e-9)
    assert seen[0]["maximum_a"] == pytest.approx(2.34e-6)
    assert seen[1]["underload_below_a"] == pytest.approx(191e-9)
    # An index the table does not know is still reported, without a name.
    assert seen[2]["underload_below_a"] is None


def test_status_bits_are_counted_one_by_one() -> None:
    rows = [(1e-7, 2, 0), (1e-7, 2, 5), (1e-7, 2, 10), (1e-7, 2, 8)]
    counts = ca_range_status(_result(_points(1, rows)), [1])["per_channel"][
        "1"
    ]["status_counts"]

    assert counts == {
        "ok": 1,
        "timing_not_met": 1,
        "overload": 1,
        "underload": 1,
        "overload_warning": 2,
    }


def test_each_channel_has_its_own_block_and_a_silent_one_is_listed() -> None:
    points = _points(1, [(1e-7, 2, 0)] * 2) + _points(2, [(5e-7, 3, 0)] * 3)
    block = ca_range_status(_result(points), [1, 2, 9])["per_channel"]

    assert block["1"]["range_runs"] == [[2, 2]]
    assert block["2"]["range_runs"] == [[3, 3]]
    assert block["9"] == {
        "points": 0, "points_with_range": 0, "points_with_status": 0,
    }


def test_a_switch_across_a_visit_with_no_single_range_is_counted_once() -> None:
    """Range 2, then an averaged visit across the switch, then range 1."""
    rows = [(2e-7, 2, 0), (1e-7, None, 4), (9e-8, 1, 0)]
    block = ca_range_status(_result(_points(1, rows)), [1])["per_channel"]["1"]

    assert block["points_with_range"] == 2
    # The visit itself stays null: no one range is true for it.
    assert block["range_runs"] == [[2, 1], [None, 1], [1, 1]]
    assert block["range_switch_count"] == 1
    (switch,) = block["range_switches"]
    assert (switch["index"], switch["from_range_id"], switch["to_range_id"]) == (
        2, 2, 1,
    )
    assert switch["unknown_points_before"] == 1
    # The step is taken from the point just before, as for any switch.
    assert switch["current_before_a"] == pytest.approx(1e-7)
    assert switch["step_a"] == pytest.approx(-1e-8)


def test_a_gap_that_returns_to_the_same_range_is_not_a_switch() -> None:
    rows = [(2e-7, 2, 0), (1e-7, None, 4), (1e-7, None, 4), (9e-8, 2, 0)]
    block = ca_range_status(_result(_points(1, rows)), [1])["per_channel"]["1"]

    assert block["range_switch_count"] == 0


def test_points_with_no_range_before_the_first_known_one_are_not_a_gap() -> None:
    rows = [(2e-7, None, 0), (2e-7, 3, 0), (1.5e-7, 2, 0)]
    block = ca_range_status(_result(_points(1, rows)), [1])["per_channel"]["1"]

    assert block["range_switch_count"] == 1
    (switch,) = block["range_switches"]
    assert (switch["index"], switch["from_range_id"], switch["to_range_id"]) == (
        2, 3, 2,
    )
    # A switch between neighbours carries no gap count.
    assert "unknown_points_before" not in switch


def test_a_hunting_range_is_capped_but_counted() -> None:
    rows = [(1e-7, 2 if i % 2 else 1, 0) for i in range(120)]
    block = ca_range_status(_result(_points(1, rows)), [1])["per_channel"]["1"]

    assert block["range_switch_count"] == 119
    assert len(block["range_switches"]) == MAX_SWITCHES
    assert block["range_switches_truncated"] is True
    assert len(block["range_runs"]) == MAX_RUNS
    assert block["range_runs_truncated"] is True
    assert len(json.dumps(block)) < 6000


def test_no_metadata_says_so() -> None:
    points = [
        DataPoint(i * 0.1, 1, {"current": 1e-7}) for i in range(5)
    ]
    out = ca_range_status(_result(points), [1])

    assert out["per_channel"]["1"] == {
        "points": 5, "points_with_range": 0, "points_with_status": 0,
    }
    assert "sent none" in out["note"]
    assert "do not state one" in out["note"]


# ---------------------------------------------------------------------------
# range_mode on the run_ca tool
# ---------------------------------------------------------------------------


def test_the_ca_and_cv_tools_offer_range_mode_and_no_other_does() -> None:
    defs = {d["name"]: d for d in build_tool_defs()}

    for name in ("run_ca", "run_cv"):
        prop = defs[name]["input_schema"]["properties"]["range_mode"]
        assert prop["enum"] == ["auto", "fixed"]
        assert ("samples_per_point" in prop["description"]) is (
            name == "run_cv"
        )
    assert "range_status" in defs["run_ca"]["description"]
    for name in ("run_swv", "run_eis"):
        assert "range_mode" not in defs[name]["input_schema"]["properties"]


def test_config_from_agent_arguments() -> None:
    assert build_technique_config("ca", {}).params["range_mode"] == "auto"
    fixed = build_technique_config("ca", {"range_mode": "fixed", "cr": "2u"})
    assert fixed.params["range_mode"] == "fixed"
    with pytest.raises(ValueError, match="range_mode"):
        build_technique_config("ca", {"range_mode": "static"})
    with pytest.raises(ValueError, match="Unknown parameter"):
        build_technique_config("swv", {"range_mode": "fixed"})


_APP = None


def _registry():
    global _APP
    _APP = QCoreApplication.instance() or QApplication([])
    bridge.install()
    engine = MockMeasurementEngine()
    connection = MockConnection()
    connection.connect("MOCK1")
    return build_registry(EngineAdapter(engine, connection))


def _call(registry, name: str, tool_input: dict) -> dict:
    app = QCoreApplication.instance()
    results: list = []

    def worker():
        loop = asyncio.new_event_loop()
        try:
            asyncio.set_event_loop(loop)
            results.append(
                loop.run_until_complete(
                    dispatch_tool(registry, name, tool_input)
                )
            )
        finally:
            loop.close()
            QMetaObject.invokeMethod(
                app, "quit", Qt.ConnectionType.QueuedConnection
            )

    guard = QTimer()
    guard.setSingleShot(True)
    guard.timeout.connect(app.quit)
    guard.start(30000)
    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    app.exec()
    thread.join(5.0)
    guard.stop()
    assert not thread.is_alive(), "the call did not return"
    text, _is_error = results[0]
    return json.loads(text)


def test_run_ca_tool_takes_fixed_and_reports_it() -> None:
    """Through the registry and dispatch, as the dock and MCP call it."""
    result = _call(
        _registry(),
        "run_ca",
        {"channels": [1], "e_dc": 0.1, "t_run": 1.0, "cr": "2u",
         "range_mode": "fixed"},
    )

    assert result["ok"] is True, result
    assert result["params"]["range_mode"] == "fixed"
    # The mock engine sends no metadata, and the block says so.
    assert result["range_status"]["1"]["points_with_range"] == 0
    assert "sent none" in result["range_status_note"]


def test_run_ca_tool_default_and_null_mean_auto() -> None:
    registry = _registry()
    plain = _call(registry, "run_ca", {"channels": [1], "t_run": 1.0})
    null = _call(
        registry, "run_ca",
        {"channels": [1], "t_run": 1.0, "range_mode": None},
    )

    assert plain["ok"] is True and null["ok"] is True
    assert plain["params"]["range_mode"] == "auto"
    assert null["params"]["range_mode"] == "auto"


def test_run_ca_tool_refuses_a_wrong_mode_and_runs_nothing() -> None:
    result = _call(
        _registry(), "run_ca",
        {"channels": [1], "t_run": 1.0, "range_mode": "pinned"},
    )

    assert result["ok"] is False
    assert "range_mode" in result["error"]
