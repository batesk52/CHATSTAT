"""``mains_hz`` on the run tools, and the window's switch for agent runs.

Called through the registry and dispatch on the mock engine, as the dock's
agent and an MCP client do. No instrument is involved.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from src.agent.engine_adapter import EngineAdapter, build_technique_config
from src.agent.mock_engine import MockConnection, MockMeasurementEngine
from src.agent.tools import build_registry, build_tool_defs
from src.data.exporters import CSVExporter, PsSessionExporter
from src.data.models import MeasurementResult
from src.techniques.scripts import technique_params
from tests.agent.test_ca_acquisition_frac_tool import (
    _call,
    _preset_tools,
    _registry,
)
from tests.agent.test_mains_ripple import _cv

_RUN = {"channels": [1], "e_step": 0.005, "scan_rate": 0.1}


def _refused(tool_input: dict, tool: str = "run_cv") -> str:
    """Run a request that must be refused; return the message."""
    registry, engine = _registry()
    started: list = []
    engine.measurement_finished.connect(started.append)

    result = _call(registry, tool, tool_input)

    assert result["ok"] is False
    assert started == []
    return result["error"]


def _with_switch(mains_hz) -> object:
    """A registry of a window whose switch is set to *mains_hz*."""
    _registry()  # the application and the bridge
    connection = MockConnection()
    connection.connect("MOCK1")
    return build_registry(
        EngineAdapter(MockMeasurementEngine(), connection),
        mains_switch=lambda: mains_hz,
    )


def _definition(tool: str) -> dict:
    return {d["name"]: d for d in build_tool_defs()}[tool]


@pytest.mark.parametrize("tool", ["run_cv", "run_ca", "run_swv", "run_dpv"])
def test_the_schema_offers_it_and_does_not_require_it(tool: str) -> None:
    schema = _definition(tool)["input_schema"]
    text = schema["properties"]["mains_hz"]["description"]

    assert schema["properties"]["mains_hz"]["enum"] == [0, 50, 60]
    assert "mains_hz" not in schema.get("required", [])
    assert "always tell the user" in text
    assert "The switch in the window then shows" in text
    assert "stays there for every later run" in text
    assert "That holds for 0 too" in text
    json.dumps(schema)


def test_the_cv_description_says_what_a_caller_needs_to_know() -> None:
    text = _definition("run_cv")["description"]
    mains = _definition("run_cv")["input_schema"]["properties"]["mains_hz"]

    assert "SLOW wave" in text and "mains_hz=60" in text
    assert "not that it is absent" in text
    assert "charging current" in mains["description"]
    assert "only between CVs with the same share" in mains["description"]
    assert "46 nA of hum to under 1 nA" in mains["description"]
    assert "mains_hz" not in _definition("run_eis")["input_schema"]["properties"]


def test_a_cv_runs_with_the_settings_that_cancel_it() -> None:
    registry, _ = _registry()
    result = _call(registry, "run_cv", {**_RUN, "bw_hz": 10, "mains_hz": 60})

    assert result["ok"] is True, result
    assert result["params"]["acquisition_frac"] == 0.386
    assert "mains_hz" not in result["params"]
    done = result["mains_cancelling"]
    assert done["cancelled"] is True and done["set_by"] == "mains_hz"
    assert done["changed"] == {
        "acquisition_frac": {"asked": None, "used": 0.386},
    }
    cycles = result["measuring_share"]["mains_cycles"]
    assert cycles["60"] == pytest.approx(1, abs=1e-3)


def test_the_share_is_no_setting_of_run_cv() -> None:
    schema = _definition("run_cv")["input_schema"]
    assert "acquisition_frac" not in schema["properties"]

    for extra in ({}, {"mains_hz": 60}, {"mains_hz": 0}):
        message = _refused({**_RUN, **extra, "acquisition_frac": 0.386})
        assert "Unknown parameter(s) for technique 'cv'" in message
        assert "give the run mains_hz" in message


@pytest.mark.parametrize(
    ("tool", "asked", "changed"),
    [
        ("run_ca", {"t_run": 1.0}, {"samples_per_point": 50}),
        ("run_swv", {"frequency": 29.0}, {"frequency": 30.0}),
    ],
)
def test_ca_and_swv_take_it_too(tool: str, asked: dict, changed: dict) -> None:
    registry, _ = _registry()
    result = _call(registry, tool, {"channels": [1], **asked, "mains_hz": 60})

    assert result["ok"] is True, result
    used = {k: v["used"] for k, v in result["mains_cancelling"]["changed"].items()}
    assert used == changed
    assert result["params"].items() >= changed.items()


@pytest.mark.parametrize(
    "extra",
    [{}, {"mains_hz": None}, {"mains_hz": 0}, {"acquisition_frac": None}],
    ids=repr,
)
def test_without_it_nothing_is_set(extra: dict) -> None:
    registry, _ = _registry()
    result = _call(registry, "run_cv", {**_RUN, **extra})

    assert result["ok"] is True, result
    assert "acquisition_frac" not in result["params"]
    assert "measuring_share" not in result
    # Asked for with 0 there is nothing to add; left out, the switch is off.
    if extra.get("mains_hz") == 0:
        assert "mains_cancelling" not in result
    else:
        off = result["mains_cancelling"]
        assert off["cancelled"] is False and off["mains_hz"] == 0
        assert off["set_by"] == "the window's switch" and off["changed"] == {}
        assert "is off" in off["note"]


@pytest.mark.parametrize("bad", [55, -60, 120, True, "60", 60.5], ids=repr)
def test_another_frequency_is_refused(bad) -> None:
    assert "mains_hz must be one of [0, 50, 60]" in _refused(
        {**_RUN, "mains_hz": bad}
    )


def test_both_together_are_refused() -> None:
    assert "Give mains_hz or samples_per_point, not both" in _refused(
        {"channels": [1], "mains_hz": 60, "samples_per_point": 50}, "run_ca"
    )


def test_a_run_that_cannot_be_helped_is_refused_with_what_would_do() -> None:
    message = _refused({**_RUN, "e_step": 0.002, "mains_hz": 60})
    assert "21.5 ms" in message and "V/s or less at this e_step" in message
    assert "Nothing was run" in message

    message = _refused({"channels": [1], "mains_hz": 60}, "run_swv")
    assert "15 Hz or 30 Hz" in message


def test_the_window_s_switch_applies_and_is_reported() -> None:
    result = _call(_with_switch(60), "run_cv", dict(_RUN))

    assert result["params"]["acquisition_frac"] == 0.386
    assert result["mains_cancelling"]["set_by"] == "the window's switch"


def test_the_request_wins_over_the_switch() -> None:
    registry = _with_switch(60)

    plain = _call(registry, "run_cv", {**_RUN, "mains_hz": 0})
    other = _call(registry, "run_ca", {"channels": [1], "t_run": 1.0,
                                       "t_interval": 0.02, "mains_hz": 50})

    assert "acquisition_frac" not in plain["params"]
    assert "mains_cancelling" not in plain
    assert other["mains_cancelling"]["mains_hz"] == 50


def test_the_switch_never_stops_a_run_it_cannot_help() -> None:
    result = _call(_with_switch(60), "run_swv", {"channels": [1]})

    assert result["ok"] is True, result
    assert result["params"]["frequency"] == 25
    assert result["mains_cancelling"]["cancelled"] is False
    assert "30 Hz" in result["mains_cancelling"]["note"]


def test_the_summary_reports_the_hum_and_where_it_shows() -> None:
    result = _cv(hum_a=100e-9)
    config = build_technique_config(
        "cv", {**result.params, "channels": [1]}
    )

    summary = EngineAdapter._summarize(result, config)  # noqa: SLF001

    assert summary["noise_ok"] is False
    assert summary["noise"]["1"]["mains"]["60"]["verdict"] == "elevated"
    assert summary["mains_folding"]["60"] == pytest.approx(2.05, abs=0.01)
    assert "mains_hz=60" in summary["noise_note"]
    json.dumps(summary)


def test_a_cv_preset_or_sequence_with_a_share_is_refused(tmp_path) -> None:
    tools = _preset_tools()
    preset, sequence = tmp_path / "cv.mux16", tmp_path / "cv.mux16seq"
    step = {
        "technique": "cv", "channels": [1],
        "params": {"e_step": 0.005, "acquisition_frac": 0.386},
    }

    saved = asyncio.run(
        tools["save_preset"]({"name": "cv", **step, "path": str(preset)})
    )
    saved_steps = asyncio.run(
        tools["save_sequence"](
            {"name": "cv", "steps": [step], "path": str(sequence)}
        )
    )

    for answer, path in ((saved, preset), (saved_steps, sequence)):
        assert answer["ok"] is False and not path.exists()
        assert "Unknown parameter(s) for technique 'cv'" in json.dumps(answer)


@pytest.mark.parametrize("share", [None, 0.386])
def test_the_files_name_the_share_only_when_set(tmp_path, share) -> None:
    result: MeasurementResult = _cv(n_scans=1, share=share)
    CSVExporter().export_csv(result, str(tmp_path / "csv"))
    session = tmp_path / "run.pssession"
    PsSessionExporter().export_pssession(result, str(session))

    csv = "".join(
        p.read_text(encoding="utf-8") for p in (tmp_path / "csv").rglob("*.csv")
    )
    block = session.read_text(encoding="utf-16")
    assert ("acquisition_frac=0.386" in csv) is (share is not None)
    assert ("ACQUISITION_FRAC=" in block) is (share is not None)


@pytest.mark.parametrize(
    ("extra", "told"), [({"mains_hz": 60}, 60), ({"mains_hz": 0}, 0), ({}, None)]
)
def test_the_window_is_told_what_the_request_gave(extra: dict, told) -> None:
    """Left out, the switch decided, and it already shows that."""
    _registry()  # the application and the bridge
    connection = MockConnection()
    connection.connect("MOCK1")
    seen: list = []
    registry = build_registry(
        EngineAdapter(
            MockMeasurementEngine(), connection, on_agent_run_started=seen.append
        ),
        mains_switch=lambda: 50,
    )

    result = _call(registry, "run_cv", {**_RUN, **extra})

    assert result["ok"] is True, result
    assert [config.mains_hz for config in seen] == [told]


def test_an_eis_says_nothing_about_a_switch_it_does_not_use() -> None:
    for switch in (None, 60):
        result = _call(_with_switch(switch), "run_eis", {"channels": [1]})
        assert result["ok"] is True, result
        assert "mains_cancelling" not in result


def test_a_ca_with_its_own_share_gets_no_fast_samples() -> None:
    asked = {"channels": [1], "t_run": 1.0, "acquisition_frac": 0.373}

    for registry, extra in (
        (_with_switch(60), {}), (_registry()[0], {"mains_hz": 60})
    ):
        result = _call(registry, "run_ca", {**asked, **extra})
        assert result["ok"] is True, result
        assert result["params"]["acquisition_frac"] == 0.373
        assert "samples_per_point" not in result["params"]
        done = result["mains_cancelling"]
        assert done["cancelled"] is True and done["changed"] == {}

    other = {**asked, "acquisition_frac": 0.9}
    result = _call(_with_switch(60), "run_ca", other)
    assert result["ok"] is True, result
    assert "samples_per_point" not in result["params"]
    assert result["mains_cancelling"]["cancelled"] is False
    message = _refused({**other, "mains_hz": 60}, "run_ca")
    assert "acquisition_frac of 0.9" in message and "Nothing was run" in message


def test_a_ca_between_two_microseconds_runs_as_asked() -> None:
    asked = {"channels": [1], "t_run": 1.0, "t_interval": 0.0333333}
    result = _call(_with_switch(60), "run_ca", asked)

    assert result["ok"] is True, result
    assert "samples_per_point" not in result["params"]
    assert "Use 0.033333 s." in result["mains_cancelling"]["note"]
    assert "Use 0.033333 s." in _refused({**asked, "mains_hz": 60}, "run_ca")


def test_the_run_carries_what_was_asked_beside_what_ran() -> None:
    _registry()  # the application and the bridge
    connection = MockConnection()
    connection.connect("MOCK1")
    seen: list = []
    registry = build_registry(
        EngineAdapter(
            MockMeasurementEngine(), connection, on_agent_run_started=seen.append
        ),
        mains_switch=lambda: 60,
    )
    asked = {"t_run": 1.0, "t_interval": 0.1, "bw_hz": 40}

    result = _call(registry, "run_ca", {"channels": [1], **asked})
    _call(registry, "run_ca", {"channels": [1], **asked, "mains_hz": 0})

    ran, plain = seen
    changed = {"samples_per_point": 50, "bw_hz": 400}
    assert ran.asked_params == {**technique_params("ca"), **asked}
    assert ran.params == {**ran.asked_params, **changed}
    assert result["params"].items() >= changed.items()  # and so do the files
    assert plain.asked_params is None and plain.params["bw_hz"] == 40
