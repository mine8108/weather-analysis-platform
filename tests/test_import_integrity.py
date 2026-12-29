"""Offline import contracts, including preview, provenance and CSV round trips."""
from datetime import date, time
from io import BytesIO
import json

from openpyxl import Workbook
import pandas as pd
import pytest
from starlette.exceptions import HTTPException

from api.core import Session
from api.forecast import _paired_frame
from api.observations import _analyze, _export, _import, _summary, parse_file
from modules import dataset, observation_io
from modules.report.base import export_data_csv


def csv(text, column=None):
    return parse_file(text.encode(), "example.csv", column)


def manual(session, rows, **options):
    body = dict(kind="manual", append=True, rows=rows, **options)
    return json.loads(_import(session, body).body)


def test_append_to_undated_rows_is_lossless_idempotent_and_preview_checks_revision():
    session = Session(offline=True)
    _import(session, dict(kind="file", content=b"temperature\n10\n11\n12\n13\n",
                          filename="example.csv", column=None))
    original = session.df.copy()
    rows = [dict(timestamp="2026-02-03T00:00", temperature=14)]
    plan = manual(session, rows, preview=True)
    assert plan == dict(before=4, submitted=1, added=1, replaced=0, unchanged=4,
                        duplicates=0, after=5, revision=session.revision)
    pd.testing.assert_frame_equal(session.df, original)
    assert len(session.state["history"]) == 1
    assert manual(session, rows, expectedRevision=plan["revision"])["rows"] == 5
    with pytest.raises(HTTPException) as stale:
        manual(session, rows, expectedRevision=plan["revision"])
    assert stale.value.status_code == 409
    assert manual(session, rows)["rows"] == 5
    exported = _export(session, {"action": "observations"}).body
    frame, _ = parse_file(exported, "again.csv")
    assert frame.loc[frame.timestamp.isna(), "temperature"].tolist() == [10, 11, 12, 13]
    assert frame.loc[frame.timestamp.notna(), "temperature"].tolist() == [14]


def test_preview_counts_sparse_updates_and_preserves_unmatched_rows():
    session = Session(offline=True)
    frame, _ = csv("timestamp,station,temperature,humidity,pressure\n"
                   "2026-02-03,001,10,50,1001\n2026-02-03,002,11,60,1002\n"
                   "2026-02-03,,15,62,1003\n,001,16,65,1004\n,001,17,67,1005\n")
    session.adopt(frame, "example")
    key = dict(timestamp="2026-02-03T00:00", station_id="001")
    rows = [dict(key, temperature=13, humidity=51), dict(key, temperature=14),
            dict(key, station_id="002", temperature=11), dict(key, station_id="003", temperature=12)]
    plan = manual(session, rows, preview=True)
    assert plan == dict(before=5, submitted=4, added=1, replaced=1, unchanged=4,
                        duplicates=1, after=6, revision=session.revision)
    manual(session, rows, expectedRevision=plan["revision"])
    result = session.df
    assert result.loc[result.timestamp.isna(), "temperature"].tolist() == [16, 17]
    assert result.loc[result.station_id.isna(), "temperature"].tolist() == [15]
    assert result.iloc[0][["temperature", "humidity", "pressure"]].tolist() == [14, 51, 1001]
    assert manual(session, rows, preview=True)["unchanged"] == 6


def test_manual_append_refuses_ambiguous_updates_preserves_other_duplicates():
    session = Session(offline=True)
    frame, _ = csv("timestamp,station,temp\n2026-02-03,001,10\n2026-02-03,001,11\n")
    session.adopt(frame, "example")
    row = dict(timestamp="2026-02-03T00:00", temperature=14)
    with pytest.raises(HTTPException, match="站号"):
        manual(session, [row], preview=True)
    with pytest.raises(HTTPException, match="多条"):
        manual(session, [dict(row, station_id="001")])
    assert manual(session, [dict(row, station_id="002")])["rows"] == 3


def test_manual_first_import_and_surface_append_leave_pressure_level_intact():
    row = dict(timestamp="2026-02-03T00:00", temperature=14)
    session = Session(offline=True)
    assert manual(session, [row])["rows"] == 1
    frame, _ = csv("timestamp,pressure_level_hpa,isobaricInPa,temp\n"
                   "2026-02-03,850,,1\n2026-02-03,,30000,-45\n")
    session.adopt(frame, "example")
    assert manual(session, [row])["rows"] == 3
    assert manual(session, [row])["rows"] == 3
    assert session.df.temperature.tolist() == [1, -45, 14]
    legacy, _ = csv("timestamp,station_id,temp\n2026-02-03,ERA5_300hPa,-45\n")
    session.adopt(legacy, "legacy")
    with pytest.raises(HTTPException, match="地面站号"):
        manual(session, [dict(row, station_id="ERA5_300hPa")])
    assert manual(session, [dict(row, station_id="001")])["rows"] == 2


@pytest.mark.parametrize("text", [
    "date,time,temp\n2026-02-03,0015,14\n",
    "time,date,temp\n00:15,20260203,14\n",
    "日期,时刻,气温\n2026年2月3日,00:15:00,14\n",
    "年,月,日,时间,气温\n2026,2,3,0015,14\n",
    "date,time_utc,temp\n2026-02-02,16:15,14\n",
])
def test_split_date_clocks_use_the_recorded_day(text):
    frame, method = csv(text)
    assert frame.timestamp.tolist() == [pd.Timestamp("2026-02-03 00:15")]
    assert "拼接" in method and not dataset.time_note(frame)
    restored, _ = parse_file(export_data_csv(frame), "again.csv")
    assert restored.timestamp.equals(frame.timestamp)


def test_excel_date_and_time_cells_and_duplicate_headers():
    book = Workbook()
    book.active.append(["date", "time", "temp"])
    book.active.append([date(2026, 2, 3), time(12, 34, 56), 14])
    data = BytesIO()
    book.save(data)
    frame, _ = parse_file(data.getvalue(), "example.xlsx")
    assert frame.timestamp.tolist() == [pd.Timestamp("2026-02-03 12:34:56")]
    book.active["C1"] = "time"
    data = BytesIO()
    book.save(data)
    with pytest.raises(HTTPException, match="重复列名"):
        parse_file(data.getvalue(), "duplicate.xlsx")


def test_utc_label_naive_and_explicit_offsets_do_not_double_shift():
    frame, method = csv("time_utc,temp\n2026-02-02 16:15,10\n2026-02-02T16:15Z,11\n"
                        "2026-02-03T00:15+08:00,12\n202602021615,13\n")
    assert frame.timestamp.eq(pd.Timestamp("2026-02-03 00:15")).all()
    assert "UTC" in method and "北京时间" in method
    assert dataset.CSV_TIME_BASIS.encode() not in export_data_csv(frame)
    assert dataset.from_text(dataset.to_text(frame)).df.timestamp.equals(frame.timestamp)
    paired, _ = csv("time_utc,timestamp,temp\n2026-02-02 16:15,2026-02-03 00:15,12\n")
    assert paired.timestamp.iloc[0] == frame.timestamp.iloc[0]


def test_distinct_pressure_variables_and_explicit_time_selection_keep_unused_column():
    text = ("date,timestamp,海平面气压,本站气压\n"
            "2026-02-03,2026-02-03T08:00,1013,966\n")
    with pytest.raises(HTTPException, match="指定时间列"):
        csv(text)
    frame, method = csv(text, "timestamp")
    assert frame.pressure.tolist() == [966]
    assert frame.sea_level_pressure.tolist() == [1013]
    assert frame["原始_date"].tolist() == ["2026-02-03"]
    assert "原始_date" in method
    restored, _ = parse_file(export_data_csv(frame), "again.csv")
    assert restored.columns.tolist() == frame.columns.tolist()


def test_alias_collision_needs_explicit_choice_but_compatible_values_coalesce():
    with pytest.raises(HTTPException, match="重复列名"):
        csv("temp,temp\n1,2\n")
    with pytest.raises(HTTPException, match="temp.*气温.*改名"):
        csv("temp,气温\n1,2\n")
    frame, _ = csv("station_id,temp,气温\n20260203,1,1.0\n0003,,2\n")
    assert frame.station_id.tolist() == ["20260203", "0003"]
    assert frame.temperature.tolist() == [1, 2]
    assert "timestamp" not in frame
    dated, _ = csv("date,time,temp\n2026-02-03,2026-02-03,12\n")
    assert dated.timestamp.iloc[0] == pd.Timestamp("2026-02-03")


@pytest.mark.parametrize("text,column,basis", [
    ("temp\n40\n41\n", "__sequence__", "sequence"),
    ("time,temp\n0000,40\n0100,41\n", None, "date"),
    ("time,temp\n202602031200,40\n0100,41\n", None, "mixed"),
])
def test_export_reimport_never_promotes_synthetic_times_to_observations(text, column, basis):
    frame, _ = csv(text, column)
    session = Session(offline=True)
    session.adopt(frame, "example")
    exported = _export(session, {"action": "observations"}).body
    assert dataset.CSV_TIME_BASIS.encode() in exported
    restored, method = parse_file(exported, "again.csv")
    assert restored.attrs[dataset.TIME_FLAG] == basis
    assert dataset.CSV_TIME_BASIS not in restored
    assert dataset.time_note(restored) in method
    assert not _analyze(session, restored)["warnings"]
    with pytest.raises(HTTPException, match="真实时间"):
        _paired_frame(restored, "", "观测")


def test_mixed_provenance_is_conservative_on_append_and_partial_marker():
    frame, _ = csv("time,temp\n0000,40\n0100,41\n")
    session = Session(offline=True)
    session.adopt(frame, "example")
    with pytest.raises(HTTPException, match="系统生成"):
        manual(session, [dict(timestamp=frame.timestamp.iloc[0].isoformat(), temperature=30)])
    manual(session, [dict(timestamp="2020-01-01T00:00", temperature=30)])
    assert session.df.attrs[dataset.TIME_FLAG] == "mixed"
    marker = dataset.CSV_TIME_BASIS
    restored, _ = csv(f"timestamp,temp,{marker}\n2026-01-01,40,date\n2026-01-02,41,\n")
    assert restored.attrs[dataset.TIME_FLAG] == "mixed"
    with pytest.raises(HTTPException, match="时间来源列"):
        csv(f"timestamp,temp,{marker}\n2026-01-01,40,other\n")


def test_absent_online_visibility_does_not_lower_score_but_real_missing_values_do():
    hourly = dict(time=["2026-01-01T00:00", "2026-01-01T01:00"], temperature_2m=[20, 21],
                  relative_humidity_2m=[80, 79], surface_pressure=[1010, 1011],
                  wind_speed_10m=[2, 2], wind_direction_10m=[90, 90], cloud_cover=[20, 40],
                  precipitation=[0, 0], weather_code=[1, 1])
    frame, error = observation_io.weather_frame({"hourly": hourly}, 30, 120)
    assert error is None and "visibility" not in frame
    assert _summary(frame, "example")["score"] == 100
    assert _summary(frame.assign(visibility=None), "example")["score"] < 100
