"""Offline regression coverage for observation QC, vertical scope and exports."""
import base64
from io import BytesIO
import json
from xml.etree import ElementTree
from zipfile import ZipFile

import numpy as np
import pandas as pd
import pytest

from api.core import Session
from api.observations import _analyze, _charts, _export, _import
from modules import analysis_service, data_quality, dataset
from modules.observation_validity import analysis_frame, pressure_level_mask


def _day(**changes):
    return pd.DataFrame(dict(timestamp=pd.date_range("2026-07-01", periods=24, freq="h"),
                             station_id="A", temperature=20., pressure=1000., humidity=50.,
                             wind_speed=2., precipitation=0., weather_code=0., visibility=10.) | changes)


def _import_day(frame):
    session = Session(offline=True)
    result = _import(session, dict(kind="file", filename="sample.csv", column=None,
                                   content=frame.to_csv(index=False).encode()))
    return session, json.loads(result.body)


def _word(session, style):
    preview = json.loads(_export(session, dict(action="preview", style=style)).body)
    doc = _export(session, dict(action="word", token=preview["token"])).body
    with ZipFile(BytesIO(doc)) as files:
        return "".join(ElementTree.fromstring(files.read("word/document.xml")).itertext())


def test_bad_temperature_remains_in_csv_only_and_does_not_trigger_an_event():
    session, summary = _import_day(_day(temperature=[20.] * 23 + [9999.]))
    issue, = summary["issues"]
    assert issue["excluded"] and issue["field"] == "temperature" and issue["count"] == 1
    assert summary["score"] < 90
    stats = json.loads(_charts(session, {"mode": "stats"}).body)
    rows = stats["tables"][0]["data"]
    key = stats["fields"]["temperature"]
    assert [rows[i][key] for i in (0, 1, -1)] == [23, 20, 20]
    assert any("置空" in note for note in stats["notes"])
    board = json.loads(_charts(session, {"mode": "dashboard"}).body)
    assert board["analysis"]["score"] == summary["score"]
    assert board["analysis"]["status"] == "partial" and not board["analysis"]["warnings"]
    y = board["figures"][0]["data"][0]["y"]
    values = (np.frombuffer(base64.b64decode(y["bdata"]), dtype=y["dtype"])
              if isinstance(y, dict) else np.asarray(y, dtype=float))
    np.testing.assert_equal(values, [20.] * 23 + [np.nan])
    for style in ("professional", "plain"):
        text = _word(session, style)
        assert "9999" not in text and "435.79" not in text and "436℃" not in text
        assert "置空" in text and "20" in text
    raw = pd.read_csv(BytesIO(_export(session, {"action": "observations"}).body))
    assert raw.temperature.iloc[-1] == session.df.temperature.iloc[-1] == 9999


def test_hard_errors_are_cell_local_and_suspect_extremes_are_retained():
    invalid = dict(temperature="bad", humidity=-1, pressure=100000, wind_speed=-3,
                   wind_direction=361, cloud_cover=12, visibility=9999, precipitation=32766,
                   weather_code=95.5, pm25=float("inf"))
    raw = _day(**invalid, note="original")
    before = raw.copy()
    cleaned = analysis_frame(raw)
    assert cleaned[list(invalid)].isna().all().all()
    assert cleaned.note.equals(raw.note) and cleaned.timestamp.equals(raw.timestamp)
    pd.testing.assert_frame_equal(raw, before)
    result = analysis_service.analyze_observations(raw)
    assert result["status"] == "unavailable" and not result["warnings"]
    assert analysis_service.analyze_observations(raw[["temperature"]])["score"] == 0

    extremes = _day(temperature=56., pressure=999., wind_speed=85., precipitation=600.)
    issues = data_quality.collect_issues(extremes)
    assert {i["field"] for i in issues} == {"temperature", "wind_speed", "precipitation"}
    assert all(i["severity"] == "warning" and not i["excluded"] and "仍参与分析" in i["detail"]
               for i in issues)
    pd.testing.assert_frame_equal(analysis_frame(extremes), extremes)


def test_pressure_level_keeps_statistics_but_cannot_issue_ground_advice():
    session, summary = _import_day(_day(temperature=-60., wind_speed=90., pressure_level_hpa=300,
                                        pressure=300.))
    assert summary["score"] == 100 and "气压层" in summary["method"]
    stats = json.loads(_charts(session, {"mode": "stats"}).body)
    assert stats["tables"][0]["data"][1][stats["fields"]["temperature"]] == -60.
    board = json.loads(_charts(session, {"mode": "dashboard"}).body)
    analysis = board["analysis"]
    assert analysis["status"] == "unavailable"
    assert analysis["warnings"] == analysis["public"] == analysis["agriculture"] == []
    assert any("气压层" in note for note in board["notes"])
    for style in ("professional", "plain"):
        text = _word(session, style)
        assert "气压层" in text
        assert not any(word in text for word in ("大风红色", "霜冻橙色", "紧急抢收"))


def test_mixed_levels_are_independent_for_duplicates_and_events():
    ground = _day(temperature=42.)
    upper = _day(temperature=-60., wind_speed=90., pressure_level_hpa=300)
    combined = pd.concat([ground, upper, upper.assign(pressure_level_hpa=500)], ignore_index=True)
    session, summary = _import_day(combined)
    assert summary["issues"] == []
    result = _analyze(session, session.df)
    assert result["status"] == "partial"
    assert [item["type"] for item in result["warnings"]] == ["高温"]
    assert result["public"] and result["agriculture"]
    assert all("高温" in note for note in result["public"] + result["agriculture"])
    assert "48 条气压层" in result["notes"][0]


@pytest.mark.parametrize("station", [True, False])
def test_duplicate_timestamps_reported_without_silent_row_drops(station):
    day = _day(temperature=42.)
    if not station:
        day = day.drop(columns="station_id")
    session, summary = _import_day(pd.concat([day, day.iloc[-1:]]))
    issue, = summary["issues"]
    assert issue["type"] == "重复时刻" and issue["count"] == 2
    assert summary["score"] < 90 and len(session.df) == 25
    assert _analyze(session, session.df)["status"] == "unavailable"


def test_pressure_coordinate_and_station_suffix_do_not_confuse_station_pressure():
    raw = pd.DataFrame(dict(station_id=["A", "300hPa", "ERA5_500hPa", "A", "A"],
                            pressure=300., isobaricInhPa=["surface", None, None, "850", ""],
                            humidity=105.))
    assert pressure_level_mask(raw).tolist() == [False, True, True, True, False]
    assert analysis_frame(raw).humidity.isna().tolist() == [True, False, False, False, True]


def test_hourly_jump_uses_exact_step_and_inclusive_threshold():
    raw = pd.DataFrame(dict(timestamp=pd.to_datetime(["2026-07-01 00:00", "2026-07-01 00:30",
                                                       "2026-07-01 01:30", "2026-07-01 03:00"]),
                            temperature=[10., 20., 28., 38.]))
    issue, = data_quality.temporal_consistency_check(raw)
    assert issue["type"] == "数据突跳" and issue["count"] == 1


def test_changing_time_basis_invalidates_previous_ground_warnings():
    raw = _day(temperature=42.)
    state = {}
    assert analysis_service.ensure_analysis(state, raw)["warnings"]
    raw.attrs[dataset.TIME_FLAG] = "sequence"
    result = analysis_service.ensure_analysis(state, raw)
    assert result["status"] == "unavailable" and not result["warnings"]
