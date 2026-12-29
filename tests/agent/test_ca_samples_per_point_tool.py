"""``samples_per_point`` on the ``run_ca`` tool and in saved files.

The tool is called through the registry and dispatch on the mock engine,
as the dock's agent and an MCP client call it. No instrument is involved:
the mock engine makes the stored points directly, so these tests show that
the setting is accepted, refused and passed on, not what it does to a read.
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
from src.agent.tools import build_registry, build_tool_defs, dispatch_tool  # noqa: E402
from src.techniques.scripts import generate  # noqa: E402

KEY = "samples_per_point"

# ---------------------------------------------------------------------------
# The tool definition
# ---------------------------------------------------------------------------


def test_run_ca_and_run_cv_offer_it_and_no_other_tool_does() -> None:
    defs = {d["name"]: d for d in build_tool_defs()}

    schema = defs["run_ca"]["input_schema"]
    prop = schema["properties"][KEY]
    assert prop["type"] == "integer"
    assert prop["minimum"] == 2
    assert KEY not in schema.get("required", [])
    assert KEY in defs["run_ca"]["description"]
    for name, definition in defs.items():
        if name not in ("run_ca", "run_cv"):
            properties = definition["input_schema"].get("properties", {})
            assert KEY not in properties, name


def test_the_description_says_what_a_caller_needs_to_know() -> None:
    defs = {d["name"]: d for d in build_tool_defs()}
    text = defs["run_ca"]["input_schema"]["properties"][KEY]["description"]

    # What it does, and what stays as it was.
    assert "fast samples the instrument measures for every stored point" in text
    assert "The mean of each samples_per_point samples is stored" in text
    assert "t_interval stays the spacing of the stored points" in text
    assert "t_interval / samples_per_point" in text
    assert "Left out, every sample is stored" in text
    # The case it is for: 100 ms holds whole cycles of 50 Hz and 60 Hz.
    assert "t_interval 0.1 and samples_per_point 50" in text
    assert "mean of 100 ms" in text
    assert "50 Hz (5) and 60 Hz (6)" in text
    assert "mains pickup averages out" in text
    # What was measured, when, on what, and what was not.
    assert "EmStat Pico on 2026-12-27" in text
    assert "dry electrode" in text
    assert "500 samples a second" in text
    assert "0.10 nA of scatter on battery power" in text
    assert "0.33 nA with a laptop charger plugged in" in text
    assert "5 to 12 nA" in text
    assert "done afterwards on saved fast reads" in text
    assert "This setting itself ran on the instrument" in text
    assert "1 to 2 nA where a default read moved by 18 to 21 nA" in text
    # The limit.
    assert "t_interval / samples_per_point >= 0.002" in text
    # What a stored point carries of its samples.
    assert "timing_not_met" in text
    assert "left over at the end of a run are dropped" in text
    # What it does not do, and when to use it.
    assert "not slow changes of the cell's own current" in text
    assert "Set it only when the user asks" in text
    json.dumps(defs["run_ca"])


def test_the_t_interval_description_says_it_is_the_stored_spacing() -> None:
    defs = {d["name"]: d for d in build_tool_defs()}
    text = defs["run_ca"]["input_schema"]["properties"]["t_interval"][
        "description"
    ]

    assert "spacing of the stored points" in text
    assert "default 0.1" in text


def test_the_save_tools_name_it() -> None:
    from src.agent.preset_tools import build_preset_tools

    defs = {d["name"]: d for (d, _handler) in build_preset_tools(None)}

    assert KEY in json.dumps(defs["save_preset"])
    assert KEY in json.dumps(defs["save_sequence"])


# ---------------------------------------------------------------------------
# From tool arguments to a run configuration
# ---------------------------------------------------------------------------


def test_config_from_agent_arguments() -> None:
    assert KEY not in build_technique_config("ca", {}).params
    given = build_technique_config("ca", {KEY: 50})
    assert given.params[KEY] == 50
    assert given.params["t_interval"] == 0.1  # the stored spacing
    script = generate("ca", dict(given.params), given.channels)
    assert [line for line in script if "meas_loop_ca" in line] == [
        "meas_loop_ca p c 200m 2m 10"
    ]


def test_a_whole_float_from_json_is_kept_as_an_integer() -> None:
    config = build_technique_config("ca", {KEY: 50.0})

    assert config.params[KEY] == 50
    assert type(config.params[KEY]) is int


@pytest.mark.parametrize(
    "bad", [0, 1, -5, 2.5, True, "50", float("nan")], ids=repr
)
def test_config_refuses_a_value_that_is_not_a_count(bad) -> None:
    with pytest.raises(
        ValueError, match="samples_per_point must be a whole number"
    ):
        build_technique_config("ca", {KEY: bad})


def test_config_refuses_more_than_500_samples_a_second() -> None:
    with pytest.raises(ValueError) as caught:
        build_technique_config("ca", {KEY: 100, "t_interval": 0.1})

    message = str(caught.value)
    assert "at least 0.002 s between samples" in message
    assert "largest samples_per_point for this t_interval is 50" in message


def test_config_refuses_a_count_that_does_not_divide_t_interval() -> None:
    with pytest.raises(ValueError, match="does not divide t_interval"):
        build_technique_config("ca", {KEY: 3, "t_interval": 0.1})


@pytest.mark.parametrize("technique", ["lsv", "swv", "eis", "ca_alt_mux"])
def test_config_refuses_it_for_other_techniques(technique: str) -> None:
    with pytest.raises(ValueError, match="Unknown parameter"):
        build_technique_config(technique, {KEY: 50})


def test_the_unknown_parameter_message_lists_it_for_ca() -> None:
    with pytest.raises(ValueError) as caught:
        build_technique_config("ca", {"samples_per_pt": 50})

    message = str(caught.value)
    assert "Unknown parameter" in message
    assert f"'{KEY}'" in message.split("Allowed parameters:")[1]


# ---------------------------------------------------------------------------
# Through the registry and dispatch
# ---------------------------------------------------------------------------

_APP = None


def _registry():
    global _APP
    _APP = QCoreApplication.instance() or QApplication([])
    bridge.install()
    engine = MockMeasurementEngine()
    connection = MockConnection()
    connection.connect("MOCK1")
    return build_registry(EngineAdapter(engine, connection)), engine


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


def test_run_ca_tool_takes_it_and_reports_it() -> None:
    registry, _ = _registry()
    result = _call(
        registry,
        "run_ca",
        {"channels": [1], "e_dc": 0.1, "t_run": 1.0, "cr": "2u",
         "t_interval": 0.1, KEY: 50},
    )

    assert result["ok"] is True, result
    assert result["params"][KEY] == 50
    assert result["params"]["t_interval"] == 0.1


def test_run_ca_tool_takes_it_together_with_the_acquisition_fraction() -> None:
    registry, _ = _registry()
    result = _call(
        registry,
        "run_ca",
        {"channels": [1], "t_run": 1.0, KEY: 50, "acquisition_frac": 0.373},
    )

    assert result["ok"] is True, result
    assert result["params"][KEY] == 50
    assert result["params"]["acquisition_frac"] == 0.373


def test_run_ca_tool_left_out_and_null_mean_not_set() -> None:
    registry, _ = _registry()
    plain = _call(registry, "run_ca", {"channels": [1], "t_run": 1.0})
    null = _call(
        registry, "run_ca", {"channels": [1], "t_run": 1.0, KEY: None}
    )

    assert plain["ok"] is True and null["ok"] is True
    assert KEY not in plain["params"]
    assert KEY not in null["params"]


@pytest.mark.parametrize("bad", [0, 1, -50, 2.5, "50", True], ids=repr)
def test_run_ca_tool_refuses_a_wrong_value_and_runs_nothing(bad) -> None:
    registry, engine = _registry()
    started: list = []
    engine.measurement_finished.connect(started.append)

    result = _call(
        registry, "run_ca", {"channels": [1], "t_run": 1.0, KEY: bad}
    )

    assert result["ok"] is False
    assert "samples_per_point must be a whole number of 2 or more" in (
        result["error"]
    )
    assert started == []


@pytest.mark.parametrize(
    ("t_interval", "count", "words"),
    [
        (0.1, 100, "largest samples_per_point for this t_interval is 50"),
        (0.1, 3, "does not divide t_interval"),
        (0.003, 2, "t_interval must be 0.004 s or more"),
    ],
)
def test_run_ca_tool_refuses_a_count_the_interval_cannot_take(
    t_interval: float, count: int, words: str
) -> None:
    registry, engine = _registry()
    started: list = []
    engine.measurement_finished.connect(started.append)

    result = _call(
        registry,
        "run_ca",
        {"channels": [1], "t_run": 1.0, "t_interval": t_interval, KEY: count},
    )

    assert result["ok"] is False
    assert words in result["error"]
    assert started == []


def test_other_run_tools_refuse_the_parameter() -> None:
    registry, _ = _registry()
    result = _call(registry, "run_swv", {"channels": [1], KEY: 50})

    assert result["ok"] is False
    assert "Unknown parameter" in result["error"]


# ---------------------------------------------------------------------------
# Saved presets and sequences keep it: the window's form has a field for it
# ---------------------------------------------------------------------------


def _preset_tools():
    from src.agent.preset_tools import build_preset_tools

    return {
        d["name"]: handler
        for (d, handler) in build_preset_tools(file_dialog=None)
    }


def test_save_preset_keeps_it_and_load_preset_gives_it_back(tmp_path) -> None:
    path = tmp_path / "read.mux16"
    result = asyncio.run(
        _preset_tools()["save_preset"](
            {
                "name": "read",
                "technique": "ca",
                "params": {"e_dc": 0.25, "t_interval": 0.1, KEY: 50},
                "channels": [1],
                "path": str(path),
            }
        )
    )

    assert result["ok"] is True, result
    entry = json.loads(path.read_text(encoding="utf-8"))["presets"]["read"]
    assert entry["params"][KEY] == 50
    assert entry["params"]["t_interval"] == 0.1
    assert entry["params"]["e_dc"] == 0.25
    loaded = asyncio.run(_preset_tools()["load_preset"]({"path": str(path)}))
    assert loaded["ok"] is True, loaded
    (preset,) = loaded["presets"]
    assert preset["params"][KEY] == 50
    # The loaded preset builds the run with the instrument's interval.
    config = build_technique_config(
        "ca", {**preset["params"], "channels": preset["channels"]}
    )
    script = generate("ca", dict(config.params), config.channels)
    assert [line.split()[4] for line in script if "meas_loop_ca" in line] == [
        "2m"
    ]


def test_save_preset_stores_a_whole_float_as_an_integer(tmp_path) -> None:
    path = tmp_path / "float.mux16"
    result = asyncio.run(
        _preset_tools()["save_preset"](
            {
                "name": "float",
                "technique": "ca",
                "params": {KEY: 50.0},
                "channels": [1],
                "path": str(path),
            }
        )
    )

    assert result["ok"] is True, result
    entry = json.loads(path.read_text(encoding="utf-8"))["presets"]["float"]
    assert entry["params"][KEY] == 50
    assert type(entry["params"][KEY]) is int


def test_save_sequence_keeps_it_on_the_step_that_has_it(tmp_path) -> None:
    path = tmp_path / "read.mux16seq"
    result = asyncio.run(
        _preset_tools()["save_sequence"](
            {
                "name": "read",
                "steps": [
                    {"technique": "ca", "params": {}, "channels": [1]},
                    {
                        "technique": "ca",
                        "params": {KEY: 50, "acquisition_frac": 0.373},
                        "channels": [1],
                    },
                ],
                "path": str(path),
            }
        )
    )

    assert result["ok"] is True, result
    plain, averaged = json.loads(path.read_text(encoding="utf-8"))["steps"]
    assert KEY not in plain["params"]
    assert averaged["params"][KEY] == 50
    assert averaged["params"]["acquisition_frac"] == 0.373
    loaded = asyncio.run(
        _preset_tools()["load_sequence"]({"path": str(path)})
    )
    assert loaded["ok"] is True, loaded
    assert KEY not in loaded["steps"][0]["params"]
    assert loaded["steps"][1]["params"][KEY] == 50


@pytest.mark.parametrize("bad", [0, 1, -5, 2.5, True, "50", None], ids=repr)
def test_save_preset_refuses_a_wrong_value_and_writes_nothing(
    tmp_path, bad
) -> None:
    path = tmp_path / "wrong.mux16"
    result = asyncio.run(
        _preset_tools()["save_preset"](
            {
                "name": "wrong",
                "technique": "ca",
                "params": {KEY: bad},
                "channels": [1],
                "path": str(path),
            }
        )
    )

    assert result["ok"] is False
    assert "samples_per_point must be a whole number" in result["error"]
    assert not path.exists()


def test_save_preset_checks_it_against_the_presets_t_interval(
    tmp_path,
) -> None:
    path = tmp_path / "fast.mux16"
    result = asyncio.run(
        _preset_tools()["save_preset"](
            {
                "name": "fast",
                "technique": "ca",
                "params": {"t_interval": 0.05, KEY: 50},
                "channels": [1],
                "path": str(path),
            }
        )
    )

    assert result["ok"] is False
    assert "largest samples_per_point for this t_interval is 25" in (
        result["error"]
    )
    assert not path.exists()


def test_save_sequence_refuses_a_wrong_value_and_names_the_step(
    tmp_path,
) -> None:
    path = tmp_path / "wrong.mux16seq"
    result = asyncio.run(
        _preset_tools()["save_sequence"](
            {
                "name": "wrong",
                "steps": [
                    {"technique": "ca", "params": {}, "channels": [1]},
                    {
                        "technique": "ca",
                        "params": {KEY: 51},
                        "channels": [1],
                    },
                ],
                "path": str(path),
            }
        )
    )

    assert result["ok"] is False
    assert "step 2" in result["error"]
    assert "largest samples_per_point for this t_interval is 50" in (
        result["error"]
    )
    assert not path.exists()


@pytest.mark.parametrize("technique", ["lsv", "swv", "eis", "ca_alt_mux"])
def test_save_tools_refuse_it_for_other_techniques(
    tmp_path, technique: str
) -> None:
    preset_path = tmp_path / "other.mux16"
    sequence_path = tmp_path / "other.mux16seq"
    step = {"technique": technique, "params": {KEY: 50}, "channels": [1]}

    preset = asyncio.run(
        _preset_tools()["save_preset"](
            {"name": "other", **step, "path": str(preset_path)}
        )
    )
    sequence = asyncio.run(
        _preset_tools()["save_sequence"](
            {"name": "other", "steps": [step], "path": str(sequence_path)}
        )
    )

    assert preset["ok"] is False and sequence["ok"] is False
    assert "Unknown parameter" in preset["error"]
    assert "step 1" in sequence["error"]
    assert "Unknown parameter" in sequence["error"]
    assert not preset_path.exists() and not sequence_path.exists()


def test_a_ca_preset_without_it_is_saved_as_before(tmp_path) -> None:
    path = tmp_path / "plain.mux16"
    result = asyncio.run(
        _preset_tools()["save_preset"](
            {
                "name": "plain",
                "technique": "ca",
                "params": {"e_dc": 0.25},
                "channels": [1],
                "path": str(path),
            }
        )
    )

    assert result["ok"] is True, result
    assert KEY not in path.read_text(encoding="utf-8")
