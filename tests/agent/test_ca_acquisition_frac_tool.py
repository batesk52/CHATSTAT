"""``acquisition_frac`` on the ``run_ca`` tool.

The tool is called through the registry and dispatch on the mock engine,
as the dock's agent and an MCP client call it. No instrument is involved,
so these tests say nothing about the effect of the fraction on a read.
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

# ---------------------------------------------------------------------------
# The tool definition
# ---------------------------------------------------------------------------


def test_run_ca_schema_offers_it_and_only_run_cv_does_too() -> None:
    defs = {d["name"]: d for d in build_tool_defs()}

    schema = defs["run_ca"]["input_schema"]
    prop = schema["properties"]["acquisition_frac"]
    assert prop["type"] == "number"
    assert "acquisition_frac" not in schema.get("required", [])
    assert "acquisition_frac" in defs["run_ca"]["description"]
    for name, definition in defs.items():
        if name not in ("run_ca", "run_cv"):
            properties = definition["input_schema"].get("properties", {})
            assert "acquisition_frac" not in properties, name


def test_the_description_says_what_a_caller_needs_to_know() -> None:
    defs = {d["name"]: d for d in build_tool_defs()}
    text = defs["run_ca"]["input_schema"]["properties"]["acquisition_frac"][
        "description"
    ]

    # What it is, its limits and the default when left out.
    assert "Share of each sampling interval" in text
    assert "greater than 0 and less than 1" in text
    assert "default, 0.25" in text
    # The factor measured on the instrument (2026-12-27) and the two
    # values it gives for 60 Hz mains at a 0.1 s interval.
    assert "0.893" in text
    assert "0.373 gives two whole cycles" in text
    assert "0.1866 gives one cycle" in text
    # One third is named as a value that is not whole cycles.
    assert "0.3333 gives 29.8 ms" in text
    assert "0.3333 gives 33.3 ms" not in text
    # The manual's warning, and how to check for it.
    assert "miss its sample times" in text
    assert "timing_not_met" in text
    # What is shown, and what is not.
    assert "On a dry strip" in text
    assert "in buffer at t_interval 0.04835, 0.386 left 1 nA" in text
    assert "not been measured at other intervals or with 50 Hz mains" in text
    json.dumps(defs["run_ca"])


# ---------------------------------------------------------------------------
# From tool arguments to a run configuration
# ---------------------------------------------------------------------------


def test_config_from_agent_arguments() -> None:
    assert "acquisition_frac" not in build_technique_config("ca", {}).params
    given = build_technique_config("ca", {"acquisition_frac": 0.3333})
    assert given.params["acquisition_frac"] == 0.3333
    third = build_technique_config("ca", {"acquisition_frac": 1 / 3})
    assert third.params["acquisition_frac"] == 0.333333


@pytest.mark.parametrize(
    "bad", [0, 1, -0.2, 1.5, True, "0.3333", float("nan")], ids=repr
)
def test_config_refuses_a_value_outside_zero_to_one(bad) -> None:
    with pytest.raises(ValueError, match="acquisition_frac must be a number"):
        build_technique_config("ca", {"acquisition_frac": bad})


@pytest.mark.parametrize("technique", ["lsv", "swv", "eis", "ca_alt_mux"])
def test_config_refuses_it_for_other_techniques(technique: str) -> None:
    with pytest.raises(ValueError, match="Unknown parameter"):
        build_technique_config(technique, {"acquisition_frac": 0.3333})


def test_the_unknown_parameter_message_lists_it_for_ca() -> None:
    with pytest.raises(ValueError) as caught:
        build_technique_config("ca", {"acquisition_fraction": 0.3333})

    message = str(caught.value)
    assert "Unknown parameter" in message
    assert "'acquisition_frac'" in message.split("Allowed parameters:")[1]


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


def test_run_ca_tool_takes_the_fraction_and_reports_it() -> None:
    registry, _ = _registry()
    result = _call(
        registry,
        "run_ca",
        {"channels": [1], "e_dc": 0.1, "t_run": 1.0, "cr": "2u",
         "acquisition_frac": 0.3333},
    )

    assert result["ok"] is True, result
    assert result["params"]["acquisition_frac"] == 0.3333


def test_run_ca_tool_left_out_and_null_mean_not_set() -> None:
    registry, _ = _registry()
    plain = _call(registry, "run_ca", {"channels": [1], "t_run": 1.0})
    null = _call(
        registry, "run_ca",
        {"channels": [1], "t_run": 1.0, "acquisition_frac": None},
    )

    assert plain["ok"] is True and null["ok"] is True
    assert "acquisition_frac" not in plain["params"]
    assert "acquisition_frac" not in null["params"]


@pytest.mark.parametrize(
    "bad", [0, 1, 1.0, -0.25, 2, "0.3333", True], ids=repr
)
def test_run_ca_tool_refuses_a_wrong_value_and_runs_nothing(bad) -> None:
    registry, engine = _registry()
    started: list = []
    engine.measurement_finished.connect(started.append)

    result = _call(
        registry, "run_ca",
        {"channels": [1], "t_run": 1.0, "acquisition_frac": bad},
    )

    assert result["ok"] is False
    assert "acquisition_frac must be a number" in result["error"]
    assert "greater than 0 and less than 1" in result["error"]
    assert started == []


def test_other_run_tools_refuse_the_parameter() -> None:
    registry, _ = _registry()
    result = _call(
        registry, "run_swv", {"channels": [1], "acquisition_frac": 0.3333}
    )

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
                "params": {"e_dc": 0.25, "acquisition_frac": 0.3333},
                "channels": [1],
                "path": str(path),
            }
        )
    )

    assert result["ok"] is True, result
    entry = json.loads(path.read_text(encoding="utf-8"))["presets"]["read"]
    assert entry["params"]["acquisition_frac"] == 0.3333
    assert entry["params"]["e_dc"] == 0.25
    loaded = asyncio.run(_preset_tools()["load_preset"]({"path": str(path)}))
    assert loaded["ok"] is True, loaded
    (preset,) = loaded["presets"]
    assert preset["params"]["acquisition_frac"] == 0.3333
    # The loaded preset builds the run with the one extra line.
    config = build_technique_config(
        "ca", {**preset["params"], "channels": preset["channels"]}
    )
    script = generate("ca", dict(config.params), config.channels)
    assert script.count("set_acquisition_frac 333300u") == 1


def test_save_preset_stores_the_value_the_script_carries(tmp_path) -> None:
    path = tmp_path / "third.mux16"
    result = asyncio.run(
        _preset_tools()["save_preset"](
            {
                "name": "third",
                "technique": "ca",
                "params": {"acquisition_frac": 1 / 3},
                "channels": [1],
                "path": str(path),
            }
        )
    )

    assert result["ok"] is True, result
    entry = json.loads(path.read_text(encoding="utf-8"))["presets"]["third"]
    assert entry["params"]["acquisition_frac"] == 0.333333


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
                        "params": {"acquisition_frac": 0.3333},
                        "channels": [1],
                    },
                ],
                "path": str(path),
            }
        )
    )

    assert result["ok"] is True, result
    plain, with_frac = json.loads(path.read_text(encoding="utf-8"))["steps"]
    assert "acquisition_frac" not in plain["params"]
    assert with_frac["params"]["acquisition_frac"] == 0.3333
    loaded = asyncio.run(
        _preset_tools()["load_sequence"]({"path": str(path)})
    )
    assert loaded["ok"] is True, loaded
    assert "acquisition_frac" not in loaded["steps"][0]["params"]
    assert loaded["steps"][1]["params"]["acquisition_frac"] == 0.3333


@pytest.mark.parametrize(
    "bad", [0, 1, -0.2, 1.5, True, "0.3333", None], ids=repr
)
def test_save_preset_refuses_a_wrong_value_and_writes_nothing(
    tmp_path, bad
) -> None:
    path = tmp_path / "wrong.mux16"
    result = asyncio.run(
        _preset_tools()["save_preset"](
            {
                "name": "wrong",
                "technique": "ca",
                "params": {"acquisition_frac": bad},
                "channels": [1],
                "path": str(path),
            }
        )
    )

    assert result["ok"] is False
    assert "acquisition_frac must be a number" in result["error"]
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
                        "params": {"acquisition_frac": 1.5},
                        "channels": [1],
                    },
                ],
                "path": str(path),
            }
        )
    )

    assert result["ok"] is False
    assert "step 2" in result["error"]
    assert "acquisition_frac must be a number" in result["error"]
    assert not path.exists()


@pytest.mark.parametrize("technique", ["lsv", "swv", "eis", "ca_alt_mux"])
def test_save_tools_refuse_it_for_other_techniques(
    tmp_path, technique: str
) -> None:
    preset_path = tmp_path / "other.mux16"
    sequence_path = tmp_path / "other.mux16seq"
    step = {
        "technique": technique,
        "params": {"acquisition_frac": 0.3333},
        "channels": [1],
    }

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
    assert "acquisition_frac" not in path.read_text(encoding="utf-8")
