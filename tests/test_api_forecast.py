"""Exercise the forecast endpoints without upstream credentials or network traffic."""
from io import BytesIO

import pandas as pd
import pytest
from starlette.applications import Starlette
from starlette.exceptions import HTTPException
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.testclient import TestClient

from api import forecast, forecast_air as airq, weather_sources as sources
from api.core import Session
from modules.nwp.figures import _wind_rose_stats, _high_temp_72h_panel
from modules.nwp.presentation import daily_forecasts, temperature_changes


@pytest.fixture
def client():
    app = Starlette(routes=forecast.routes)
    session = Session(uid="offline", offline=True)

    async def bind(request, call_next):
        request.state.session = session
        return await call_next(request)

    app.add_middleware(BaseHTTPMiddleware, dispatch=bind)
    with TestClient(app) as test:
        yield test


def _weather(session, url, params):
    grid = dict(latitude=float(params["latitude"]), longitude=float(params["longitude"]),
                timezone="Asia/Shanghai", utc_offset_seconds=28800)
    if "current" in params:
        stamp = forecast.datetime.now(forecast.BEIJING).isoformat(timespec="minutes")
        return {**grid, "current": {"time": stamp, "temperature_2m": 21, "carbon_monoxide": 2200,
                            "pm2_5": 60, "pm10": 90, "sulphur_dioxide": 5, "nitrogen_dioxide": 8, "ozone": 99}}
    days = params.get("forecast_days", 1)
    start = params.get("start_date", forecast.datetime.now(forecast.BEIJING).date())
    times = pd.date_range(start, periods=24 * days, freq="h")
    cols = {key: [2.0] * len(times) for key in params["hourly"].split(",")}
    if url == forecast.WEATHER:
        cols.update(temperature_2m=[20 + 2 * (i // 24) for i in range(len(times))])
    return {**grid, "hourly": {"time": times.astype(str).tolist(), **cols}}


def test_wall_and_quota(client, monkeypatch):
    cards = client.get("/api/weather").json()
    assert not cards["cities"] and not cards["cards"]
    assert [c["zh"] for c in cards["suggestions"]] == ["南昌", "上海", "重庆", "北京", "九江", "赣州"]
    assert client.post("/api/weather/search", json={"query": "39.2, 114.5"}).json()["cities"][0]["lat"] == 39.2
    assert client.post("/api/weather", json={"update": True}).json()["cards"] == []
    assert client.post("/api/weather/preferences", json={"cities": cards["suggestions"] + [cards["suggestions"][0]]}).status_code == 400
    city = client.post("/api/weather/search", json={"query": "南昌"}).json()["cities"][0]
    assert client.post("/api/weather/preferences", json={"cities": [city, city]}).status_code == 400
    assert client.post("/api/weather/preferences", json={"cities": [city]}).json()["cities"] == [city]
    assert client.post("/api/forecast", json={"lat": 28, "lon": 115, "days": 4}).status_code == 503
    assert client.post("/api/forecast", json={"city_id": "other"}).status_code == 400
    monkeypatch.setattr(forecast, "_fetch", _weather)
    wall = client.post("/api/weather", json={"update": True}).json()["cards"][0]
    assert wall["temperature"] == "21.0°" and wall["landmark"]["id"] == "nanchang"
    assert wall["aqi"] == "100" and wall["aqi_kind"] == "forecast"
    assert forecast._air_values({"carbon_monoxide": 2200})["co"] == pytest.approx(2.2)
    with pytest.raises(ValueError):
        forecast._wall_row({"current_units": {"carbon_monoxide": "mg/m³"},
                            "current": {"pm2_5": 130}}, True)
    assert client.post("/api/weather/preferences", json={"visible": False}).json()["visible"] is False
    assert client.get("/api/weather").json()["cities"] == [city]


def test_query_history_verification_and_download(client, monkeypatch):
    monkeypatch.setattr(forecast, "_fetch", _weather)
    data = {"lat": 38.0, "lon": 116.0, "days": 1}
    result = client.post("/api/forecast", json=data).json()
    token = {"request_id": result["context"]["request_id"]}
    assert result["summary"]["hours"] == 24 and result["horizon"]["present"] == 72
    assert "nan" not in result["analysis"]["summary"] and len(result["life"]) == 7
    assert all(result[k]["data"] for k in ("air", "wind", "heat"))
    assert all("%{y:.1f} °C" in t["hovertemplate"] for t in result["heat"]["data"])
    assert result["heat"]["layout"]["yaxis"]["tickformat"] == ".1f"
    for axis in ("yaxis", "yaxis2"):
        assert result["trend"]["figure"]["layout"][axis]["tickformat"] == ".1f"
    assert "累计48.0 mm" in result["analysis"]["summary"]
    assert client.post("/api/forecast/trend", json={**token, "hours": 6, "probability": True}).json()["hours"] == 6
    assert client.post("/api/forecast", json={**data, "lat": 100}).status_code == 400
    csv = client.post("/api/forecast/download", json=token)
    exported = pd.read_csv(BytesIO(csv.content), parse_dates=["timestamp", "precipitation_interval_start"])
    assert len(exported) == 25 and exported.temperature.count() == exported.precipitation.count() == 24
    assert pd.isna(exported.precipitation.iloc[0]) and pd.isna(exported.temperature.iloc[-1])
    assert exported.timestamp.iloc[-1] - exported.timestamp.iloc[0] == pd.Timedelta(days=1)
    assert exported.precipitation_interval_start.iloc[-1] == exported.timestamp.iloc[-2]
    assert exported.precipitation.sum() == result["summary"]["precipitation"] == 48
    assert client.post("/api/forecast", json={**data, "model": None}).status_code == 400
    second = client.post("/api/forecast", json={**data, "days": 3, "provider": "open_meteo"}).json()
    assert second["analysis"]["precision"]["temp_trend"]["diff_mean"] == 4
    assert client.post("/api/forecast/download", json=token).status_code == 409
    restore = client.post("/api/forecast/previous", json={"request_id": second["context"]["request_id"]})
    assert restore.json()["context"]["request_id"] == token["request_id"]
    obs = b"timestamp,temperature\n2026-01-01 00:00,18\n2026-01-01 01:00,21\n"
    check = client.post("/api/forecast/verify", data={**token, "source": "upload",
                        "start": "2026-01-01", "end": "2026-01-01"}, files={"file": ("obs.csv", obs)})
    assert check.status_code == 200, check.text
    assert check.json()["metrics"]["temperature"]["bias"] == 0.5
    assert len(check.json()["figures"]) == 3


def test_wind_rose_uses_the_north_sector_across_360():
    winds = pd.DataFrame({"wind_direction": [350., 10., 90.], "wind_speed": [2., 5., 0.]})
    stats = _wind_rose_stats(winds)
    assert stats["dominant_en"] == "N" and stats["dominant_pct"] == 100
    assert stats["calm_pct"] == 33


def test_local_verification_pairs_files_without_an_online_result(client, monkeypatch):
    monkeypatch.setattr(forecast, "_fetch", lambda *_: pytest.fail("local verification called a provider"))
    pred = b"timestamp,temperature,wind_speed\n2024-02-01 00:00,22,3\n2024-02-01 01:00,18,2\n"
    obs = b"timestamp,temperature,wind_speed\n2024-02-01 00:00,21,2\n2024-02-01 01:00,19,1\n"
    files = {"file": ("obs.csv", obs), "forecast": ("fc.csv", pred)}
    response = client.post("/api/forecast/verify", data={"mode": "local", "source": "upload"}, files=files)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["metrics"]["temperature"]["bias"] == 0
    assert result["metrics"]["wind_speed"]["bias"] == 1
    plots = client.post("/api/forecast/variable", json={"token": result["token"], "variable": "wind_speed"})
    assert plots.json()[1]["data"][1]["name"] == "本地预报"
    assert client.get("/api/forecast").json()["context"] is None


def test_strict_gfs_fallback_and_independent_air(client, monkeypatch):
    monkeypatch.setattr(forecast, "secret", lambda _: None)
    calls = []

    def fetch(session, url, params):
        calls.append(url)
        if url == forecast.WEATHER:
            assert params["models"] == "ncep_gfs013"
            # A 200 response with no numerical temperatures must trigger fallback.
            data = _weather(session, url, params)
            data["hourly"]["temperature_2m"] = [None] * len(data["hourly"]["time"])
            return data
        if url == forecast.AIR:
            raise HTTPException(502, "空气质量接口超时。")
        assert url == sources.DYNAMICAL
        assert params["queries"][0]["dataProductId"] == "noaa-gfs-forecast"
        init = pd.Timestamp.now(tz="UTC").floor("h") - pd.Timedelta(hours=5)
        leads = [*range(121), *range(123, 193, 3)]
        run = {"initTime": init.isoformat(), "leadTimeHours": leads,
               "validTimes": [(init + pd.Timedelta(hours=h)).isoformat() for h in leads],
               "data": {k: [v] * len(leads) for k, v in zip(sources.UNITS, [20.1467, 65, 3, 4, .001], strict=True)}}
        return {"results": [{"queryId": "0", "dataProduct": {"id": sources.PRODUCT},
                             "point": {"selected": {"latitude": 40, "longitude": 116}},
                             "variables": {k: {"unit": u} for k, u in sources.UNITS.items()}, "forecasts": [run]}]}

    monkeypatch.setattr(forecast, "_fetch", fetch)
    query = dict(lat=40., lon=116., days=7)
    result = client.post("/api/forecast", json=query).json()
    assert calls == [forecast.WEATHER, sources.DYNAMICAL, forecast.AIR]
    ctx = result["context"]
    assert ctx["provider"] == "dynamical" and ctx["model"] == "gfs"
    assert result["air"] is None and result["horizon"]["present"] == 72
    assert any("缺少天气码" in item["advice"] for item in result["life"])
    response = client.post("/api/forecast/download", json={"request_id": ctx["request_id"]})
    csv = pd.read_csv(BytesIO(response.content))
    assert csv.forecast_source.eq(ctx["source"]).all() and csv.init_time_utc.notna().all()
    assert csv.temperature.eq(20.1467).all() and result["summary"]["maximum"]["value"] == 20.1467
    assert csv.wind_speed.eq(5).all()
    assert csv.precipitation.dropna().iloc[-1] == pytest.approx(3.6)
    assert csv.precipitation_3h.dropna().iloc[0] == pytest.approx(10.8)
    assert csv.loc[csv.precipitation_3h.notna(), "precipitation"].isna().all()
    assert len(result["daily"]) == 7
    assert result["summary"]["three_count"] == csv.precipitation_3h.count()
    assert result["summary"]["three_total"] == pytest.approx(csv.precipitation_3h.sum())
    assert result["trend"]["native"]
    changed = client.post("/api/forecast/trend", json=dict(request_id=ctx["request_id"], hours=6, native=False)).json()
    assert not changed["native"] and not any("原生" in t["name"] for t in changed["figure"]["data"] if "name" in t)
    assert changed["figure"]["layout"]["yaxis2"]["tickformat"] == ".1f"
    assert result["daily"][0]["high"] == pytest.approx(20.1467)
    assert client.post("/api/forecast", json=dict(query, provider="open_meteo")).status_code == 502
    assert client.post("/api/forecast", json=dict(query, provider="7timer")).status_code == 400
    assert client.get("/api/forecast").json()["context"]["request_id"] == ctx["request_id"]


def test_last_midnight_is_optional_and_double_failure_preserves_result(client, monkeypatch):
    def short(session, url, params):
        assert url != sources.DYNAMICAL
        if url == forecast.WEATHER and "hourly" in params:
            assert params["forecast_days"] == 8
            params = dict(params, forecast_days=7)
        return _weather(session, url, params)

    monkeypatch.setattr(forecast, "_fetch", short)
    query = dict(lat=40., lon=116., days=7)
    result = client.post("/api/forecast", json=query).json()
    assert result["context"]["provider"] == "open_meteo"
    assert result["daily"][-1]["rain_hours"] == 23
    assert result["daily"][-1]["rain"] == 46
    calls = []

    def fail(session, url, params):
        calls.append(url)
        raise HTTPException(502, "上游超时。")

    monkeypatch.setattr(forecast, "_fetch", fail)
    resp = client.post("/api/forecast", json=dict(query, lat=35.))
    assert resp.status_code == 502 and "两个 GFS 渠道均不可用" in resp.text
    assert calls == [forecast.WEATHER, sources.DYNAMICAL]
    assert client.get("/api/forecast").json()["context"]["request_id"] == result["context"]["request_id"]


def test_site_limit_does_not_trigger_fallback(client, monkeypatch):
    def limited(session, url, params):
        assert url == forecast.WEATHER
        raise HTTPException(429, "当日配额已用完。")
    monkeypatch.setattr(forecast, "_fetch", limited)
    assert client.post("/api/forecast", json=dict(lat=40., lon=116.)).status_code == 429


def test_standalone_air_when_no_gfs_result(client, monkeypatch):
    def air_only(session, url, params):
        assert url == forecast.AIR
        return _weather(session, url, params)
    monkeypatch.setattr(forecast, "_fetch", air_only)
    response = client.post("/api/forecast/air", json=dict(lat=39., lon=116., days=7)).json()
    assert response["aq_standard"] == "HJ 633—2026"
    assert response["air_info"]["count"] == 168 and response["air_info"]["source"] == airq.CAMS_NAME
    assert response["air"]["data"][0]["name"] == "AQI 模式估算"
    assert client.get("/api/forecast").json()["context"] is None
    assert client.post("/api/forecast/air", json=dict(lat=95., lon=115.)).status_code == 400
    assert client.post("/api/forecast/air", json=dict(lat=39., lon=116., days=20)).status_code == 400


def test_wall_retries_only_the_missing_city(monkeypatch):
    batch = [dict(zh="甲", lat=40., lon=116.), dict(zh="乙", lat=30., lon=115.)]
    def fetch(session, url, params):
        if url == forecast.WEATHER:
            stamp = forecast.datetime.now(forecast.BEIJING).isoformat(timespec="minutes")
            return [{"latitude": 40, "longitude": 116, "current": {"time": stamp, "temperature_2m": 16}}, {}]
        if url == sources.DYNAMICAL:
            assert len(params["queries"]) == 1 and params["queries"][0]["location"]["latitude"] == 30.
            raise HTTPException(502, "模拟中断")
        assert url == sources.TIMER and params["lat"] == 30.
        init = pd.Timestamp.now(tz="UTC").floor("h") - pd.Timedelta(hours=3)
        return {"product": "civil", "init": init.strftime("%Y%m%d%H"),
                "dataseries": [{"timepoint": 3, "temp2m": 17, "weather": "clearday", "rh2m": "60%"}]}
    monkeypatch.setattr(forecast, "_fetch", fetch)
    found, _ = forecast._refresh_wall(None, batch, False)
    first, last = [found[forecast.city_id(c)] for c in batch]
    assert first["source"] == "Open-Meteo" and first["temp"] == 16
    assert last["source"].startswith("7Timer!") and last["temp"] == 17 and last["wind"] is None


def test_wall_ranges_require_a_complete_beijing_day_or_forward_window():
    as_of = pd.Timestamp("2026-12-13T13:49Z")  # 21:49 Beijing
    times = pd.date_range("2026-12-12T16:00Z", periods=48, freq="h")
    hourly = dict(time=times.tolist(), temperature_2m=list(range(-10, 38)))
    daily = dict(time=["2026-12-12", "2026-12-13"], temperature_2m_min=[-12, 0], temperature_2m_max=[5, 14])
    row = dict(current={"time": "2026-12-13T21:45", "temperature_2m": 11}, daily=daily, hourly=hourly)
    today = forecast._wall_row(row, False, as_of)
    assert (today["range_period"], today["t_min"], today["t_max"]) == ("today", 0, 14)
    daily["temperature_2m_min"][1] = None
    full = forecast._wall_row(row, False, as_of)
    assert (full["range_period"], full["t_min"], full["t_max"]) == ("today", -10, 13)
    hourly["temperature_2m"][2] = None
    ahead = forecast._wall_row(row, False, as_of)
    assert (ahead["range_period"], ahead["t_min"], ahead["t_max"]) == ("next24", 12, 35)
    hourly["temperature_2m"][30] = None
    assert "range_period" not in forecast._wall_row(row, False, as_of)
    coarse = sources.wall_temperatures(dict(time=times[23:47:3].tolist(), temperature_2m=list(range(8))),
                                        as_of, step=3)
    assert coarse["range_period"] == "next24" and coarse["trend"]["step"] == 3
    assert coarse["trend"]["first"] == "2026-12-13T23:00" and coarse["t_max"] == 7


def test_wall_limited_primary_keeps_gfs_range_and_precipitation_art(monkeypatch):
    from datetime import datetime
    from collections import OrderedDict

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 13, 21, 49, tzinfo=forecast.BEIJING).astimezone(tz)

    monkeypatch.setattr(forecast, "datetime", Clock)
    monkeypatch.setattr(forecast, "_wall_cache", OrderedDict())
    city = dict(zh="上海", lat=31.23, lon=121.47)
    session = Session("wall", client=object(), state={"metadata": {"cities": [city]}})
    init = pd.Timestamp("2026-12-13T06:00Z")
    times = pd.date_range(init, periods=49, freq="h")
    data = {key: [v]*49 for key, v in zip(sources.UNITS, [11, 84, 3, 4, .001], strict=True)}
    data.update({sources.RAIN: [1]*49, sources.SNOW: [0]*49})
    data["temperature_2m"][8:10] = [7, 12]
    run = dict(initTime=init.isoformat(), leadTimeHours=list(range(49)), validTimes=times.astype(str).tolist(), data=data)
    row = dict(queryId="0", dataProduct={"id": sources.PRODUCT}, forecasts=[run],
               point={"selected": {"latitude": 31.25, "longitude": 121.5}},
               variables={k: {"unit": u} for k, u in {**sources.UNITS, sources.RAIN: "1", sources.SNOW: "1"}.items()})
    calls = []

    def fetch(session, url, params):
        calls.append(url)
        if url == forecast.WEATHER:
            raise HTTPException(502, "Open-Meteo 请求受到上游限流。")
        if url == forecast.AIR:
            return _weather(session, url, params)
        assert url == sources.DYNAMICAL and sources.RAIN in params["queries"][0]["variables"]
        return {"results": [row]}

    monkeypatch.setattr(forecast, "_fetch", fetch)
    card = forecast._wall(session, update=True)["cards"][0]
    assert card["source"] == "Dynamical · GFS" and card["condition"] == "有降水"
    assert card["art"]["image"]["key"] == "shanghai-rain-night" and card["art"]["night"]
    assert not card["art"]["downpour"]
    assert card["temperature_range"] == dict(period="next24", first="2026-12-13T22:00", step=1, low=7, high=12)
    assert forecast._wall(session, update=True, force=True)["cards"][0] == card
    assert calls == [forecast.WEATHER, sources.DYNAMICAL, forecast.AIR]
    data[sources.SNOW][7] = 1
    mixed = sources.dynamical_weather(row, city, Clock.now(forecast.BEIJING))
    assert mixed["code"] is None and mixed["precipitation_art"] == "overcast"
    assert sources.RAIN not in sources.queries([city])["queries"][0]["variables"]
    key = forecast.city_id(city)
    session.state["wall_weather"][key][1]["wall_date"] = "2026-12-12"
    stale = forecast._wall(session, update=False)["cards"][0]
    assert stale["stale"] and stale["temperature_range"] is None
    # Editing one account's cache must not make the public snapshot stale for another.
    other = Session("other", client=object(), state={"metadata": {"cities": [city]}})
    fresh = forecast._wall(other, update=False)["cards"][0]
    assert not fresh["stale"] and fresh["temperature_range"] == card["temperature_range"]
    assert other.state["wall_weather"][key][1]["trend"] is not session.state["wall_weather"][key][1]["trend"]


def test_hourly_aqi_2026_rounding_thresholds_and_missing():
    # HJ 633—2026, table 3. Standard reference concentrations are rounded before IAQI.
    pollutants = dict(pm2_5=60, pm10=120, so2=500, no2=200, co=10, o3=200)
    assert airq.estimate(pollutants)["aqi"] == 100
    assert airq.estimate(dict(pollutants, pm2_5=60.5))["aqi"] == 100
    raised = airq.estimate(dict(pollutants, pm2_5=60.6))
    assert raised["aqi"] == 101 and raised["primary"] == "PM2.5"
    assert airq.estimate(dict(pollutants, pm10=121))["aqi"] == 101
    assert airq.estimate(dict(pollutants, co=10.1))["aqi"] == 101
    assert airq.estimate(dict(pollutants, so2=850))["aqi"] == 200
    assert airq.estimate(dict(pollutants, pm2_5=None))["aqi"] is None
    assert airq.estimate(dict(pollutants, pm10=250, pm2_5=None))["aqi"] == 150


def test_air_backup_forecast_then_observation(monkeypatch):
    session = Session("test")
    city = dict(zh="廊坊", lat=39.96, lon=116.79)
    stamp = pd.Timestamp("2026-12-12T22:00:00+08:00")
    sample = dict(coord=dict(lat=39.96, lon=116.79), list=[
        dict(dt=int(stamp.timestamp()), main=dict(aqi=1),
             components=dict(pm2_5=61, pm10=65, so2=12, no2=28, co=2010, o3=32))])
    monkeypatch.setattr(forecast, "secret", lambda _: "fixture")
    monkeypatch.setattr(forecast, "_fetch", lambda session, url, params: sample)
    frame, info = forecast._backup_air(session, city, stamp, days=7)
    assert frame.iloc[0].aqi == 101 and frame.iloc[0].co == pytest.approx(2.01)
    assert info["kind"] == "forecast" and frame.iloc[0].timestamp.hour == 22
    assert forecast._backup_air(session, city, stamp)[1]["aqi"] == 101
    assert airq.openweather_frame(dict(sample, coord=[39.96, 116.79]), city, stamp).iloc[0].aqi == 101
    with pytest.raises(ValueError):
        airq.openweather_frame(dict(sample, coord=[39.96, 117.79]), city, stamp)
    monkeypatch.setattr(forecast, "secret", lambda _: None)
    monkeypatch.setattr(forecast, "_observations", {})
    head = "date,hour,type,廊坊,北京\n".encode()
    tail = b"20261212,21,AQI,88,39\n20261212,22,AQI,93,45\n"
    monkeypatch.setattr(forecast, "_fetch", lambda s, u, p: (tail if p["tail"] else head, 206, "same"))
    frame, obs = forecast._backup_air(session, city, stamp, days=7)
    assert frame is None and obs["kind"] == "observed" and obs["aqi"] == 93
    rows = airq.monitoring_rows(head, tail, stamp.date())
    forecast._observations[stamp.date()] = (-1000, rows)

    def timeout(*_):
        raise HTTPException(502, "城市监测连接超时。")

    monkeypatch.setattr(forecast, "_fetch", timeout)
    _, previous = forecast._backup_air(session, city, stamp + pd.Timedelta(hours=1), days=7)
    assert previous["aqi"] == 93 and "上次更新" in previous["source"]
    assert airq.observed(rows, city, stamp + pd.Timedelta(hours=5)) is None
    assert airq.observed(rows, city, stamp - pd.Timedelta(hours=2)) is None
    assert airq.observed(rows, dict(city, zh="南昌"), stamp) is None


def test_daily_native_rain_boundaries_and_cooling():
    t = pd.to_datetime(["2026-12-12 22:00", "2026-12-12 23:00", "2026-12-13 00:00",
                        "2026-12-13 03:00", "2026-12-13 22:00", "2026-12-14 01:00"])
    data = pd.DataFrame(dict(timestamp=t, temperature=[-1, 0, -2, -3, -8, -15],
                             precipitation=[1., 1., 2., None, None, None],
                             precipitation_3h=[None, None, None, 3., 4., 9.]))
    days = daily_forecasts(data.iloc[:-1], data)
    assert days[0]["rain"] == 4 and days[0]["rain_hours"] == 3
    assert days[1]["rain"] == 7 and days[1]["rain_hours"] == 6
    delta = temperature_changes(data)
    assert delta["drop"] == 7 and delta["pairs"] == 1
    assert temperature_changes(data.iloc[:3])["drop"] is None
    winter = _high_temp_72h_panel(data, False)
    assert winter.layout.yaxis.range[1] < 10 and [s.y0 for s in winter.layout.shapes] == [0]
    summer = _high_temp_72h_panel(data.assign(temperature=[28, 31, 35, 36, 38, 40]), False)
    assert [s.y0 for s in summer.layout.shapes] == [35, 37, 40]


def test_city_night_paintings_match_the_current_forecast():
    from modules.city_landmarks import landmark_for_city
    from modules.weather_scenes import places, scene_for

    for city in places().values():
        mark = landmark_for_city(city)
        if not mark:
            continue
        for code, kind in [(0, "clear"), (1, "overcast"), (2, "overcast"), (3, "overcast"), (61, "rain")]:
            wall = scene_for(city, code, 0)
            hero = scene_for(city, code, 0, large=True)
            expected = f"{mark['id']}-{kind}-night"
            assert wall["night"] and hero["night"]
            assert wall["image"]["key"] == expected == hero["image"]["key"]
            assert "avif" in wall["image"] and "avif" not in hero["image"]


def test_directory_preview_does_not_change_favourites(client, monkeypatch):
    from modules.weather_scenes import forecast_scene, scene_for

    places = client.get("/api/weather/directory").json()["cities"]
    assert len(places) == len({p["id"] for p in places}) == 300
    assert sum(bool(c["landmark"]) for c in places) == 41
    city = {c["zh"]: c for c in places}
    jiujiang, hangzhou = city["九江"], city["杭州"]
    assert scene_for(jiujiang, 61, 1)["image"]["key"] == "sky-rain"
    assert scene_for(city["三亚"], 71, 1)["image"]["key"] == "sky-snow"
    assert scene_for(city["哈尔滨"], 71, 0)["image"]["key"] == "harbin-snow"
    assert scene_for(city["哈尔滨"], None, 0) is None
    night = scene_for(hangzhou, 3, 0)
    assert night["night"] and night["overcast"] and night["image"]["key"] == "hangzhou-overcast-night"
    assert scene_for(hangzhou, 3, 1)["image"]["key"] == "hangzhou-overcast"
    assert night["fallback"] == scene_for(jiujiang, 3, 0)["image"]
    assert night["fallback"]["key"] == "sky-overcast"
    cloudy = scene_for(hangzhou, 2, 0)
    assert cloudy["image"] == night["image"] and not cloudy["overcast"]
    assert cloudy["fallback"]["key"] == "sky-cloud"
    assert scene_for(hangzhou, 2, 1)["image"]["key"] == "hangzhou-cloud"
    assert scene_for(jiujiang, 0, 0)["image"]["key"] == "sky-night"
    assert scene_for(hangzhou, 45, 0)["image"]["key"] == "hangzhou-fog"
    rain = scene_for(hangzhou, 61, 1)
    for code in (65, 82, 97, 99):
        storm = scene_for(hangzhou, code, 1)
        assert storm["downpour"] and storm["image"] == rain["image"]
        dark = scene_for(hangzhou, code, 0)
        assert dark["downpour"] and dark["image"] == scene_for(hangzhou, 61, 0)["image"]
        assert dark["image"]["key"] == "hangzhou-rain-night"
    for code in (51, 61, 63, 71, 81, 95):
        assert not scene_for(hangzhou, code, 0)["downpour"]
    assert not scene_for(hangzhou, None, 0, precipitation="rain")["downpour"]
    big = forecast_scene(hangzhou, "强阵雨")
    assert big["downpour"] and big["image"] == forecast_scene(hangzhou, "小雨")["image"]
    assert "avif" not in big["image"] and "/scenes/" in big["image"]["src"]
    fav = client.get("/api/weather").json()["suggestions"]
    saved = client.post("/api/weather/preferences", json={"cities": fav}).json()["cities"]
    assert client.post("/api/weather/preferences", json={"cities": fav + [hangzhou]}).status_code == 400
    monkeypatch.setattr(forecast, "_fetch", _weather)
    result = client.post("/api/forecast", json={"city_id": hangzhou["id"], "source": "wall"}).json()
    assert result["context"]["city"]["name"] == "杭州" and result["context"]["source_route"] == "wall"
    assert result["context"]["city"]["region"] == "浙江省"
    assert client.get("/api/weather").json()["cities"] == saved


def test_overlapping_batches_share_only_common_coordinates(monkeypatch):
    from collections import OrderedDict
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    monkeypatch.setattr(forecast, "_wall_cache", OrderedDict())
    monkeypatch.setattr(forecast, "_wall_inflight", {})
    first, second = Event(), Event()
    a, b, c = forecast._suggestions()[:3]
    calls = []

    def query(session, batch, air):
        calls.append([x["zh"] for x in batch])
        if session.uid == "one":
            first.set()
            assert second.wait(5)
        else:
            second.set()
        stamp = forecast.datetime.now(forecast.BEIJING).isoformat(timespec="minutes")
        return {forecast.city_id(x): {"temp": x["lat"], "valid_at": stamp} for x in batch}, []

    monkeypatch.setattr(forecast, "_refresh_wall", query)

    def read(uid, cities):
        return forecast._shared_refresh(Session(uid), cities, False, "weather", 900, False,
                                        forecast.time.monotonic())[0]

    with ThreadPoolExecutor(2) as pool:
        left = pool.submit(read, "one", [a, b])
        assert first.wait(5)
        right = pool.submit(read, "two", [b, c])
        assert set(left.result()) == {forecast.city_id(a), forecast.city_id(b)}
        assert set(right.result()) == {forecast.city_id(b), forecast.city_id(c)}
    assert read("three", [b])[forecast.city_id(b)][1]["temp"] == b["lat"]
    assert calls == [[a["zh"], b["zh"]], [c["zh"]]]
    assert not forecast._wall_inflight


def test_failed_batch_can_retry_and_city_observations_stay_local(monkeypatch):
    from collections import OrderedDict

    monkeypatch.setattr(forecast, "_wall_cache", OrderedDict())
    monkeypatch.setattr(forecast, "_wall_inflight", {})
    city = forecast._suggestions()[0]
    key = forecast.city_id(city)

    def fail(*args):
        raise RuntimeError("fixture")

    def read():
        return forecast._shared_refresh(Session("one"), [city], True, "air", 1800, False,
                                        forecast.time.monotonic())[0]

    monkeypatch.setattr(forecast, "_refresh_wall", fail)
    with pytest.raises(RuntimeError):
        read()
    assert not forecast._wall_inflight
    row = {"kind": "observed", "city": city["zh"], "aqi": 50}
    monkeypatch.setattr(forecast, "_refresh_wall", lambda *_: ({key: row}, []))
    assert read()[key][1] == row
    assert not forecast._wall_inflight and not forecast._wall_cache


def test_concurrent_air_fallback_reuses_public_rows_not_account_city(monkeypatch):
    from collections import OrderedDict
    from concurrent.futures import Future, ThreadPoolExecutor
    from threading import Event
    from types import SimpleNamespace

    # Simulate a still-current national issue whose ten-minute fetch TTL has expired.
    now = forecast.datetime(2026, 12, 13, 21)
    monkeypatch.setattr(forecast, "datetime", SimpleNamespace(now=lambda tz: now.replace(tzinfo=tz)))
    a, b, c = forecast._suggestions()[:3]
    rows = [(now, {a["zh"]: 42, b["zh"]: 65, c["zh"]: 31})]
    monkeypatch.setattr(forecast, "_observations", {now.date(): (forecast.time.monotonic() - 601, rows)})
    monkeypatch.setattr(forecast, "_wall_cache", OrderedDict())
    monkeypatch.setattr(forecast, "_wall_inflight", {})
    monkeypatch.setattr(forecast, "secret", lambda *_: None)
    first, waiting = Event(), Event()
    calls = []

    class Joined(Future):
        def result(self, timeout=None):
            waiting.set()
            return super().result(timeout)

    def unavailable(session, url, params):
        calls.append((session.uid, url))
        if url == forecast.AIR:
            first.set()
            assert waiting.wait(5)
        raise HTTPException(502, "模拟上游中断")

    monkeypatch.setattr(forecast, "Future", Joined)
    monkeypatch.setattr(forecast, "_fetch", unavailable)
    key = forecast.city_id(a)

    def read(uid, cities):
        return forecast._shared_refresh(Session(uid), cities, True, "air", 1800, False,
                                        forecast.time.monotonic())[0]

    with ThreadPoolExecutor(2) as pool:
        owner = pool.submit(read, "owner", [a, c])
        assert first.wait(5)
        other = pool.submit(read, "other", [dict(a, zh=b["zh"])])
        entry = owner.result(timeout=8)
        follower = other.result(timeout=8)
    assert entry[key][1]["aqi"] == 42 and entry[forecast.city_id(c)][1]["aqi"] == 31
    # The follower's label says Shanghai, but the coordinates are in Nanchang.
    # A contradictory label must neither inherit the owner's reading nor pick
    # Shanghai's city-level observation by name alone.
    assert not follower
    assert "上次更新" in entry[key][1]["source"]
    assert calls == [("owner", forecast.AIR), ("owner", airq.CITY)]
    assert not forecast._wall_inflight and not forecast._wall_cache
