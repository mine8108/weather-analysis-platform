"""Offline reproductions of forecast date boundaries, advice and verification."""
import json
from io import BytesIO

import numpy as np
import pandas as pd
import pytest
from starlette.exceptions import HTTPException

from api import forecast, observations
from api.core import Session
from modules.forecast_context import commit_success, make_intent
from modules.nwp.calc import analyze_context
from modules.nwp.presentation import chart_rain_windows
from modules.nwp.time_window import (
    calendar_forecast, calendar_precipitation, daily_precipitation, forecast_export_frame,
)


def _weather():
    times = pd.date_range("2026-10-26", periods=120, freq="h")
    return pd.DataFrame(dict(timestamp=times, station_id="GFS", temperature=20., humidity=50.,
                             wind_speed=2., wind_direction=90., precipitation=0., weather_code=0.))


def _run(frame, hour="09:00"):
    session = Session(uid="offline", offline=True)
    intent = make_intent({"zh": "南昌", "lat": 28.68, "lon": 115.9}, 1)
    stamp = intent["requested_at"] = f"2026-10-26T{hour}:00+08:00"
    context = commit_success(session.state, intent, calendar_forecast(frame, stamp, 1), future_frame=frame)
    session.state["fc_extra"] = dict(current=None, air=None, notices=[])
    result = json.loads(forecast._dispatch(session, "forecast", {}).body)
    return session, context, result


def test_midnight_weather_and_rain_have_distinct_endpoints_everywhere():
    frame = _weather()
    frame.loc[0, ["temperature", "precipitation"]] = [30, 150]  # previous day's rain
    frame.loc[24, ["temperature", "precipitation"]] = [45, 70]  # next day's temperature
    session, ctx, result = _run(frame)
    summary = result["summary"]
    assert result["daily"][0]["rain"] == summary["precipitation"] == 70
    assert summary["maximum"]["value"] == result["daily"][0]["high"] == 30
    assert summary["precipitation_complete"] and summary["valid_rain_hours"] == 24
    assert "累计70.0 mm" in result["analysis"]["summary"]
    assert result["analysis"]["extremes"]["total_precip"] == 70
    assert result["analysis"]["precision"]["max_6h_precip"][0] == 70
    warnings = result["analysis"]["warnings"]
    assert len(warnings) == 1 and warnings[0]["type"] == "暴雨" and "10-27 00:00" in warnings[0]["detail"]
    assert result["trend"]["incomplete"] == 0
    trend = forecast._trend(ctx, {"hours": 24}, dark=False)
    assert trend["incomplete"] == 0
    bar = next(t for t in trend["figure"]["data"] if t["type"] == "bar")
    assert bar["customdata"] == [["10/26 00:00", "10/27 00:00", 24]]
    exported = forecast._dispatch(session, "download", {"request_id": ctx["request_id"]})
    data = pd.read_csv(BytesIO(exported.body))
    assert data.precipitation.sum() == 70 and data.temperature.max() == 30
    assert data.station_id.eq("GFS").all() and pd.isna(data.temperature.iloc[-1])
    assert data.precipitation.iloc[-1] == 70 and pd.isna(data.precipitation.iloc[0])
    assert frame.precipitation.iloc[0] == 150 and frame.temperature.iloc[24] == 45


def test_missing_final_hour_never_borrows_yesterday_or_means_dry():
    frame = _weather().head(24).copy()
    frame.loc[0, "precipitation"] = 150
    _, ctx, result = _run(frame)
    assert result["daily"][0]["rain_hours"] == result["summary"]["valid_rain_hours"] == 23
    assert not result["analysis"]["extremes"]["precipitation_complete"]
    assert "23/24" in result["analysis"]["summary"] and "无明显降水" not in result["analysis"]["summary"]
    assert result["analysis"]["extremes"]["max_daily_precip"][0] is None
    assert not result["analysis"]["warnings"]
    assert forecast._trend(ctx, {"hours": 24}, dark=False)["incomplete"] == 1
    assert forecast_export_frame(ctx).precipitation.sum() == 0


@pytest.mark.parametrize("style", ["professional", "plain"])
def test_report_download_and_forecast_page_share_rain_and_current_advice(style):
    from modules.report.preview import preview_html
    frame = _weather()
    frame.loc[0, "precipitation"] = 160
    frame.loc[24, ["temperature", "precipitation"]] = [44, 70]
    session, ctx, result = _run(frame)
    # Exercise a stale previous set of life indices. The export must use the
    # observation thresholds and the active forecast context on this request.
    session.state["life_indices"] = {"exercise": {"level": "上次预报的旧建议"}}
    report_csv = observations._export(session, {"action": "forecast"}).body
    page_csv = forecast._dispatch(session, "download", {"request_id": ctx["request_id"]}).body
    assert page_csv == report_csv
    data = pd.read_csv(BytesIO(page_csv))
    assert data.precipitation.sum() == 70 and len(data) == 25
    assert data.temperature.max() == 20 and data.temperature.count() == 24
    assert data.precipitation_interval_start.iloc[-1] == "2026-10-26 23:00:00"
    preview = json.loads(observations._export(session, {"action": "preview", "style": style}).body)
    assert preview["fcRows"] == 24 and preview["rainTail"] and not preview["notes"]
    download = observations._export(session, {"action": "word", "token": preview["token"]}).body
    text = preview_html(download)
    assert text == preview["preview"]
    assert "70.0 mm" in text and "160.0 mm" not in text
    assert "上次预报的旧建议" not in text and "不适宜" in text and "强降水" in text
    assert result["summary"]["precipitation"] == 70


@pytest.mark.parametrize("style", ["professional", "plain"])
def test_incomplete_precipitation_does_not_become_a_dry_day_in_report(style):
    frame = _weather().head(24).copy()
    frame.loc[0, "precipitation"] = 90
    session, _, _ = _run(frame)
    preview = json.loads(observations._export(session, {"action": "preview", "style": style}).body)
    text = preview["preview"]
    assert not preview["rainTail"] and preview["fcRows"] == 24
    assert "23/24" in text and "小计" in text
    assert "预报期内无明显降水" not in text and "nan mm" not in text.lower()
    assert "90.0 mm" not in text


@pytest.mark.parametrize("issue", ["rain", "gale", "thunder", "ongoing"])
def test_weather_risks_override_favourable_averages(issue):
    frame = _weather()
    if issue in ("rain", "ongoing"):
        frame.loc[9:11, "precipitation"] = 34
    if issue == "gale":
        frame.loc[12, "wind_speed"] = 17
    if issue in ("thunder", "ongoing"):
        frame.loc[9:11, "weather_code"] = 95
    session, _, result = _run(frame)
    indices = session.state["life_indices"]
    assert "户外" not in indices["comfort"]["advice"]
    for field in ("exercise", "drying"):
        assert indices[field]["level"] == "不适宜" and indices[field]["score"] == 0
    if issue == "ongoing":
        warning = result["analysis"]["warnings"][0]
        assert warning["level"] == "红色" and "102.0 mm" in warning["detail"]
        assert "含查询前" in warning["detail"]


def test_night_query_keeps_calendar_extremes_without_reissuing_past_hazards():
    frame = _weather()
    frame.loc[14, "temperature"] = 41
    frame.loc[17:19, "precipitation"] = 40
    session, _, result = _run(frame, "22:30")
    analysis = result["analysis"]
    assert analysis["extremes"]["max_temp"][0] == 41
    assert analysis["extremes"]["total_precip"] == 120
    assert analysis["warnings"] == analysis["coupling"] == []
    assert analysis["recommendations"] == {"travel": [], "agri": []}
    indices = session.state["life_indices"]
    assert indices["uv"]["level"] == "夜间" and indices["drying"]["score"] <= 100


def test_forward_72_rain_excludes_first_ended_hour_and_includes_last():
    frame = _weather()
    frame.loc[9, "precipitation"] = 90
    session, _, _ = _run(frame)
    assert session.state["life_indices"]["umbrella"]["level"] == "无需带伞"
    frame.loc[81, "precipitation"] = 90
    session, _, _ = _run(frame)
    assert session.state["life_indices"]["exercise"]["level"] == "不适宜"


def test_native_amounts_are_not_split_overlapped_or_filled_in():
    weather = _weather()
    weather.loc[1:3, "precipitation"] = 2.
    weather.loc[22:24, "precipitation"] = np.nan
    weather["precipitation_3h"] = np.nan
    weather.loc[[3, 24], "precipitation_3h"] = [500., 15.]
    context = {"data": weather.head(24), "future_data": weather, "requested_at": "2026-10-26T10:00"}
    rain = calendar_precipitation(context["data"], weather)
    assert rain.precipitation_3h.sum() == 15
    assert daily_precipitation(rain).iloc[0].to_dict() == {"total": 21., "hours": 24}
    assert len(chart_rain_windows(rain, 1)) == 21
    analysis = analyze_context(context)
    assert analysis["extremes"]["total_precip"] == 21 and not analysis["warnings"]
    assert forecast_export_frame(context).precipitation_3h.sum() == 15


@pytest.mark.parametrize("zone", ["", "Z"])
def test_labelled_utc_and_offset_agree_and_unknown_station_is_excluded(zone):
    fc = ("time_utc,temperature\n"
          f"2026-07-01T00:00:00{zone},20\n2026-07-01T01:00:00{zone},21\n")
    obs = ("station_id,timestamp,temperature\n"
           ",2026-07-01 08:00,20\n001,2026-07-01 08:00,10\n001,2026-07-01 09:00,11\n")
    result = forecast._verification(Session(uid="offline", offline=True), {
        "mode": "local", "forecast": (fc.encode(), "fc.csv"), "source": "upload", "file": (obs.encode(), "obs.csv")})
    assert result["metrics"]["temperature"]["mae"] == 10
    assert result["count"] == 2 and "缺站号" in "".join(result["notes"])


def test_empty_station_column_requires_clarification_but_single_station_file_is_valid():
    frame = _weather().head(2).copy()
    frame["station_id"] = [None, "   "]
    with pytest.raises(HTTPException, match="站号列全部为空"):
        forecast._paired_frame(frame, "", "观测")
    assert len(forecast._paired_frame(frame.drop(columns="station_id"), "", "观测")) == 2


def test_station_choice_precedes_pressure_level_rejection():
    frame = _weather().head(2).copy()
    frame.loc[1, ["station_id", "pressure_level_hpa"]] = ["upper", 300]
    assert len(forecast._paired_frame(frame, "GFS", "观测")) == 1
    with pytest.raises(HTTPException, match="气压层"):
        forecast._paired_frame(frame, "upper", "观测")


def test_only_valid_hourly_pairs_contribute_and_skips_are_explained():
    rows = ["00:00,10", "00:00,10", "01:00,20", "02:00,9999", "03:00,30", "03:00,31", "04:59,40"]
    obs = "timestamp,temperature\n" + "".join(f"2026-07-01 {row}\n" for row in rows)
    fc = "timestamp,temperature\n" + "".join(f"2026-07-01 0{hour}:00,15\n" for hour in range(5))
    result = forecast._verification(Session(uid="offline", offline=True), {
        "mode": "local", "forecast": (fc.encode(), "fc.csv"), "source": "upload", "file": (obs.encode(), "obs.csv")})
    assert result["count"] == result["metrics"]["temperature"]["n"] == 2
    assert result["metrics"]["temperature"]["mae"] == 5
    notes = "".join(result["notes"])
    for part in ("1 个无效要素值", "1 个有冲突", "1 条配对要素相同", "非整点", "没有共同有效要素"):
        assert part in notes


def test_native_three_hour_amount_cannot_be_paired_as_hourly_rain():
    frame = _weather().head(3).copy()
    frame["precipitation_3h"] = [np.nan, np.nan, 10]
    frame.loc[2, "precipitation"] = 10
    notes = []
    data = forecast._paired_frame(frame, "", "预报", notes=notes)
    assert pd.isna(data.precipitation.iloc[2]) and "三小时" in notes[0]
