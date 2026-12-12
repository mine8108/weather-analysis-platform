"""Exercise the forecast endpoints without upstream credentials or network traffic."""
from io import BytesIO

import pandas as pd
import pytest
from starlette.applications import Starlette
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.testclient import TestClient

from api import forecast
from api.core import Session
from modules.nwp.figures import _wind_rose_stats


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
    if "hourly" not in params:
        return {"current": {"time": "2026-01-02T15:30", "temperature_2m": 21, "carbon_monoxide": 2200}}
    days = params.get("forecast_days", 1)
    start = params.get("start_date", pd.Timestamp.now(tz="Asia/Shanghai").date())
    times = pd.date_range(start, periods=24 * days, freq="h")
    cols = {key: [2.0] * len(times) for key in params["hourly"].split(",")}
    if url == forecast.WEATHER:
        cols.update(temperature_2m=[20 + 2 * (i // 24) for i in range(len(times))])
    return {"hourly": {"time": times.astype(str).tolist(), **cols}}


def test_wall_and_quota(client, monkeypatch):
    cards = client.get("/api/weather").json()
    assert not cards["cities"] and len(cards["suggestions"]) == 3
    assert client.post("/api/weather/search", json={"query": "39.2, 114.5"}).json()["cities"][0]["lat"] == 39.2
    assert not any(c["loaded"] for c in cards["cards"])
    city = client.post("/api/weather/search", json={"query": "南昌"}).json()["cities"][0]
    assert client.post("/api/weather/preferences", json={"cities": [city, city]}).status_code == 400
    assert client.post("/api/weather/preferences", json={"cities": [city]}).json()["cities"] == [city]
    assert client.post("/api/forecast", json={"lat": 28, "lon": 115, "days": 4}).status_code == 503
    assert client.post("/api/forecast", json={"city_id": "other"}).status_code == 400
    monkeypatch.setattr(forecast, "_fetch", _weather)
    wall = client.post("/api/weather", json={"update": True}).json()["cards"][0]
    assert wall["temperature"] == "21°" and wall["landmark"]["id"] == "nanchang"
    assert forecast._air_values({"carbon_monoxide": 2200})["co"] == pytest.approx(2.2)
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
    assert client.post("/api/forecast/trend", json={**token, "hours": 6, "probability": True}).json()["hours"] == 6
    assert client.post("/api/forecast", json={**data, "lat": 100}).status_code == 400
    csv = client.post("/api/forecast/download", json=token)
    assert len(pd.read_csv(BytesIO(csv.content))) == 24
    second = client.post("/api/forecast", json={**data, "days": 3, "model": None}).json()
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
