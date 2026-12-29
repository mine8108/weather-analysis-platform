"""One chart trace or daily subtotal never spans two stations or vertical levels."""
import base64
from io import BytesIO
import json

from docx import Document
import numpy as np
import pandas as pd
import pytest

from api.core import Session
from api.observations import _charts, _export
from modules import visualizer as viz
from modules.design_tokens import chart_theme_context
from modules.nwp.calc import analyze_context
from modules.nwp.time_window import forecast_export_frame
from modules.reporter import export_report_word


def _frame(length=24, reverse=False):
    stations = ["002", "001"] if reverse else ["001", "002"]
    rows = pd.DataFrame({
        "timestamp": pd.date_range("2026-07-01", periods=length, freq="h").repeat(2),
        "station_id": stations * length,
    })
    first = rows.station_id.eq("001")
    return rows.assign(
        temperature=np.where(first, 10., 30.), wind_direction=np.where(first, 90., 180.),
        wind_speed=np.where(first, 2., 6.), pressure=np.where(first, 992., 990.),
        sea_level_pressure=np.where(first, 1011., 1015.),
        precipitation=np.where(rows.timestamp.dt.hour == 21, np.where(first, 30., 40.), 0.),
    )


def _view(df, mode, **params):
    return json.loads(_charts(Session(offline=True, df=df), dict(mode=mode, **params)).body)


def _values(trace):
    y = trace["y"]
    if isinstance(y, dict):
        return np.frombuffer(base64.b64decode(y["bdata"]), dtype=y["dtype"]).astype(float)
    return np.asarray(y, dtype=float)


def _doc(df):
    s = Session(df=df, offline=True)
    preview = json.loads(_export(s, {"action": "preview"}).body)
    return Document(BytesIO(_export(s, {"action": "word", "token": preview["token"]}).body))


def _table(doc, header):
    table = next(t for t in doc.tables if header in [cell.text for cell in t.rows[0].cells])
    names = [cell.text for cell in table.rows[0].cells]
    return [dict(zip(names, [c.text for c in row.cells])) for row in table.rows[1:]]


@pytest.mark.parametrize("reverse", [False, True])
def test_interleaved_large_dashboard_keeps_both_stations_and_five_sample_means(reverse):
    df = _frame(1501, reverse)
    df.loc[(df.station_id == "002") & (df.timestamp == df.timestamp.iloc[1216]), "temperature"] = 43
    traces = _view(df, "dashboard")["figures"][0]["data"]
    indexed = {trace["name"]: trace for trace in traces}
    raw = [_values(indexed[name + " · 气温"]) for name in ("001", "002")]
    assert sum(map(len, raw)) == 3000
    assert set(raw[0]) == {10} and set(raw[1]) == {30, 43}
    for name in ("001", "002"):
        source = df.loc[df.station_id.eq(name)].set_index("timestamp").temperature
        moving = indexed[name + " · 5 个样本滑动均温"]
        timestamps = pd.to_datetime(moving["x"])
        assert timestamps[0] == source.index[0] and timestamps[-1] == source.index[-1]
        np.testing.assert_allclose(_values(moving), source.rolling(5, min_periods=3).mean().loc[timestamps])


def test_sliding_before_sampling_preserves_a_spike_and_a_gap():
    frame = _frame(5000)
    frame.loc[446, "temperature"] = 55
    frame.loc[2411, "temperature"] = np.nan
    with chart_theme_context(False):
        chart = viz.time_series_chart(frame, "temperature", "气温", "red", "气温", "℃", rolling_window=7)
    assert len(chart.data) == 4
    assert np.max(chart.data[0].y) == 55 and np.isnan(chart.data[2].y).any()
    assert np.nanmax(chart.data[1].y) == pytest.approx((55 + 60) / 7)
    assert np.nanmax(chart.data[3].y) == 30


def test_short_station_does_not_cost_the_other_station_unneeded_thinning():
    frame = _frame(4100)
    for n in (2100, 4100):
        subset = pd.concat([frame[frame.station_id == "001"].head(n),
                            frame[frame.station_id == "002"].head(5)])
        with chart_theme_context(False):
            traces = viz.time_series_chart(subset, "temperature", "气温", "red", "气温").data
        assert [len(t.y) for t in traces] == [min(n, 2995), 5]


@pytest.mark.parametrize("key,values", [
    ("pressure_level_hpa", [300, None]), ("isobaricInPa", [30000, 50000]),
])
def test_dual_axis_and_stats_respect_height_at_same_station(key, values):
    frame = _frame().assign(station_id="same", **{key: values * 24})
    view = _view(frame, "dual", left="precipitation", right="temperature", agg="1D")
    traces = view["figures"][0]["data"]
    rain = [t for t in traces if t["type"] == "bar"]
    assert len(rain) == 2 and len({t["name"] for t in rain}) == 2
    assert sorted(_values(t)[0] for t in rain) == [30, 40]
    assert sorted(_values(t)[0] for t in traces if t["type"] == "scatter") == [10, 30]
    stats = _view(frame, "stats", field="temperature")
    assert [t["data"][1][stats["fields"]["temperature"]] for t in stats["tables"][:2]] == [10, 30]
    assert len(stats["figures"][0]["data"]) == 2
    daily = _table(_doc(frame), "降水小计(mm)")
    assert sorted(r["降水小计(mm)"] for r in daily) == ["30.0", "40.0"]
    assert len({r["站点与层次"] for r in daily}) == 2


def test_sea_pressure_has_independent_values_in_all_chart_modes():
    frame = _frame()
    for mode in ("dashboard", "relation", "stats", "hist", "dual"):
        result = _view(frame, mode, field="sea_level_pressure", fields=["pressure", "sea_level_pressure"],
                       left="pressure", right="sea_level_pressure")
        assert result["fields"]["pressure"] != result["fields"]["sea_level_pressure"]
        assert result["figures"]
    traces = result["figures"][0]["data"]
    assert [_values(t)[0] for t in traces] == [992., 1011., 990., 1015.]
    sea = _view(frame.drop(columns=["pressure", "temperature", "wind_speed"]), "dashboard")
    assert [_values(t)[0] for t in sea["figures"][0]["data"]] == [1011., 1015.]


def test_wind_frequency_and_relation_never_pool_rows():
    frame = _frame()
    frame["pressure"] = frame.groupby("station_id").cumcount() + 985
    frame["temperature"] = (frame.pressure - 985) * np.where(frame.station_id == "001", 1, -1)
    wind = _view(frame, "wind")
    assert [sum(sum(t["r"]) for t in fig["data"]) for fig in wind["figures"][:2]] == [24, 24]
    assert len(wind["figures"][-1]["data"]) == 2
    assert [s[:3] for s in wind["notes"] if "平均风速" in s] == ["001", "002"]
    relation = _view(frame, "relation")
    assert any("001" in line and "+1.00" in line for line in relation["notes"])
    assert any("002" in line and "-1.00" in line for line in relation["notes"])


def test_unknown_station_and_duplicate_keys_are_not_rain_for_a_known_station():
    frame = _frame()
    extra = frame.loc[[0]].assign(precipitation=100)
    frame = pd.concat([frame, extra, extra.assign(station_id=None)], ignore_index=True)
    raw = _view(frame, "dual", agg="1D", left="precipitation", right=None)
    assert [_values(t)[0] for t in raw["figures"][0]["data"]] == [30, 40]
    daily = _table(_doc(frame), "降水小计(mm)")
    assert [(r["站点与层次"], r["降水小计(mm)"]) for r in daily] == [("001", "30.0"), ("002", "40.0")]
    single = _view(frame, "dual", agg="1D", left="precipitation", right=None, station="002")
    assert _values(single["figures"][0]["data"][0]).tolist() == [40]


def test_missing_rain_stays_missing_and_time_axis_never_mixes_row_numbers():
    frame = _frame(48)
    frame.loc[frame.timestamp.dt.day.eq(1), "precipitation"] = np.nan
    dual = _view(frame, "dual", left="precipitation", right=None, agg="1D")
    assert all(np.isnan(_values(t)[0]) for t in dual["figures"][0]["data"])
    frame.loc[frame.station_id.eq("002"), "timestamp"] = pd.NaT
    view = _view(frame, "dashboard")
    assert all(isinstance(x, str) for t in view["figures"][0]["data"] for x in t["x"])
    assert "缺少有效时间" in "".join(view["notes"])


def test_group_limit_asks_to_narrow_scope_and_preserves_station_comparison():
    frame = _frame(16).assign(station_id=[f"S{i:03}" for i in range(32)])
    board = _view(frame, "dashboard")
    assert not board["figures"] and "填写站号" in "".join(board["notes"])
    stats = _view(frame, "stats", stations=["S001", "S002"], field="temperature")
    assert len(stats["figures"][0]["data"]) == 2
    assert _view(frame, "dashboard", focus="S001")["figures"]


def test_observation_word_keeps_each_station_and_historical_context():
    frame = _frame()
    frame["timestamp"] = pd.date_range("2001-01-01", periods=24, freq="h").repeat(2)
    frame.loc[(frame.station_id == "001") & (frame.timestamp.dt.hour >= 21), "precipitation"] = 35.
    doc = _doc(frame)
    daily = _table(doc, "降水小计(mm)")
    assert [r["降水小计(mm)"] for r in daily] == ["105.0", "40.0"]
    events = _table(doc, "详情")
    assert any("2001-01-01" in r["详情"] and "001" in r["详情"] and "105.0 mm" in r["详情"] for r in events)
    text = " ".join(p.text for p in doc.paragraphs) + " ".join(r["详情"] for r in events)
    assert "观测时段事件回顾" in text and text.count("105.0 mm") == 1
    assert not any(s in text for s in ("防御建议", "立即", "雨会下得很大", "预报时段风险提示"))


def test_professional_forecast_lists_three_hour_rain_without_extra_instant_day():
    frame = _frame(25).query("station_id == '001'").reset_index(drop=True).assign(humidity=55., weather_code=1)
    frame["precipitation"] = 0.
    frame.loc[22:24, "precipitation"] = np.nan
    frame.loc[24, ["temperature", "precipitation_3h"]] = [54., 9.]
    context = {"data": frame.head(24), "future_data": frame, "requested_at": frame.timestamp.iloc[4],
               "source": "Dynamical 模拟"}
    exported = forecast_export_frame(context)
    exported.attrs["instant_range"] = (frame.timestamp.iloc[0], frame.timestamp.iloc[23])
    report = export_report_word(None, [], 0, forecast_df=exported, forecast_analysis=analyze_context(context))
    doc = Document(BytesIO(report))
    rain = _table(doc, "降水量(mm)")
    assert len(rain) == 1 and rain[0]["降水量(mm)"] == "9.0"
    assert rain[0]["降水时段（北京时间）"] == "07-01 21:00 至 07-02 00:00"
    assert len(_table(doc, "气温(℃)")) == 24
    assert "Dynamical 模拟" in " ".join(p.text for p in doc.paragraphs)
