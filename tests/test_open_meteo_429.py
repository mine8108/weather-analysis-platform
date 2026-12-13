"""Exercise the real streaming error paths with no upstream requests."""
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests
from starlette.exceptions import HTTPException

from api import forecast, observations, weather_sources


def _response(body, **headers):
    response = requests.Response()
    response.status_code = 429
    response.raw = BytesIO(body)
    response.headers.update(headers)
    return response


@pytest.mark.parametrize("url,params,operation", [
    (forecast.WEATHER, {"daily": "high", "current": "temp"}, "wall_weather"),
    (forecast.AIR, {"current": "pm10"}, "wall_air"),
    (forecast.WEATHER, {"hourly": "temp"}, "forecast_hourly"),
    (forecast.WEATHER, {"current": "temp"}, "forecast_current"),
    (forecast.AIR, {"hourly": "pm10"}, "forecast_air"),
    (forecast.SEARCH, {"name": "private-city"}, "geocoding"),
    (forecast.META, {}, "model_metadata"),
])
def test_429_logged_once_without_changing_cooldown(monkeypatch, caplog, url, params, operation):
    response = _response(b'{"reason":"Daily API request limit exceeded. private-reply"}', **{
        "Retry-After": "8123", "X-RateLimit-Window": "86400", "X-RateLimit-Limit": "10000.0",
        "X-RateLimit-Remaining": "0.0", "X-RateLimit-Reset": "1797206400", "Set-Cookie": "private-key"})
    get, reserve = Mock(return_value=response), Mock()
    monkeypatch.setattr(forecast.requests, "get", get)
    monkeypatch.setattr(forecast, "reserve_outbound", reserve)
    monkeypatch.setattr(forecast, "_cooldown", {})
    monkeypatch.setattr(forecast, "time", SimpleNamespace(monotonic=lambda: 100))
    for _ in range(2):
        with pytest.raises(HTTPException) as error:
            forecast._fetch("private-user", url, dict(params, latitude=21.98765))
        assert error.value.status_code == 502
        assert error.value.detail == f"{forecast._NAMES[url]} 请求受到上游限流。"
    assert forecast._cooldown[url][0] == 3700
    assert get.call_count == reserve.call_count == 1
    assert len(caplog.messages) == 1
    line = caplog.messages[0]
    assert all(field in line for field in ("status=429", "operation=" + operation, "at=", "+00:00",
               "reason=daily reason_source=body", "retry_after_s=8123", "cooldown_s=3600",
               "window_s=86400", "limit=10000.0", "remaining=0.0", "reset_unix=1797206400"))
    assert not any(value in line for value in ("private", "21.98765", "https://"))


@pytest.mark.parametrize("kind", ["weather", "air"])
def test_history_429_keeps_existing_error(monkeypatch, caplog, kind):
    get = Mock(return_value=_response(b'{"reason":"Too many concurrent requests"}'))
    monkeypatch.setattr(observations.requests, "get", get)
    monkeypatch.setattr(observations, "reserve_outbound", Mock())
    with pytest.raises(HTTPException) as error:
        observations.fetch_history("private-user", 21.98765, 111.23456, "2026-12-01", "2026-12-02", kind)
    assert error.value.status_code == 502 and error.value.detail == "数据源暂时不可用，请检查地点和日期后重试。"
    assert get.call_count == len(caplog.messages) == 1
    assert f"operation=history_{kind}" in caplog.text and "reason=concurrent" in caplog.text
    assert "private" not in caplog.text and "21.98765" not in caplog.text


@pytest.mark.parametrize("body,window,expected", [
    (b'{"reason":"Minutely API request limit exceeded."}', "", "minutely reason_source=body"),
    (b'{"reason":"Hourly API request limit exceeded."}', "", "hourly reason_source=body"),
    (b"<html>private</html>", "3600", "hourly reason_source=window"),
    (b'{"reason":"private"}', "invalid", "unknown reason_source=unknown"),
    (b'{"reason":"Daily API request limit exceeded.' + b"x" * 3000 + b'"}', "", "unknown reason_source=unknown"),
])
def test_only_allowlisted_fields(body, window, expected):
    response = _response(body, **{"Retry-After": "7\nprivate", "X-RateLimit-Window": window,
                                  "X-RateLimit-Remaining": "private"})
    fields = weather_sources.open_meteo_429_fields(response)
    assert response.raw.tell() <= 2048
    assert "reason=" + expected in fields and "retry_after_s=-" in fields and "remaining=-" in fields
    assert not any(value in fields for value in ("private", "invalid", "\n"))


def test_unreadable_429_still_falls_back_and_local_quota_is_not_logged(monkeypatch, caplog):
    response = _response(b"")
    response.iter_content = Mock(side_effect=requests.Timeout("private"))
    monkeypatch.setattr(forecast.requests, "get", Mock(return_value=response))
    monkeypatch.setattr(forecast, "reserve_outbound", Mock())
    monkeypatch.setattr(forecast, "_cooldown", {})
    city = forecast._suggestions()[0]
    key = forecast.city_id(city)
    original = forecast._batch_wall

    def batch(session, cities, air, dynamic):
        if dynamic:
            return {key: {"source": "Dynamical"}}
        return original(session, cities, air, dynamic)

    monkeypatch.setattr(forecast, "_batch_wall", batch)
    found, failures = forecast._refresh_wall(None, [city], False)
    assert found[key]["source"] == "Dynamical" and failures == ["Open-Meteo 请求受到上游限流。"]
    assert "reason=unknown" in caplog.text and "cooldown_s=60" in caplog.text
    assert "private" not in caplog.text
    monkeypatch.setattr(forecast, "reserve_outbound", Mock(side_effect=HTTPException(429, "local")))
    with pytest.raises(HTTPException) as error:
        forecast._fetch(None, forecast.AIR, {})
    assert error.value.status_code == 429 and len(caplog.messages) == 1


def test_other_providers_and_non_429_skip_diagnostics(monkeypatch, caplog):
    monkeypatch.setattr(forecast, "reserve_outbound", Mock())
    monkeypatch.setattr(forecast, "_cooldown", {})
    for url, status in [(forecast.REVERSE, 429), (forecast.WEATHER, 503)]:
        response = _response(b"")
        response.status_code = status
        response.iter_content = Mock(side_effect=AssertionError("unexpected diagnostic read"))
        monkeypatch.setattr(forecast.requests, "get", Mock(return_value=response))
        with pytest.raises(HTTPException) as error:
            forecast._fetch(None, url, {})
        assert error.value.status_code == 502
    assert len(caplog.messages) == 2 and "reason=" not in caplog.text
