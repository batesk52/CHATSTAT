"""``mains_hz`` and ``acquisition_frac`` on the ``run_cv`` tool.

Called through the registry and dispatch on the mock engine, as the dock's
agent and an MCP client do. No instrument is involved.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from src.agent.engine_adapter import EngineAdapter, build_technique_config
from src.agent.tools import build_tool_defs
from src.data.exporters import CSVExporter, PsSessionExporter
from src.data.models import MeasurementResult
from tests.agent.test_ca_acquisition_frac_tool import (
    _call,
    _preset_tools,
    _registry,
)
from tests.agent.test_mains_ripple import _cv

_RUN = {"channels": [1], "e_step": 0.005, "scan_rate": 0.1}


def _refused(tool_input: dict) -> str:
    """Run a request that must be refused; return the message."""
    registry, engine = _registry()
    started: list = []
    engine.measurement_finished.connect(started.append)

    result = _call(registry, "run_cv", tool_input)

    assert result["ok"] is False
    assert started == []
    return result["error"]


def test_the_schema_offers_both_and_requires_neither() -> None:
    definition = {d["name"]: d for d in build_tool_defs()}["run_cv"]
    schema = definition["input_schema"]

    assert schema["properties"]["mains_hz"]["enum"] == [50, 60]
    assert schema["properties"]["acquisition_frac"]["type"] == "number"
    assert "required" not in schema
    json.dumps(definition)


def test_the_descriptions_say_what_a_caller_needs_to_know() -> None:
    definition = {d["name"]: d for d in build_tool_defs()}["run_cv"]
    text = definition["description"]
    mains = definition["input_schema"]["properties"]["mains_hz"]["description"]

    assert "SLOW wave" in text
    assert "mains_hz=60" in text
    assert "not that it is absent" in text
    # What it changes in the curve, and what has not been checked.
    assert "charging current" in mains
    assert "only between CVs with the same share" in mains
    assert "has not been measured on the instrument yet" in mains


@pytest.mark.parametrize(("mains_hz", "share"), [(60, 0.386), (50, 0.4632)])
def test_mains_hz_sets_the_share(mains_hz: int, share: float) -> None:
    registry, _ = _registry()
    result = _call(registry, "run_cv", {**_RUN, "mains_hz": mains_hz})

    assert result["ok"] is True, result
    assert result["params"]["acquisition_frac"] == share
    assert "mains_hz" not in result["params"]
    cycles = result["measuring_share"]["mains_cycles"][str(mains_hz)]
    assert cycles == pytest.approx(1.0, abs=0.001)


def test_it_uses_the_default_step_and_scan_rate_when_none_is_given() -> None:
    registry, _ = _registry()
    result = _call(registry, "run_cv", {"channels": [1], "mains_hz": 60})

    # 10 mV at 100 mV/s: a point every 102.1 ms, two cycles.
    assert result["params"]["acquisition_frac"] == pytest.approx(0.3657)
    assert result["measuring_share"]["mains_cycles"]["60"] == pytest.approx(
        2.0, abs=0.001
    )


@pytest.mark.parametrize(
    "extra",
    [{}, {"mains_hz": None}, {"acquisition_frac": None}],
    ids=["left out", "mains_hz null", "share null"],
)
def test_without_it_nothing_is_set(extra: dict) -> None:
    registry, _ = _registry()
    result = _call(registry, "run_cv", {**_RUN, **extra})

    assert result["ok"] is True, result
    assert "acquisition_frac" not in result["params"]
    assert "measuring_share" not in result


def test_a_share_can_be_given_as_a_number() -> None:
    registry, _ = _registry()
    result = _call(registry, "run_cv", {**_RUN, "acquisition_frac": 0.3})

    assert result["params"]["acquisition_frac"] == 0.3
    assert result["measuring_share"]["mains_cycles"]["60"] == pytest.approx(
        0.777, abs=0.001
    )


@pytest.mark.parametrize("bad", [55, 0, -60, 120, True, "60", 60.5], ids=repr)
def test_another_frequency_is_refused(bad) -> None:
    assert "mains_hz must be one of [50, 60]" in _refused(
        {**_RUN, "mains_hz": bad}
    )


def test_both_together_are_refused() -> None:
    message = _refused({**_RUN, "mains_hz": 60, "acquisition_frac": 0.3})

    assert "not both" in message


def test_a_point_too_short_for_a_cycle_is_refused() -> None:
    message = _refused({**_RUN, "e_step": 0.002, "mains_hz": 60})

    assert "21.5 ms" in message
    assert "V/s or less at this e_step" in message
    assert "Nothing was run" in message


def test_a_wrong_scan_rate_is_named() -> None:
    assert "scan_rate" in _refused({**_RUN, "scan_rate": 0, "mains_hz": 60})


def test_the_other_run_tools_do_not_take_mains_hz() -> None:
    registry, _ = _registry()
    result = _call(
        registry, "run_ca", {"channels": [1], "t_run": 1.0, "mains_hz": 60}
    )

    assert result["ok"] is False
    assert "Unknown parameter" in result["error"]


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


def test_a_saved_cv_preset_and_sequence_keep_the_share(tmp_path) -> None:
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

    assert saved["ok"] is True and saved_steps["ok"] is True
    loaded = asyncio.run(tools["load_preset"]({"path": str(preset)}))
    steps = asyncio.run(tools["load_sequence"]({"path": str(sequence)}))
    assert '"acquisition_frac": 0.386' in json.dumps(loaded)
    assert '"acquisition_frac": 0.386' in json.dumps(steps)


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
