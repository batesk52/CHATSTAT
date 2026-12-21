"""Range and status in the saved files, from data points built by hand.

Covers what the end-to-end test in ``tests/engine`` does not: the averaged
channel visit, a multi-scan CV (each scan's curve must get its own points'
metadata), and the incremental writer's frozen header.
"""

from __future__ import annotations

import csv
import json
import os
from datetime import datetime

import pytest

from src.data.exporters import (
    READING_METADATA_COLUMNS,
    CSVExporter,
    PsSessionExporter,
    reading_metadata_columns,
)
from src.data.incremental_writer import IncrementalCSVWriter
from src.data.models import DataPoint, MeasurementResult, visit_metadata


def _session(path: str) -> dict:
    with open(path, "rb") as handle:
        text = handle.read().decode("utf-16").replace("\ufeff", "")
    return json.loads(text)


def _rows(path: str) -> tuple[list[str], list[list[str]]]:
    with open(path, newline="", encoding="utf-8") as handle:
        rows = [
            r for r in csv.reader(handle)
            if not (r and r[0].startswith("#"))
        ]
    return rows[0], rows[1:]


# ---------------------------------------------------------------------------
# visit_metadata: several samples averaged into one point
# ---------------------------------------------------------------------------


def test_visit_on_one_range_keeps_it_and_combines_status() -> None:
    assert visit_metadata([2, 2, 2], [0, 4, 0]) == (2, 4)
    assert visit_metadata([1], [0]) == (1, 0)


def test_visit_across_a_range_switch_has_no_single_range() -> None:
    """No one index is true for it, so none is written."""
    assert visit_metadata([2, 2, 1], [0, 4, 0]) == (None, 4)


def test_visit_status_bits_of_all_samples_add_up() -> None:
    assert visit_metadata([0, 0, 0], [1, 2, 8]) == (0, 11)


def test_visit_without_metadata_stays_unknown() -> None:
    assert visit_metadata([None, None], [None, None]) == (None, None)
    # A status on one sample only is still reported.
    assert visit_metadata([None, None], [None, 4]) == (None, 4)


# ---------------------------------------------------------------------------
# Data points keep their old shape
# ---------------------------------------------------------------------------


def test_data_point_defaults_are_unknown() -> None:
    dp = DataPoint(timestamp=0.0, channel=1, variables={"current": 1e-9})

    assert dp.current_range is None
    assert dp.current_status is None
    assert dp.overload is False
    assert reading_metadata_columns([dp]) == []


def test_columns_appear_when_any_point_has_a_range_or_a_status() -> None:
    bare = DataPoint(0.0, 1, {"current": 1e-9})
    ranged = DataPoint(0.1, 1, {"current": 1e-9}, current_range=0)
    flagged = DataPoint(0.2, 1, {"current": 1e-9}, current_status=0)

    assert reading_metadata_columns([bare, ranged]) == READING_METADATA_COLUMNS
    assert reading_metadata_columns([bare, flagged]) == [
        "current_range", "current_status",
    ]


# ---------------------------------------------------------------------------
# CSV
# ---------------------------------------------------------------------------


def test_unknown_values_are_blank_cells(tmp_path) -> None:
    result = MeasurementResult(technique="ca", channels=[1], params={})
    result.add_point(
        DataPoint(0.0, 1, {"current": 2e-7}, current_range=2, current_status=0)
    )
    # An averaged visit across a switch: status known, range not.
    result.add_point(
        DataPoint(0.1, 1, {"current": 1e-7}, current_status=4)
    )
    result.add_point(
        DataPoint(0.2, 1, {"current": 9e-8}, current_range=1, current_status=0)
    )

    (path,) = CSVExporter().export_csv(result, str(tmp_path))
    header, rows = _rows(path)

    assert header == ["timestamp", "current", "current_range", "current_status"]
    assert [r[2:] for r in rows] == [["2", "0"], ["", "4"], ["1", "0"]]


def test_incremental_writer_writes_metadata_on_every_flush(tmp_path) -> None:
    writer = IncrementalCSVWriter()
    out = writer.start(
        technique="ca_alt_mux", params={}, device_info={}, channels=[1, 2],
        output_dir=str(tmp_path),
    )
    writer.flush_points([
        DataPoint(0.0, 1, {"current": 2e-7}, current_range=2, current_status=0),
        DataPoint(0.1, 2, {"current": 3e-7}, current_range=3, current_status=8),
    ])
    writer.flush_points([
        DataPoint(1.0, 1, {"current": 9e-8}, current_range=1, current_status=4),
    ])
    writer.finish()

    header, rows = _rows(os.path.join(out, "ch01.csv"))
    assert header[-2:] == ["current_range", "current_status"]
    assert [r[-2:] for r in rows] == [["2", "0"], ["1", "4"]]
    header2, rows2 = _rows(os.path.join(out, "ch02.csv"))
    assert [r[-2:] for r in rows2] == [["3", "8"]]


def test_incremental_writer_without_metadata_is_unchanged(tmp_path) -> None:
    writer = IncrementalCSVWriter()
    out = writer.start(
        technique="ca", params={}, device_info={}, channels=[1],
        output_dir=str(tmp_path),
    )
    writer.flush_points([DataPoint(0.0, 1, {"current": 2e-7})])
    writer.finish()

    header, rows = _rows(os.path.join(out, "ch01.csv"))
    assert header == ["timestamp", "current", "set_potential", "potential"]
    with open(os.path.join(out, "ch01.csv"), encoding="utf-8") as handle:
        assert "Reading metadata" not in handle.read()


def test_incremental_writer_adds_the_columns_when_metadata_starts_later(
    tmp_path,
) -> None:
    """A first batch without range or status must not drop later values."""
    writer = IncrementalCSVWriter()
    out = writer.start(
        technique="ca", params={"cr": "2u"}, device_info={}, channels=[1, 2],
        output_dir=str(tmp_path),
    )
    writer.flush_points([
        DataPoint(0.0, 1, {"current": 2e-7}),
        DataPoint(0.0, 2, {"current": 3e-7}),
    ])
    writer.flush_points([
        DataPoint(0.1, 1, {"current": 1.9e-7}, current_range=3, current_status=0),
    ])
    writer.flush_points([
        DataPoint(0.2, 1, {"current": 9e-8}, current_range=2, current_status=4),
        DataPoint(0.2, 2, {"current": 3e-7}),
    ])
    paths = writer.finish()

    path = os.path.join(out, "ch01.csv")
    header, rows = _rows(path)
    assert header == [
        "timestamp", "current", "set_potential", "potential",
        "current_range", "current_status",
    ]
    assert [r[0] for r in rows] == ["0.0", "0.1", "0.2"]
    assert [r[-2:] for r in rows] == [["", ""], ["3", "0"], ["2", "4"]]
    # One legend line, just before the closing "#", as when the first
    # batch carries the metadata.
    with open(path, encoding="utf-8") as handle:
        lines = handle.read().splitlines()
    legend = [i for i, ln in enumerate(lines) if ln.startswith("# Reading")]
    assert len(legend) == 1
    assert lines[legend[0] + 1] == "#"
    assert lines[0] == "# Technique: ca"

    # Channel 2 never sent metadata: written as before.
    header2, rows2 = _rows(os.path.join(out, "ch02.csv"))
    assert header2 == ["timestamp", "current", "set_potential", "potential"]
    assert len(rows2) == 2
    assert sorted(os.listdir(out)) == ["ch01.csv", "ch02.csv"]
    assert len(paths) == 2


def test_a_failed_rewrite_keeps_the_file_and_the_run_going(
    tmp_path, monkeypatch,
) -> None:
    import src.data.incremental_writer as incremental_writer

    tried: list[str] = []

    def locked_replace(src: str, dst: str) -> None:
        tried.append(src)
        raise OSError("file locked")

    monkeypatch.setattr(incremental_writer.os, "replace", locked_replace)
    writer = IncrementalCSVWriter()
    out = writer.start(
        technique="ca", params={}, device_info={}, channels=[1],
        output_dir=str(tmp_path),
    )
    writer.flush_points([DataPoint(0.0, 1, {"current": 2e-7})])
    writer.flush_points([
        DataPoint(0.1, 1, {"current": 1.9e-7}, current_range=3, current_status=0),
    ])
    writer.flush_points([
        DataPoint(0.2, 1, {"current": 9e-8}, current_range=2, current_status=4),
    ])
    writer.finish()
    monkeypatch.undo()

    header, rows = _rows(os.path.join(out, "ch01.csv"))
    assert header == ["timestamp", "current", "set_potential", "potential"]
    assert [r[0] for r in rows] == ["0.0", "0.1", "0.2"]
    assert len(tried) == 1  # not tried again on the next batch
    assert os.listdir(out) == ["ch01.csv"]


# ---------------------------------------------------------------------------
# .pssession: a CV with two scans
# ---------------------------------------------------------------------------


def _two_scan_cv() -> MeasurementResult:
    result = MeasurementResult(
        technique="cv",
        start_time=datetime(2026, 12, 21, 9, 0, 0),
        params={"n_scans": 2, "cr": "16u"},
        channels=[5],
    )
    # Scan 1 on range 4, scan 2 on range 3 with a flag on its last point.
    plan = [
        (0.0, 1e-6, 4, 0), (0.1, 2e-6, 4, 0), (0.2, 3e-6, 4, 8),
        (0.0, 1e-7, 3, 0), (0.1, 2e-7, 3, 0), (0.2, 1e-7, 3, 4),
    ]
    for idx, (potential, current, range_id, status) in enumerate(plan):
        result.add_point(
            DataPoint(
                timestamp=idx * 0.1,
                channel=5,
                variables={"set_potential": potential, "current": current},
                current_range=range_id,
                current_status=status,
            )
        )
    return result


def test_each_cv_scan_gets_its_own_points_metadata(tmp_path) -> None:
    path = PsSessionExporter().export_pssession(
        _two_scan_cv(), str(tmp_path / "cv.pssession")
    )
    first, second = _session(path)["Measurements"][0]["Curves"]

    assert first["CurrentRangeIds"] == [4, 4, 4]
    assert first["CurrentStatusBits"] == [0, 0, 8]
    assert second["CurrentRangeIds"] == [3, 3, 3]
    assert second["CurrentStatusBits"] == [0, 0, 4]
    # PSTrace codes: range 4 (15.63 uA) is 12, range 3 (7.81 uA) is 11;
    # overload warning is 3, underload is 2.
    assert [
        (r["C"], r["S"]) for r in first["YAxisDataArray"]["DataValues"]
    ] == [(12, 0), (12, 0), (12, 3)]
    assert [
        (r["C"], r["S"]) for r in second["YAxisDataArray"]["DataValues"]
    ] == [(11, 0), (11, 0), (11, 2)]
    assert second["YAxisDataArray"]["DataValues"][2]["V"] == pytest.approx(0.1)


def test_potential_readings_are_untouched(tmp_path) -> None:
    path = PsSessionExporter().export_pssession(
        _two_scan_cv(), str(tmp_path / "cv.pssession")
    )
    first = _session(path)["Measurements"][0]["Curves"][0]

    assert first["XAxisDataArray"]["DataValues"] == [
        {"V": 0.0, "S": 0, "R": 7},
        {"V": 0.1, "S": 0, "R": 7},
        {"V": 0.2, "S": 0, "R": 7},
    ]


def test_a_point_with_unknown_range_keeps_the_old_code(tmp_path) -> None:
    result = MeasurementResult(technique="ca", channels=[1], params={})
    result.add_point(
        DataPoint(0.0, 1, {"current": 2e-7}, current_range=2, current_status=0)
    )
    result.add_point(DataPoint(0.1, 1, {"current": 1e-7}, current_status=4))

    path = PsSessionExporter().export_pssession(
        result, str(tmp_path / "ca.pssession")
    )
    (curve,) = _session(path)["Measurements"][0]["Curves"]

    assert curve["CurrentRangeIds"] == [2, None]
    assert curve["CurrentStatusBits"] == [0, 4]
    assert [
        (r["C"], r["S"]) for r in curve["YAxisDataArray"]["DataValues"]
    ] == [(10, 0), (3, 2)]
