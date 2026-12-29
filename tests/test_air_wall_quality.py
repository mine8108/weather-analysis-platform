"""Offline fixtures for model-grid identity, valid times and daily concentration screening."""
from datetime import datetime

import pandas as pd
import pytest
from starlette.exceptions import HTTPException

from api import forecast as fc
from api.core import Session
from modules import dataset
from modules.visualizer import pollution_summary


CITIES = [dict(zh="北京", lat=39.9, lon=116.4), dict(zh="上海", lat=31.23, lon=121.47)]


@pytest.fixture
def now(monkeypatch):
    stamp = datetime(2026, 12, 10, 10, 43, tzinfo=fc.BEIJING)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return stamp.astimezone(tz)

    monkeypatch.setattr(fc, "datetime", Clock)
    return stamp


def point(city, temp, valid="2026-12-10T10:00"):
    return dict(latitude=city["lat"] + .05, longitude=city["lon"] + .03, timezone="Asia/Shanghai",
                utc_offset_seconds=28800, current={"time": valid, "temperature_2m": temp,
                "pm2_5": 60 + temp, "carbon_monoxide": 1250, "sulphur_dioxide": 8,
                "nitrogen_dioxide": 20, "ozone": 85, "pm10": 70})


@pytest.mark.parametrize("air", [True, False])
def test_swapped_and_partial_wall_rows(monkeypatch, now, air):
    first, second = CITIES
    rows = [point(second, 20), point(first, 10)]
    monkeypatch.setattr(fc, "_fetch", lambda *_: rows)
    result = fc._batch_wall(None, CITIES, air)
    field = "pm2_5" if air else "temp"
    assert [result[fc.city_id(city)][field] for city in CITIES] == ([70, 80] if air else [10, 20])
    rows.pop()
    assert set(fc._batch_wall(None, CITIES, air)) == {fc.city_id(second)}
    rows.append(point(second, 33))
    assert not fc._batch_wall(None, CITIES, air)


@pytest.mark.parametrize("air", [True, False])
def test_wall_rejects_bad_city_time_units_and_stale_cache(monkeypatch, now, air):
    first, second = CITIES
    good = point(second, 18, "2026-12-10T02:15Z")
    for bad in (point(first, 20, None), point(first, 20, "2026-12-10T10:45"),
                point(first, 20, "2026-12-10T09:00"), point(first, 20, "2026-12-10"),
                dict(point(first, 20), latitude=None), dict(point(first, 20), longitude=20),
                dict(point(first, 20), utc_offset_seconds=0), dict(point(first, 20), timezone="GMT"),
                dict(point(first, 20), current_units={"temperature_2m": "°F", "carbon_monoxide": "mg/m³"})):
        monkeypatch.setattr(fc, "_fetch", lambda *_: [bad, good])
        result = fc._batch_wall(None, CITIES, air)
        assert list(result) == [fc.city_id(second)]
        assert result[fc.city_id(second)]["valid_at"] == "2026-12-10T10:15"
    assert not fc._wall_fresh((95, {"valid_at": "2026-12-10T09:40"}), 100, 900, False)
    assert not fc._wall_fresh((95, {"valid_at": None}), 100, 900, False)
    assert fc._wall_fresh((95, {"valid_at": "2026-12-10T10:15"}), 100, 900, False)


def test_wall_grid_tolerance_and_ambiguity(monkeypatch, now):
    city = CITIES[0]
    row = dict(point(city, 5), latitude=city["lat"] + .2)
    assert fc._grid_matches(row, city, True) and not fc._grid_matches(row, city, False)
    assert fc._grid_matches({"latitude": 5, "longitude": -179.98}, dict(lat=5, lon=179.98), False)
    monkeypatch.setattr(fc, "_fetch", lambda *_: [row])
    close = dict(city, lat=city["lat"] + .16)
    assert not fc._batch_wall(None, [city, close], True)


def test_bad_point_cannot_replace_cache(monkeypatch, now):
    first, second = CITIES
    session = Session("test")
    monkeypatch.setattr(fc, "_fetch", lambda *_: point(second, 11))
    for request in (lambda: fc._current(session, first),
                    lambda: fc._air_forecast(session, first, 1, now),
                    lambda: fc._gfs(session, first, fc.sources.MODEL, 1, now)):
        with pytest.raises(HTTPException) as err:
            request()
        assert err.value.status_code == 502
    assert not any(key in session.state for key in ("gfs_cache", "fc_current", "aq_cache"))


def test_gfs_cache_retains_verified_grid_and_rejects_wrong_hours(monkeypatch, now):
    city = CITIES[0]
    payload = point(city, 20)
    times = pd.date_range("2026-12-10", periods=24, freq="h")
    payload["hourly"] = {"time": times.astype(str).tolist(), "temperature_2m": [20] * 24}
    saved = []
    monkeypatch.setattr(fc.gfs_cache, "save_to", lambda *args: saved.extend(args[-1]))
    monkeypatch.setattr(fc.gfs_cache, "read_from", lambda *_: saved)
    monkeypatch.setattr(fc, "_fetch", lambda *_: payload)
    data = fc._gfs(Session("first", admin=object()), city, fc.sources.MODEL, 1, now)
    assert saved and len(data) == 24
    payload["hourly"]["time"][1] = "2026-12-10 01:15"
    cached = fc._gfs(Session("second"), city, fc.sources.MODEL, 1, now)
    assert "_weather_grid" not in cached and cached.attrs == data.attrs
    saved[0]["_weather_grid"]["grid_lon"] = 0
    with pytest.raises(HTTPException):
        fc._gfs(Session("third"), city, fc.sources.MODEL, 1, now)


def hourly(day, n=24, **values):
    return pd.DataFrame({"timestamp": pd.date_range(day, periods=n, freq="h"), **values})


def test_concentration_limits_roll_over_by_station_day_not_per_sample():
    a = hourly("2030-12-31", 48, station_id="A", pm25=55, pm10=110, no2=70, so2=130, nox=100)
    b = hourly("2030-12-31", 48, station_id="B", pm25=77, pm10=121, no2=90, so2=151, nox=101)
    frame = pd.concat([a, b]).sort_values("timestamp")
    chart, rows = pollution_summary(frame)
    assert len(chart.data) == len(rows) == 10
    assert all(len(trace.y) == 48 and len(set(trace.y)) == 1 for trace in chart.data)
    assert all(row["已评天数"] == 2 for row in rows)
    assert {r["污染物"]: r["超限天数"] for r in rows if r["站点"] == "A"} == {
        "PM2.5": 1, "PM10": 1, "NO₂": 1, "SO₂": 1, "NOx": 0}
    assert all(r["超限天数"] == 2 for r in rows if r["站点"] == "B")


def test_daily_comparison_uses_real_distinct_hours_and_rounds_once():
    for value, expected in ((60.5, 0), (60.6, 1)):
        row = pollution_summary(hourly("2026-02-28 16:00:00Z", 20, pm25=value))[1][0]
        assert (row["已评天数"], row["超限天数"]) == (1, expected)
    a = hourly("2026-03-01", 20, pm25=60)
    conflict = pd.concat([a, a.iloc[:1].assign(pm25=90)])
    assert pollution_summary(conflict)[1][0]["已评天数"] == 0
    assert pollution_summary(pd.concat([a, a]))[1][0]["已评天数"] == 1
    assert pollution_summary(pd.concat([a[:19], a[:19]]))[1][0]["已评天数"] == 0


def test_concentration_summary_descriptive_only_when_unsupported():
    a = hourly("2026-03-01", pm25=86)
    mixed = a.copy()
    mixed.attrs[dataset.TIME_FLAG] = "sequence"
    for frame in (a.assign(station_id=None), a.assign(pressure_level_hpa=850),
                  a.drop(columns="timestamp"), mixed, hourly("2026-02-28", pm25=86),
                  hourly("2026-03-01", 19, pm25=90), hourly("2026-03-01 00:30", pm25=90)):
        chart, rows = pollution_summary(frame)
        assert chart is not None
        assert rows[0]["已评天数"] == 0 and rows[0]["超限率"] == "—"
        assert "超限" not in rows[0]["日均筛查"]
