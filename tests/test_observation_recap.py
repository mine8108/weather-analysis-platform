"""以固定的站点、时次和 DOCX 文本验证地面事件与预报的适用范围。"""
from io import BytesIO

from docx import Document
import pandas as pd
import pytest

from api.core import Session
from api.observations import _analyze
from modules import analyzer, warn_rules
from modules.nwp.calc import analyze_context
from modules.nwp.time_window import forecast_export_frame
from modules.reporter import export_report_word


def _series(field, value, age, base, *, station="001", end="2001-01-03 00:00"):
    frame = pd.DataFrame({"timestamp": pd.date_range(end=end, periods=50, freq="h"),
                          "station_id": station, field: float(base)})
    frame.loc[49 - age, field] = value
    return frame


@pytest.mark.parametrize("age,level", [(1, "红色"), (2, "橙色"), (6, "黄色"),
                                        (12, None), (20, None)])
def test_observed_fog_uses_disjoint_time_boundaries(age, level):
    issues = analyzer.check_fog(_series("visibility", .03, age, 20))
    assert [w["level"] for w in issues] == ([level] if level else [])


def test_visibility_by_station_end_time_and_subhour():
    first = _series("visibility", .03, 2, 20)
    first.loc[47, "timestamp"] += pd.Timedelta(seconds=1)
    second = _series("visibility", .4, 11, 20, station="A", end="2002-04-02 11:00")
    issues = analyzer.check_fog(pd.concat([second, first]).sample(frac=1, random_state=7))
    assert len(issues) == 2
    fog = {item["level"]: item["detail"] for item in issues}
    assert "站点 001" in fog["红色"] and "2001-01-03 00:00" in fog["红色"]
    assert "站点 A" in fog["黄色"] and "2002-04-02 11:00" in fog["黄色"]


@pytest.mark.parametrize("age,level", [(1, "橙色"), (6, "黄色"), (12, None), (19, None)])
def test_observed_haze_uses_its_own_windows(age, level):
    issues = analyzer.check_haze(_series("visibility", 1.5, age, 20))
    assert [w["level"] for w in issues] == ([level] if level else [])


@pytest.mark.parametrize("limit,value,kind", [(800, .6, "大雾"), (300, .4, "霾"), (300, .3, "霾")])
def test_custom_fog_boundary_controls_haze(limit, value, kind):
    frame = _series("visibility", value, 0, 10)
    with warn_rules.threshold_context({"fog": {"黄色": limit}}):
        issues = analyzer.check_fog(frame) + analyzer.check_haze(frame)
    assert [w["type"] for w in issues] == [kind]


@pytest.mark.parametrize("age,temp,level", [(23, -6, "橙色"), (24, -6, "蓝色"),
                                             (30, -1, "蓝色"), (48, -1, None)])
def test_observed_frost_has_48_hour_blue_threshold(age, temp, level):
    issues = analyzer.check_frost(_series("temperature", temp, age, 10))
    assert [w["level"] for w in issues] == ([level] if level else [])
    if level == "蓝色":
        assert "48h" in issues[0]["detail"] and "以气温近似地温" in issues[0]["detail"]


def test_cold_wave_minimum_matches_its_48_hour_window():
    frame = _series("temperature", 3, 36, 8)
    frame.loc[1, "temperature"] = 18
    event, = analyzer.check_cold_wave(frame)
    assert event["level"] == "蓝色" and "48h" in event["detail"]
    assert "最低气温 3.0℃" in event["detail"]


def test_thunder_uses_same_open_start_as_other_detectors():
    assert not analyzer.check_thunderstorm(_series("weather_code", 95, 6, 0))
    with warn_rules.threshold_context({"thunder": {"hours": 2}}):
        assert analyzer.check_thunderstorm(_series("weather_code", 98, 1, 0))
        assert not analyzer.check_thunderstorm(_series("weather_code", 98, 2, 0))


def _plain(df, warnings, **kwargs):
    raw = export_report_word(df, warnings, 95, plain_language=True, **kwargs)
    doc = Document(BytesIO(raw))
    return "\n".join(p.text for p in doc.paragraphs)


def test_historical_rain_has_time_and_location_without_present_day_instructions():
    frame = _series("precipitation", 35, 0, 0).tail(3).copy()
    frame["precipitation"] = 35
    result = _analyze(Session(), frame)
    assert len(result["warnings"]) == 1 and result["public"] and result["agriculture"]
    text = _plain(frame, result["warnings"], life_indices={"umbrella": {"advice": "过期生活指数"}})
    assert "站点 001" in text and "2001-01-03 00:00" in text and "3h 降雨量 105.0 mm" in text
    for item in [text, *result["public"], *result["agriculture"]]:
        assert "立即" not in item and "雨会下得很大" not in item
        assert "过期生活指数" not in item and "外出备雨具" not in item


def test_plain_statistics_ignore_upper_air_and_sentinel_values():
    upper = _series("temperature", -60, 0, -60).assign(pressure_level_hpa=300)
    text = _plain(upper, [])
    assert "气压层" in text and "偏冷" not in text
    ground = _series("temperature", 9999, 0, 20)
    combined = pd.concat([upper, ground], ignore_index=True)
    text = _plain(combined, [])
    assert "20.0℃" in text and "-60" not in text and "9999" not in text
    assert combined.temperature.iloc[-1] == 9999


def test_plain_word_labels_synthetic_dates_and_keeps_station_means_distinct():
    frame = pd.concat([_series("temperature", 9999, 1, 10),
                       _series("temperature", 9999, 3, 30, station="002")])
    frame.attrs["synthetic_time"] = "sequence"
    raw = export_report_word(frame, [{"type": "霜冻", "level": "黄色"}], 80, plain_language=True)
    doc = Document(BytesIO(raw))
    cover = " ".join(cell.text for row in doc.tables[0].rows for cell in row.cells)
    text = " ".join(p.text for p in doc.paragraphs)
    assert "行号生成" in cover and "2001-01" not in cover
    assert "霜冻" not in text and "10.0℃ 至 30.0℃" in text


@pytest.mark.parametrize("tail", [True, False])
def test_plain_word_uses_calendar_rain_but_only_future_risks(tail):
    observed = _series("temperature", -6, 1, 20)
    warnings = analyzer.check_frost(observed)
    start = pd.Timestamp("2026-10-26")
    frame = pd.DataFrame({"timestamp": pd.date_range(start, periods=25, freq="h"),
                          "temperature": 20., "humidity": 50., "wind_speed": 2.,
                          "precipitation": 0., "weather_code": 0})
    frame.loc[14, "temperature"] = 41
    frame.loc[24, "precipitation"] = 70
    ctx = {"data": frame.iloc[:24], "future_data": frame if tail else frame.iloc[:24],
           "requested_at": start + pd.Timedelta(hours=22, minutes=30)}
    analysis = analyze_context(ctx)
    text = _plain(observed, warnings, forecast_df=forecast_export_frame(ctx),
                  forecast_analysis=analysis)
    assert "霜冻 · 橙色 · 观测事件" in text
    assert "41.0℃" in text and "未来会很热" not in text and "注意防暑" not in text
    assert "nan" not in text and "NaT" not in text
    if tail:
        assert "所选日期累计降水 70.0 mm" in text
    else:
        assert "有效时次降水小计 0.0 mm" in text
        assert "基本无有效降水" not in text and "所选日期累计降水 0" not in text
