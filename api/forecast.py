"""Weather and forecast endpoints. Only server-held clients access quota and GFS RPCs."""
from __future__ import annotations

import csv
import json
import logging
import threading
import time
from collections import OrderedDict
from concurrent.futures import Future, TimeoutError
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
from functools import cache
from zoneinfo import ZoneInfo
from uuid import uuid4

import numpy as np
import pandas as pd
import requests
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.routing import Route

from api import forecast_air as airq, weather_sources as sources
from api.core import download, json_response, reserve_outbound, secret
from config import LIFE_INDEX_META
from modules import gfs_cache, verify
from modules.chart_theme import apply as apply_theme
from modules.city_catalog import (
    CITY_LIBRARY, MAX_CITIES, _clean_city_name, _normalize_city, parse_lat_lon,
)
from modules.forecast_context import commit_success, make_intent, restore_previous
from modules.nwp.calc import _calc_life_indices, analyze_context, heat_index
from modules.nwp.contract import (
    _FC_HOURLY, _cache_covers_today, _gfs_cache_coords, _gfs_forecast_cache_key,
    _gfs_df_to_records, _gfs_records_to_df,
)
from modules.nwp.figures import _high_temp_72h_panel, _wind_rose_chart, air_quality_aqi_chart
from modules.nwp.presentation import (
    chart_rain_windows, daily_forecasts, forecast_figure, forecast_summary, numeric_series, temperature_changes,
)
from modules.nwp.time_window import (
    beijing_time, beijing_times, calendar_forecast, calendar_precipitation, forecast_export_frame,
    forward_rainfall, future_hourly_forecast,
)
from modules.report.base import export_data_csv
from modules.warn_rules import threshold_context
from modules.weather_scenes import RECOMMENDED, forecast_scene, places, scene_for
from modules.weather_view_model import WEATHER_LABELS, build_cards, city_id, number

BEIJING = ZoneInfo("Asia/Shanghai")
WEATHER = "https://api.open-meteo.com/v1/forecast"
AIR = "https://air-quality-api.open-meteo.com/v1/air-quality"
META = "https://api.open-meteo.com/data/ncep_gfs013/static/meta.json"
SEARCH = "https://geocoding-api.open-meteo.com/v1/search"
REVERSE = "https://api.bigdatacloud.net/data/reverse-geocode-client"
POLLUTANTS = {"pm2_5": "pm2_5", "pm10": "pm10", "co": "carbon_monoxide",
              "no2": "nitrogen_dioxide", "so2": "sulphur_dioxide", "o3": "ozone"}
FIELDS = dict(zip(("temperature", "humidity", "apparent_temperature", "precipitation",
                   "wind_speed", "wind_direction", "weather_code", "precipitation_probability"),
                  _FC_HOURLY, strict=True))
BAD_DATA = "气象服务暂未提供有效数据，请稍后重试。"
LOG = logging.getLogger(__name__)
_NAMES = {WEATHER: "Open-Meteo", AIR: "Open-Meteo AQ", SEARCH: "Open-Meteo 地名",
          META: "Open-Meteo 模式更新", airq.OWM: "OpenWeather", airq.CITY: "城市监测",
          REVERSE: "地名服务", sources.DYNAMICAL: "Dynamical", sources.TIMER: "7Timer!"}
_BAD_ROW = (ValueError, TypeError, IndexError, KeyError, AttributeError, OverflowError)
_cooldown = {}
_wall_cache = OrderedDict()
_wall_inflight = {}
_observations = {}
_model_meta = {}
_lock = threading.Lock()


def _open_meteo_operation(url, params):
    # Shared endpoints. Identify the request shape without logging any values.
    if url == WEATHER:
        if "daily" in params:
            return "wall_weather"
        return "forecast_current" if "current" in params else "forecast_hourly"
    if url == AIR:
        return "wall_air" if "current" in params else "forecast_air"
    return {SEARCH: "geocoding", META: "model_metadata"}.get(url)


def _failure(url, reason, started, *, response=None, params=None, wait=0):
    name = _NAMES[url]
    code = response.status_code if response is not None else 0
    elapsed = (time.monotonic() - started) * 1000
    message = ("请求受到上游限流" if code == 429 else "连接超时" if reason == "timeout"
               else f"服务返回 HTTP {code}" if code else "连接失败" if reason == "network"
               else "数据校验失败")
    detail = f"{name} {message}。"
    if wait:
        with _lock:
            _cooldown[url] = (time.monotonic() + wait, detail)
    # Set the original cooldown before inspecting the error stream, outside the lock.
    extra = ""
    if code == 429 and (operation := _open_meteo_operation(url, params)):
        extra = f" operation={operation} cooldown_s={wait} {sources.open_meteo_429_fields(response)}"
    LOG.warning("weather provider=%s status=%d category=%s elapsed_ms=%d%s",
                name, code, reason, elapsed, extra)
    return HTTPException(502, detail)


def _fetch(session, url, params):
    # Closed server-side allowlist. Only actual network calls consume user quota.
    if url not in _NAMES:
        raise ValueError("Unknown weather provider")
    started = time.monotonic()
    with _lock:
        until, detail = _cooldown.get(url, (0, ""))
    if until > started:
        raise HTTPException(502, detail)
    reserve_outbound(session)
    try:
        target = url
        options = dict(timeout=(3, 12 if url == sources.DYNAMICAL else 7), stream=True, allow_redirects=False)
        if url == airq.CITY:
            # Only the fixed national header and most recent hourly rows are needed.
            target = url + params["day"].strftime("%Y%m%d") + ".csv"
            options.update(headers={"Range": "bytes=-45000" if params["tail"] else "bytes=0-8191",
                                    "Accept-Encoding": "identity"}, timeout=(3, 5))
            params = None
        elif url == META:
            options["timeout"] = (2, 3)
        if url == sources.TIMER:
            options["timeout"] = (2, 3)
        response = (requests.post(url, json=params, **options) if url == sources.DYNAMICAL
                    else requests.get(target, params=params, **options))
        with response as r:
            if r.status_code != 200 and not (url == airq.CITY and r.status_code == 206):
                wait = 15 if r.status_code >= 500 else 0
                if r.status_code == 429:
                    retry = r.headers.get("Retry-After", "")
                    wait = min(3600, max(10, int(retry))) if retry.isdecimal() and len(retry) < 7 else 60
                raise _failure(url, "http", started, response=r, params=params, wait=wait)
            raw = bytearray()
            for chunk in r.iter_content(65536):
                raw.extend(chunk)
                if url == airq.CITY and (len(raw) > 700_000 or time.monotonic() - started > 9):
                    raise _failure(url, "timeout", started, wait=120)
                if len(raw) > 5 * 1024 * 1024:
                    raise HTTPException(502, "气象服务响应过大，请缩短日期区间。")
            if url == airq.CITY:
                return bytes(raw), r.status_code, r.headers.get("Last-Modified")
            result = json.loads(raw)
    except requests.Timeout:
        raise _failure(url, "timeout", started, wait=15) from None
    except requests.RequestException:
        raise _failure(url, "network", started, wait=15) from None
    except (ValueError, RecursionError):
        raise _failure(url, "json", started) from None
    if not isinstance(result, (dict, list)):
        raise _failure(url, "structure", started)
    return result


def _cities(raw):
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (ValueError, RecursionError):
            return []
    unique = {}
    if isinstance(raw, list):
        for item in raw:
            city = _normalize_city(item)
            if city:
                unique.setdefault(city_id(city), city)
            if len(unique) == MAX_CITIES:
                break
    return list(unique.values())


def _preferences(session):
    metadata = session.state.get("metadata") or {}
    cities = _cities(metadata.get("cities"))
    visible = metadata.get("show_wall", "1") not in ("0", False, "false")
    return cities, visible


def _save_preferences(session, body):
    cities, visible = _preferences(session)
    if "cities" in body:
        raw = body["cities"]
        if not isinstance(raw, list) or len(raw) > MAX_CITIES:
            raise HTTPException(400, f"最多关注 {MAX_CITIES} 个城市。")
        cities = _cities(raw)
        if len(cities) != len(raw):
            raise HTTPException(400, "请检查城市名称和坐标，避免重复添加同一地点。")
    visible = body.get("visible", visible)
    if type(visible) is not bool:
        raise HTTPException(400, "天气墙显示设置无效。")
    changed = {"cities": json.dumps(cities, ensure_ascii=False), "show_wall": "1" if visible else "0"}
    if not session.offline:
        try:
            session.client.auth.update_user({"data": changed})
        except Exception:
            raise HTTPException(503, "关注城市保存失败，请重试。") from None
    session.state.setdefault("metadata", {}).update(changed)
    return _wall(session, update=False)


def _lookup(session, body):
    query = body.get("query")
    if not isinstance(query, str) or not query.strip() or len(query) > 100:
        raise HTTPException(400, "请输入城市名或有效的纬度、经度。")
    query = query.strip()
    for city in CITY_LIBRARY:
        if query in (city["zh"], city["zh"] + "市") or query.casefold() == city["en"].casefold():
            return [city]
    exact = [c for c in places().values() if query in (c["zh"], c["zh"] + "市", c["code"])]
    if exact:
        return [_normalize_city(c) for c in exact]
    coords = parse_lat_lon(query)
    if coords:
        lat, lon = coords
        name = ""
        try:
            data = {} if session.offline else _fetch(
                session, REVERSE, {"latitude": lat, "longitude": lon, "localityLanguage": "zh"}
            )
            if isinstance(data, dict):
                for key in ("city", "locality", "principalSubdivision"):
                    if isinstance(data.get(key), str):
                        name = _clean_city_name(data[key])
                        if name:
                            break
        except HTTPException as exc:
            # Coordinates remain usable if only the optional place label is unavailable.
            if exc.status_code != 502:
                raise
        return _cities([{"zh": name or f"{lat:.3f}°, {lon:.3f}°", "lat": lat, "lon": lon}])
    data = _fetch(session, SEARCH, {"name": query, "count": 10, "language": "zh", "format": "json"})
    rows = data.get("results") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return []
    return [c for row in rows[:10] if isinstance(row, dict)
            if (c := _normalize_city({"zh": row.get("name"), "lat": row.get("latitude"),
                                      "lon": row.get("longitude"), "region": row.get("admin1"),
                                      "en": row.get("country")}))]


def _air_values(row):
    concentrations = {k: number(row.get(raw)) for k, raw in POLLUTANTS.items()}
    if concentrations["co"] is not None:
        concentrations["co"] /= 1000.0  # µg/m³ to mg/m³
    return {**concentrations, **airq.estimate(concentrations)}


def _check_cams_units(data, interval):
    # Both adapters convert CO from µg/m³. A change to mg/m³ must not silently
    # divide its value by 1,000 a second time.
    units = data.get(interval + "_units") or {}
    if data.get("utc_offset_seconds", 28800) != 28800:
        raise ValueError
    for key in POLLUTANTS.values():
        if key in units and str(units[key]).replace("µ", "μ") != "μg/m³":
            raise ValueError


def _grid_matches(row, city, air):
    """Allow nearby model cells, including grids on the other side of 180°."""
    if not isinstance(row, dict):
        return False
    lat, lon = number(row.get("latitude")), number(row.get("longitude"))
    if (lat is None or lon is None or isinstance(row["latitude"], bool) or isinstance(row["longitude"], bool)
            or not (-90 <= lat <= 90 and -180 <= lon <= 180)):
        return False
    # Global CAMS uses a 0.4° grid. GFS uses 0.11° cells and can prefer nearby land.
    tolerance = .21 if air else .17
    return (abs(lat - city["lat"]) <= tolerance
            and abs((lon - city["lon"] + 180) % 360 - 180) <= tolerance)


def _beijing_grid(row, city, air):
    if (not _grid_matches(row, city, air)
            or row.get("utc_offset_seconds", 28800) != 28800
            or row.get("timezone", "Asia/Shanghai") != "Asia/Shanghai"):
        raise HTTPException(502, BAD_DATA)


def _matching_rows(batch, raw, air):
    """The JSON response has no reliable positional identifier. Fail closed on ambiguity."""
    rows = raw if isinstance(raw, list) else [raw]
    if len(rows) > len(batch):
        raise ValueError
    candidates = [[] for _ in batch]
    for row in rows:
        matches = [i for i, city in enumerate(batch) if _grid_matches(row, city, air)]
        if len(matches) == 1:
            candidates[matches[0]].append(row)
    return [items[0] if len(items) == 1 else None for items in candidates]


def _current_time(value, as_of):
    """Require an explicit valid time in the current hour or preceding 60 minutes."""
    if not isinstance(value, str) or len(value) < 16 or value[10] not in ("T", " "):
        raise ValueError
    stamp = beijing_time(datetime.fromisoformat(value))
    if not pd.Timedelta(0) <= beijing_time(as_of) - stamp < pd.Timedelta(hours=1):
        raise ValueError
    return stamp.isoformat(timespec="minutes")


def _weather_units(row):
    units = row.get("current_units") or {}
    if (units.get("temperature_2m", "°C") != "°C"
            or units.get("relative_humidity_2m", "%") != "%"
            or units.get("wind_speed_10m", "m/s") not in ("m/s", "ms")
            or units.get("precipitation", "mm") != "mm"):
        raise ValueError
    for section, keys in (("daily", ("temperature_2m_min", "temperature_2m_max")),
                          ("hourly", ("temperature_2m",))):
        if any((row.get(section + "_units") or {}).get(key, "°C") != "°C" for key in keys):
            raise ValueError


def _wall_row(row, air, as_of=None):
    cur = row.get("current") or {}
    as_of = as_of or datetime.now(BEIJING)
    valid_at = _current_time(cur.get("time"), as_of)
    if air:
        _check_cams_units(row, "current")
        values = _air_values(cur)
        if values["aqi"] is None:
            raise ValueError
        return dict(values, source=airq.CAMS_NAME, kind="forecast", valid_at=valid_at)
    _weather_units(row)
    temp = number(cur.get("temperature_2m"))
    if temp is None or not -100 <= temp <= 65:
        raise ValueError
    humidity, wind = number(cur.get("relative_humidity_2m")), number(cur.get("wind_speed_10m"))
    temps = sources.wall_temperatures(row.get("hourly"), as_of, daily=row.get("daily"))
    return {"source": "Open-Meteo", "temp": temp,
            "humidity": humidity if humidity is not None and 0 <= humidity <= 100 else None,
            "wind": wind if wind is not None and 0 <= wind <= 300 else None, "code": cur.get("weather_code"),
            "is_day": cur.get("is_day", 1), "valid_at": valid_at,
            "timezone": row.get("timezone"), "fetched_at": datetime.now(timezone.utc).isoformat(),
            **temps}


def _batch_wall(session, batch, air, dynamic=False):
    url = sources.DYNAMICAL if dynamic else AIR if air else WEATHER
    started = time.monotonic()
    if dynamic:
        params = sources.queries(batch, wall=True)
    else:
        params = {"latitude": ",".join(f"{c['lat']:.4f}" for c in batch),
                  "longitude": ",".join(f"{c['lon']:.4f}" for c in batch), "timezone": "Asia/Shanghai"}
        if air:
            params["current"] = ",".join(POLLUTANTS.values())
        else:
            params.update(current="temperature_2m,relative_humidity_2m,weather_code,wind_speed_10m,is_day",
                          daily="temperature_2m_max,temperature_2m_min", forecast_days=2, wind_speed_unit="ms",
                          hourly="temperature_2m", models=sources.MODEL)
    raw = _fetch(session, url, params)
    try:
        rows = sources.results(raw, len(batch)) if dynamic else _matching_rows(batch, raw, air)
    except _BAD_ROW:
        raise _failure(url, "batch", started) from None
    found = {}
    as_of = datetime.now(BEIJING)
    for city, row in zip(batch, rows):
        try:
            if dynamic:
                wx = sources.dynamical_weather(row, city, as_of)
            else:
                _beijing_grid(row, city, air)
                wx = _wall_row(row, air, as_of)
            found[city_id(city)] = wx
        except (HTTPException, *_BAD_ROW):
            LOG.warning("weather provider=%s category=invalid_city", _NAMES[url])
    return found


def _monitor_rows(session, as_of, *, cached_only=False):
    """National, non-personal rows shared across city requests for ten minutes."""
    now = beijing_time(as_of)
    for day in [now.date()] + ([now.date() - timedelta(days=1)] if now.hour < 4 else []):
        tick = time.monotonic()
        with _lock:
            cached = _observations.get(day)
        if cached and tick - cached[0] < 600:
            rows = cached[1]
        elif cached_only:
            # The owner already attempted a refresh. Never retry on a waiter's quota.
            if cached and cached[1]:
                return cached[1], True
            continue
        else:
            try:
                head, status, version = _fetch(session, airq.CITY, {"day": day, "tail": False})
                if status == 206:
                    tail, _, latest = _fetch(session, airq.CITY, {"day": day, "tail": True})
                    if version and latest and version != latest:
                        raise ValueError
                else:
                    tail = head
                rows = airq.monitoring_rows(head, tail, day)
            except HTTPException as exc:
                if exc.status_code != 502:
                    raise
                # A short outage must not discard a still-current city issue.
                # observed() enforces its four-hour limit by publication time.
                if cached and cached[1]:
                    return cached[1], True
                if "404" not in exc.detail:
                    raise
                rows = []
            except (*_BAD_ROW, csv.Error, StopIteration):
                raise _failure(airq.CITY, "invalid_table", tick, wait=120) from None
            with _lock:
                if day not in _observations and len(_observations) >= 2:
                    _observations.pop(min(_observations))
                _observations[day] = tick, rows
        if rows:
            return rows, False
    return [], False


def _owm(session, city, as_of, key):
    cache = session.state.setdefault("owm_cache", {})
    identity = city_id(city)
    cached = cache.get(identity)
    if cached and time.monotonic() - cached[0] < 1800:
        return cached[1]
    tick = time.monotonic()
    payload = _fetch(session, airq.OWM, dict(lat=city["lat"], lon=city["lon"], appid=key))
    try:
        frame = airq.openweather_frame(payload, city, as_of)
    except _BAD_ROW:
        raise _failure(airq.OWM, "air_validation", tick) from None
    if len(cache) >= MAX_CITIES + 1:
        cache.pop(next(iter(cache)))
    cache[identity] = tick, frame
    return frame


def _match_monitor(city, as_of, report):
    rows, reused = report
    point = airq.observed(rows, city, as_of)
    if point and reused:
        point["source"] += " · 上次更新"
    return point


def _backup_air(session, city, as_of, *, days=None, allow_owm=True, monitor=None):
    """Return a single estimate/observation, or the forecast frame for a point query."""
    key = secret("OPENWEATHER_AIR_KEY") if allow_owm else None
    if key:
        try:
            frame = _owm(session, city, as_of, key)
            now = beijing_time(as_of).floor("h")
            if days:
                window = calendar_forecast(frame, as_of, days)
                if window.loc[window.timestamp >= now, "aqi"].notna().any():
                    return window, {"source": airq.OWM_NAME, "kind": "forecast"}
            else:
                point = frame.loc[(frame.timestamp == now) & frame.aqi.notna()]
                if not point.empty:
                    return None, dict(point.iloc[0].to_dict(), source=airq.OWM_NAME, kind="forecast",
                                      valid_at=now.isoformat(timespec="minutes"))
        except HTTPException as exc:
            if exc.status_code != 502:
                raise
    if airq.city_name(city):
        report = monitor() if monitor else _monitor_rows(session, as_of)
        return None, _match_monitor(city, as_of, report)
    return None, None


def _refresh_wall(session, batch, air):
    found, failures = {}, []
    for dynamic in ([False] if air else [False, True]):
        pending = [c for c in batch if city_id(c) not in found]
        if not pending:
            break
        try:
            found.update(_batch_wall(session, pending, air, dynamic))
        except HTTPException as exc:
            failures.append(exc.detail)
            if exc.status_code != 502:  # Authentication and local quota failures are final.
                return found, failures
    if air:
        deadline = time.monotonic() + 10
        as_of = datetime.now(BEIJING)

        @cache
        def monitor():
            # All missing cities in this batch use the same public table, even on stale fallback.
            return _monitor_rows(session, as_of)

        for city in batch:
            if city_id(city) in found:
                continue
            try:
                _, point = _backup_air(session, city, as_of, allow_owm=time.monotonic() < deadline, monitor=monitor)
                if point:
                    found[city_id(city)] = point
            except HTTPException as exc:
                failures.append(exc.detail)
                break
    else:
        deadline = time.monotonic() + 8
        for city in batch:
            if city_id(city) in found or time.monotonic() >= deadline:
                continue
            try:
                raw = _fetch(session, sources.TIMER, dict(lon=round(city["lon"], 3), lat=round(city["lat"], 3),
                                                         ac=0, unit="metric", output="json", tzshift=0, points=24))
                found[city_id(city)] = sources.timer_weather(raw, datetime.now(BEIJING))
            except HTTPException as exc:
                failures.append(exc.detail)
                if exc.status_code != 502:
                    break
            except _BAD_ROW:
                LOG.warning("weather provider=7Timer category=invalid_city")
    return found, failures


def _valid_wall_time(row, as_of):
    """A recent cache write cannot extend an upstream observation's validity."""
    try:
        delta = beijing_time(as_of) - beijing_time(row.get("valid_at"))
        if row.get("kind") == "observed":
            return pd.Timedelta(0) <= delta <= pd.Timedelta(hours=4)
        if str(row.get("source", "")).startswith("7Timer!"):
            return abs(delta) <= pd.Timedelta(minutes=90)
        _current_time(row.get("valid_at"), as_of)
        return True
    except _BAD_ROW:
        return False


def _wall_fresh(entry, now, ttl, force):
    # Manual checks still reuse very recent results across sessions. Never reuse
    # yesterday's temperature range as today's, even within the refresh interval.
    if not entry or now - entry[0] >= (min(300, ttl) if force else ttl):
        return False
    stamp = datetime.now(BEIJING)
    day = entry[1].get("wall_date")
    return (not day or day == stamp.date().isoformat()) and _valid_wall_time(entry[1], stamp)


def _shared_refresh(session, batch, air, name, ttl, force, started):
    """Join concurrent misses per coordinate. Never hold the cache lock during I/O."""
    owned, joined, entries, failures = {}, {}, {}, []
    with _lock:
        for city in batch:
            key = city_id(city)
            cached = _wall_cache.get((name, key))
            if _wall_fresh(cached, started, ttl, force):
                entries[key] = cached
            elif (name, key) in _wall_inflight:
                joined[key] = _wall_inflight[name, key]
            else:
                owned[key] = city
                _wall_inflight[name, key] = Future()

    # Resolve all of our own points before waiting for overlapping batches.
    if owned:
        try:
            found, failures = _refresh_wall(session, list(owned.values()), air)
            stamp = time.monotonic()
            entries.update({k: (stamp, v) for k, v in found.items() if k in owned})
        finally:
            with _lock:
                for key in owned:
                    item = entries.get(key)
                    observed = bool(item and item[1].get("kind") == "observed")
                    if observed:
                        item = None  # City aggregates and quota errors are never shared.
                    if item:
                        _wall_cache[name, key] = item
                        _wall_cache.move_to_end((name, key))
                    _wall_inflight.pop((name, key)).set_result((item, observed))
                while len(_wall_cache) > 256:
                    _wall_cache.popitem(last=False)

    deadline = time.monotonic() + 42
    for key, job in joined.items():
        try:
            entry, rematch = job.result(timeout=max(0, deadline - time.monotonic()))
        except TimeoutError:
            continue
        if entry:
            entries[key] = entry
        elif air and rematch:
            # Match city-level observations again using this user's own place name.
            city = next(c for c in batch if city_id(c) == key)
            as_of = datetime.now(BEIJING)
            observed = _match_monitor(city, as_of, _monitor_rows(session, as_of, cached_only=True))
            if observed:
                entries[key] = (time.monotonic(), observed)
    return entries, failures


def _wall(session, *, update, force=False):
    cities, visible = _preferences(session)
    active = (session.state.get("fc_result_context") or {}).get("city_id")
    selected = {city_id(c): c for c in cities}
    ids = list(selected)
    data, notices = {}, []
    now = time.monotonic()
    share = visible and not session.offline and session.client is not None
    for air, name, ttl in ((False, "weather", 900), (True, "air", 1800)):
        # Only share coordinate-keyed public forecasts, never user metadata or favourite lists.
        cache = session.state.get("wall_" + name, {}).copy()
        if share:
            with _lock:
                for key in ids:
                    entry = _wall_cache.get((name, key))
                    if entry and (key not in cache or entry[0] > cache[key][0]):
                        cache[key] = entry
        stamp = datetime.now(BEIJING)
        cache = {k: v for k, v in cache.items() if k in ids and now - v[0] < 7200
                 and _valid_wall_time(v[1], stamp)
                 and (v[1].get("kind") != "observed" or
                      (v[1].get("city") == airq.city_name(selected[k]) and now - v[0] < 600))}
        pending = [i for i in ids if not _wall_fresh(cache.get(i), now, ttl, force)]
        found = {}
        if pending and visible and update:
            batch = [c for c in cities if city_id(c) in pending]
            if share:
                found, failures = _shared_refresh(session, batch, air, name, ttl, force, now)
            else:
                rows, failures = _refresh_wall(session, batch, air)
                found = {k: (time.monotonic(), value) for k, value in rows.items()}
            cache.update(found)
            if len(found) < len(pending):
                what = "空气质量" if air else "城市天气"
                notices.append(f"{len(pending) - len(found)} 座城市的{what}未更新。"
                               + (failures[-1] if failures else "未返回有效数值。"))
        if share:
            # Detach mutable readings and nested trends from other accounts and the public cache.
            cache = deepcopy(cache)
        session.state["wall_" + name] = cache
        data[name] = {k: dict(v[1], stale=k in pending and k not in found) for k, v in cache.items()}
    today = datetime.now(BEIJING).date().isoformat()
    for wx in data["weather"].values():
        if wx.get("wall_date", today) != today:
            wx.update(t_min=None, t_max=None, range_period=None, stale=True)
    cards = build_cards(cities, data["weather"], data["air"], active_city=active)
    for city, card in zip(cities, cards, strict=True):
        wx = data["weather"].get(card["id"], {})
        # On first load, avoid downloading an expired scene just before the fresh one.
        show = visible and card["loaded"] and (update or not card["stale"])
        card["art"] = scene_for(city, wx.get("code"), card["is_day"],
                                precipitation=wx.get("precipitation_art")) if show else None
        card["temperature_range"] = None
        if wx.get("range_period"):
            trend = wx.get("trend") if wx["range_period"] == "next24" else None
            card["temperature_range"] = dict(period=wx["range_period"], low=wx["t_min"], high=wx["t_max"],
                                             first=trend["first"] if trend else today,
                                             step=trend["step"] if trend else 1)
    return {"visible": visible, "cities": cities, "maximum": MAX_CITIES, "cards": cards,
            "message": " ".join(notices), "today": today}


def _hourly(data, mapping):
    h = data.get("hourly") if isinstance(data, dict) else None
    if not isinstance(h, dict) or not isinstance(h.get("time"), list) or not 1 <= len(h["time"]) <= 366 * 24:
        raise HTTPException(502, BAD_DATA)
    frame = pd.DataFrame({"timestamp": pd.to_datetime(h["time"], errors="coerce")})
    for name, raw in mapping.items():
        values = h.get(raw)
        if values is not None and (not isinstance(values, list) or len(values) != len(frame)):
            raise HTTPException(502, BAD_DATA)
        frame[name] = pd.to_numeric(pd.Series(values, index=frame.index), errors="coerce")
    frame["timestamp"] = beijing_times(frame["timestamp"])
    times = frame["timestamp"]
    if times.isna().any() or not times.is_monotonic_increasing or times.duplicated().any():
        raise HTTPException(502, BAD_DATA)
    return frame.replace([np.inf, -np.inf], np.nan)


def _has_forecast_days(frame, as_of, days):
    """Require usable temperatures each day, including at or after the current hour."""
    now = beijing_time(as_of).floor("h")
    valid = frame.timestamp.ge(now) & frame.temperature.between(-100, 65)
    dates = frame.loc[valid, "timestamp"].dt.normalize()
    return pd.date_range(now.normalize(), periods=days).isin(dates).all()


def _fetch_days(days):
    # Extra data for the 72-hour panel and the final midnight rain interval is optional.
    return max(4, min(16, days + 1))


def _gfs(session, city, model, days, as_of, *, start=None, end=None):
    if model != sources.MODEL:
        raise HTTPException(400, "数值预报仅支持全球 GFS。")
    lat, lon = _gfs_cache_coords(city["lat"], city["lon"])
    window = f"{start:%Y%m%d}_{end:%Y%m%d}" if start else None
    requested = days if window else _fetch_days(days)
    key = _gfs_forecast_cache_key(lat, lon, requested, model, window)
    first = pd.Timestamp(start) if window else beijing_time(as_of).normalize()
    point = dict(lat=lat, lon=lon)

    def valid_times(frame):
        times = frame.timestamp
        return (0 < len(times) <= requested * 24 and times.is_monotonic_increasing
                and times.is_unique and times.eq(times.dt.floor("h")).all()
                and times.min() >= first and times.max() < first + pd.Timedelta(days=requested))

    def covers(frame):
        return (frame.timestamp.min() == first and _cache_covers_today(frame, days, as_of=as_of)
                and _has_forecast_days(frame, as_of, days))

    def reusable(frame):
        meta = frame.attrs.get("weather_metadata", {})
        grid = {"latitude": meta.get("grid_lat"), "longitude": meta.get("grid_lon")}
        return (_grid_matches(grid, point, False) and set(FIELDS).issubset(frame)
                and valid_times(frame) and frame.temperature.between(-100, 65).any()
                and (window or covers(frame)))

    local = session.state.get("gfs_cache")
    if local and local[0] == key and time.monotonic() - local[1] < 3600:
        if reusable(local[2]):
            return local[2]
    rows = gfs_cache.read_from(session.admin, key)
    if rows:
        try:
            # Older shared entries have no returned grid and cannot be verified.
            head = dict(rows[0])
            meta = head.pop("_weather_grid")
            cached = _gfs_records_to_df([head, *rows[1:]])
            cached.attrs["weather_metadata"] = meta
            if reusable(cached):
                return cached
        except _BAD_ROW:
            pass
    # Precipitation probability relies on ensemble products, outside deterministic GFS.
    params = {"latitude": lat, "longitude": lon, "hourly": ",".join(_FC_HOURLY[:-1]),
              "timezone": "Asia/Shanghai", "wind_speed_unit": "ms",
              "temperature_unit": "celsius", "precipitation_unit": "mm"}
    if window:
        params.update(start_date=start.isoformat(), end_date=end.isoformat())
    else:
        params["forecast_days"] = requested
    params["models"] = sources.MODEL
    data = _fetch(session, WEATHER, params)
    _beijing_grid(data, point, False)
    frame = _hourly(data, FIELDS)
    if (not valid_times(frame)
            or not frame.temperature.between(-100, 65).any()
            or (not window and not covers(frame))):
        raise HTTPException(502, BAD_DATA)
    frame["precipitation_probability"] = np.nan
    units = data.get("hourly_units") or {}
    if (units.get("temperature_2m", "°C") != "°C" or units.get("precipitation", "mm") != "mm"
            or units.get("relative_humidity_2m", "%") != "%"
            or data.get("utc_offset_seconds", 28800) != 28800):
        raise HTTPException(502, BAD_DATA)
    if units.get("wind_speed_10m", "m/s") == "km/h":
        frame["wind_speed"] /= 3.6
    elif units.get("wind_speed_10m", "m/s") not in ("m/s", "ms"):
        raise HTTPException(502, "气象服务返回了不支持的风速单位。")
    for variable, low, high in (("temperature", -100, 65), ("precipitation", 0, np.inf), ("wind_speed", 0, np.inf),
                                ("humidity", 0, 100), ("wind_direction", 0, 360),
                                ("precipitation_probability", 0, 100)):
        frame[variable] = frame[variable].where(frame[variable].between(low, high))
    frame["station_id"] = f"GFS-OpenMeteo({lat:.2f},{lon:.2f})"
    frame.attrs["weather_metadata"] = {"provider": "open_meteo", "fetched_at": datetime.now(timezone.utc).isoformat(),
                                      "grid_lat": data.get("latitude"), "grid_lon": data.get("longitude")}
    session.state["gfs_cache"] = (key, time.monotonic(), frame)
    if len(frame) <= 1000 and session.admin is not None:
        rows = _gfs_df_to_records(frame)
        rows[0]["_weather_grid"] = frame.attrs["weather_metadata"]
        if len(json.dumps(rows).encode()) <= 100_000:
            gfs_cache.save_to(session.admin, key, lat, lon, requested, model, rows)
    return frame


def _air_forecast(session, city, days, as_of):
    days = min(days, 7)
    params = {"latitude": city["lat"], "longitude": city["lon"], "timezone": "Asia/Shanghai",
              "hourly": ",".join(POLLUTANTS.values()), "forecast_days": days}
    cached = session.state.get("aq_cache")
    now = beijing_time(as_of).floor("h")
    if cached and cached[0] == params and time.monotonic() - cached[1] < 3600:
        if (_cache_covers_today(cached[2], days, as_of=as_of)
                and cached[2].loc[cached[2].timestamp >= now, "aqi"].notna().any()):
            return cached[2]
    data = _fetch(session, AIR, params)
    _beijing_grid(data, city, True)
    _check_cams_units(data, "hourly")
    h = _hourly(data, POLLUTANTS)
    if (h.empty or not h.timestamp.dt.floor("h").eq(h.timestamp).all()
            or h.timestamp.min() < now.normalize()
            or h.timestamp.max() >= now.normalize() + pd.Timedelta(days=days)):
        raise HTTPException(502, BAD_DATA)
    h = h.set_index("timestamp").asfreq("h").reset_index()
    results = [_air_values({raw: row[k] for k, raw in POLLUTANTS.items()}) for _, row in h.iterrows()]
    frame = pd.DataFrame(results)
    frame["timestamp"] = h["timestamp"]
    if not frame.loc[frame.timestamp >= now, "aqi"].notna().any():
        raise HTTPException(502, BAD_DATA)
    session.state["aq_cache"] = (params, time.monotonic(), frame)
    return frame


def _current(session, city):
    params = {"latitude": city["lat"], "longitude": city["lon"], "timezone": "Asia/Shanghai",
              "current": ",".join(k for k in _FC_HOURLY if k != "precipitation_probability") + ",is_day",
              "wind_speed_unit": "ms", "temperature_unit": "celsius", "precipitation_unit": "mm"}
    params["models"] = sources.MODEL
    cached = session.state.get("fc_current")
    if (cached and cached[0] == params and time.monotonic() - cached[1] < 600
            and _valid_wall_time(cached[2], datetime.now(BEIJING))):
        return cached[2]
    data = _fetch(session, WEATHER, params)
    _beijing_grid(data, city, False)
    try:
        reading = _wall_row(data, False)
    except _BAD_ROW:
        raise HTTPException(502, BAD_DATA) from None
    cur = data["current"]
    result = {name: number(cur.get(raw)) for name, raw in FIELDS.items()}
    result.update(valid_at=reading["valid_at"], humidity=reading["humidity"], wind_speed=reading["wind"])
    result["is_day"] = number(cur.get("is_day"))
    session.state["fc_current"] = (params, time.monotonic(), result)
    return result


def _theme(session):
    return session.state.get("metadata", {}).get("theme") == "dark"


def _fig(fig, dark):
    if fig is None:
        return None
    return json.loads(apply_theme(fig, dark).to_json())


def _trend(context, options, dark, *, rain_frame=None):
    frame = context["data"]
    window = options.get("hours", 12)
    if type(window) is not int or window not in (1, 3, 6, 12, 24):
        raise HTTPException(400, "不支持的降水累计窗口。")
    if rain_frame is None:
        rain_frame = calendar_precipitation(frame, context.get("future_data"))
    native = numeric_series(rain_frame, "precipitation_3h").notna()
    show_native = options.get("native", True) is True and bool(native.any())
    fig = forecast_figure(frame, apparent=options.get("apparent", True) is True, show_native=show_native,
                          precipitation_hours=window, probability=options.get("probability") is True,
                          context=context, dark=dark, rain_frame=rain_frame)
    fig.update_layout(margin=dict(l=56, r=22, t=65, b=48), height=438, barmode="overlay")
    windows = chart_rain_windows(rain_frame, window)
    return {"figure": json.loads(fig.to_json()), "hours": window,
            "incomplete": int((~windows["complete"]).sum()), "native": show_native,
            "has_probability": numeric_series(frame, "precipitation_probability").between(0, 100).any()}


def _require_result(session, body):
    ctx = session.state.get("fc_result_context")
    if not ctx or ctx["request_id"] != body.get("request_id"):
        raise HTTPException(409, "当前预报已更新或过期，请刷新页面。")
    return ctx


def _dynamical(session, city, days, as_of):
    cache = session.state.get("dynamical_cache")
    key = (city_id(city), days, pd.Timestamp(as_of).tz_convert(BEIJING).date())
    if (cache and cache[0] == key and time.monotonic() - cache[1] < 1800
            and _has_forecast_days(cache[2], as_of, days)):
        return cache[2]
    started = time.monotonic()
    requested = _fetch_days(days)
    raw = _fetch(session, sources.DYNAMICAL, sources.queries([city], days=requested))
    try:
        frame = sources.dynamical_frame(sources.results(raw, 1)[0], city, as_of)
        frame = calendar_forecast(frame, as_of, requested)
        if not _has_forecast_days(frame, as_of, days):
            raise ValueError
    except _BAD_ROW:
        raise _failure(sources.DYNAMICAL, "forecast_validation", started) from None
    session.state["dynamical_cache"] = (key, started, frame)
    return frame


def _forecast_source(session, city, days, as_of, provider):
    notices = []
    if provider != "dynamical":
        try:
            result = _gfs(session, city, sources.MODEL, days, as_of)
        except HTTPException as exc:
            if exc.status_code != 502:
                raise
            if exc.detail == BAD_DATA:
                LOG.warning("weather provider=Open-Meteo category=forecast_validation")
            problem = exc.detail if exc.detail != BAD_DATA else "Open-Meteo 的 GFS 数据未通过校验。"
        except _BAD_ROW:
            LOG.warning("weather provider=Open-Meteo category=forecast_structure")
            problem = "Open-Meteo 的 GFS 格式异常。"
        else:
            return result, "open_meteo", notices
        if provider == "open_meteo":
            raise HTTPException(502, problem + "可选择自动切换或 Dynamical。")
        notices.append(problem)
    try:
        result = _dynamical(session, city, days, as_of)
    except HTTPException as exc:
        if exc.status_code != 502 or not notices:
            raise
        detail = "两个 GFS 渠道均不可用，请稍后重试。\n" + "".join(notices) + exc.detail
        raise HTTPException(502, detail) from None
    if notices:
        notices[0] += "已切换到 Dynamical 提供的 NOAA GFS。"
    return result, "dynamical", notices


def _update_schedule(session, ctx):
    """Separate dataset publication estimates from one specific forecast's actual init time."""
    metadata = ctx["provider_metadata"]
    fetched = metadata.get("fetched_at")
    now = pd.Timestamp.now(tz="UTC")
    result = {"next_cycle": now.floor("6h") + pd.Timedelta(hours=6)}
    if fetched:
        ttl = 30 if ctx["provider"] == "dynamical" else 60
        result["refresh_after"] = pd.Timestamp(fetched) + pd.Timedelta(minutes=ttl)
    if ctx["provider"] != "open_meteo" or session.offline or not session.client:
        return result
    tick = time.monotonic()
    with _lock:
        if tick < _model_meta.get("expires", 0):
            return {**result, **_model_meta["value"]}
    try:
        raw = _fetch(session, META, {})
        init = pd.Timestamp(raw["last_run_initialisation_time"], unit="s", tz="UTC")
        published = pd.Timestamp(raw["last_run_availability_time"], unit="s", tz="UTC")
        if (not now - pd.Timedelta(hours=24) <= init <= published <= now + pd.Timedelta(minutes=5)
                or raw["update_interval_seconds"] != 21600):
            raise ValueError
        value = dict(latest_init=init, latest_publish=published, expected=published + pd.Timedelta(hours=6))
    except (HTTPException, *_BAD_ROW):
        return result
    with _lock:
        _model_meta.update(value=value, expires=tick + 600)
    return {**result, **value}


def _query(session, body):
    model, days = sources.MODEL, body.get("days", 7)
    provider = body.get("provider", "auto")
    if type(days) is not int or not 1 <= days <= 16 or body.get("model", model) not in ("gfs_seamless", model):
        raise HTTPException(400, "数值预报仅支持全球 GFS 和 1 至 16 天的预报时段。")
    if provider not in ("auto", "open_meteo", "dynamical"):
        raise HTTPException(400, "请选择有效的 GFS 供应渠道。")
    city = _query_city(session, body)
    source = body.get("source")
    if source not in ("wall", "import", "charts", "forecast", "vision", "export", "codec", "manual", "admin", "cloud"):
        source = "forecast"
    intent = make_intent(city, days, model=model, source_route=source)
    intent["city"]["region"] = places().get(city_id(city), {}).get("province") or city.get("region", "")
    as_of = intent["requested_at"]
    full, used, notices = _forecast_source(session, city, days, as_of, provider)
    draft = {}
    try:
        frame = calendar_forecast(full, as_of, days)
        context = commit_success(draft, intent, frame, future_frame=full)
        context.update(provider=used, requested_provider=provider, model="gfs",
                       source="Dynamical / NOAA GFS 0.25°" if used == "dynamical" else "Open-Meteo / NOAA GFS")
        if used == "dynamical":
            notices.append(f"本次有 {len(frame)} 个原生时次。起报后 120 小时内逐小时，此后每 3 小时一次。"
                           "首日可能不完整。三小时量独立绘图和导出，不参与逐时预警和检验。")
    except ValueError:
        raise HTTPException(502, BAD_DATA) from None
    air, info = _query_air(session, city, days, as_of, notices)
    extra = {"air": air, "current": None, "notices": notices, "air_info": info}
    if used == "open_meteo":
        try:
            extra["current"] = _current(session, city)
        except (HTTPException, *_BAD_ROW):
            extra["notices"].append("当前模式天气暂缺，采用最近可用的逐时预报。")
    context["schedule"] = _update_schedule(session, context)
    prior = session.state
    draft.update(fc_extra=extra, _forecast_previous_result=prior.get("fc_result_context"),
                 fc_previous_extra=prior.get("fc_extra"))
    result = _result(session, draft)
    prior.update(draft)
    prior.pop("fc_verification", None)
    return result


def _query_city(session, body):
    point = None
    key = body.get("city_id")
    if key is None:
        point = _normalize_city({"zh": "坐标", "lat": body.get("lat"), "lon": body.get("lon")})
        if point:
            point["zh"] = f"{point['lat']:.3f}°, {point['lon']:.3f}°"
            key = city_id(point)
    if isinstance(key, str):
        selected = next((c for c in _preferences(session)[0] if city_id(c) == key), None)
        city = selected or places().get(key) or session.state.get("place_lookup", {}).get(key) or point
        if city:
            return _normalize_city(city)
    raise HTTPException(400, "该城市或坐标无效，请重新选择。")


def _query_air(session, city, days, as_of, notices):
    try:
        frame = _air_forecast(session, city, days, as_of)
        return frame, {"kind": "forecast", "source": airq.CAMS_NAME}
    except HTTPException as exc:
        notices.append("空气质量主渠道未更新。" + exc.detail)
        if exc.status_code != 502:
            return None, None
    except _BAD_ROW:
        LOG.warning("weather provider=air category=forecast_validation")
        notices.append("空气质量主渠道数据校验失败。")
    try:
        return _backup_air(session, city, as_of, days=days)
    except HTTPException as exc:
        notices.append("空气质量备用渠道未更新。" + exc.detail)
    except _BAD_ROW:
        LOG.warning("weather provider=air category=backup_validation")
        notices.append("未获取可核对的备用空气质量数据。")
    return None, None


def _air_panel(air, info, dark):
    details = dict(info or {})
    fig = None
    if air is not None:
        good = air.loc[air.aqi.notna()]
        details.update(start=good.timestamp.min(), end=good.timestamp.max(), count=len(good),
                       partial=bool(air.incomplete.isna().any() or air.incomplete.any()))
        fig = air_quality_aqi_chart(air, dark=dark, estimate=True)
    return {"air": _fig(fig, dark), "aq_standard": airq.STANDARD, "air_info": details}


def _air_only(session, body):
    """Independent panel. Do not create, overwrite, or change the selected GFS forecast."""
    days = body.get("days", 7)
    if type(days) is not int or not 1 <= days <= 16:
        raise HTTPException(400, "请选择 1 至 16 天的预报时段。")
    city, notices = _query_city(session, body), []
    frame, info = _query_air(session, city, days, datetime.now(BEIJING), notices)
    return {**_air_panel(frame, info, _theme(session)), "location": city["zh"], "notices": notices}


def assess_forecast(ctx, current, thresholds):
    """Recompute the page and report from the same query time and current rules."""
    hours, horizon = future_hourly_forecast(ctx["future_data"], ctx["requested_at"])
    if current is None and not hours.empty:
        row = hours.iloc[0]
        current = {**{k: row.get(k) for k in FIELDS}, "valid_at": row.timestamp, "fallback": True}
    rain_frame = calendar_precipitation(ctx["data"], ctx["future_data"])
    with threshold_context(thresholds):
        analysis = analyze_context(ctx, rain_frame=rain_frame)
        indices = _calc_life_indices(hours, current, as_of=ctx["requested_at"], complete=horizon["complete"],
                                     rainfall=forward_rainfall(ctx["future_data"], ctx["requested_at"]),
                                     longitude=ctx["city"]["lon"])
    return analysis, indices, current, hours, horizon, rain_frame


def _result(session, state):
    ctx = state.get("fc_result_context")
    if not ctx:
        return {"context": None, "today": datetime.now(BEIJING).date()}
    frame = ctx["data"]
    dark = _theme(session)
    extra = state["fc_extra"]
    air = extra["air"]
    analysis, indices, current, hours, horizon, rain_frame = assess_forecast(
        ctx, extra["current"], session.state.get("_custom_thresholds", {}))
    hi = heat_index(numeric_series(hours, "temperature"), numeric_series(hours, "humidity"))
    peaks = {"temperature": numeric_series(hours, "temperature").max(),
             **temperature_changes(hours),
             "apparent": numeric_series(hours, "apparent_temperature").max(),
             "heat_index": float(hi[np.isfinite(hi)].max()) if np.isfinite(hi).any() else None}
    rose, stats = _wind_rose_chart(frame, dark=dark)
    if rose is not None:
        rose.update_layout(height=465, margin=dict(l=30, r=30, t=42, b=8), title_text="",
                           legend=dict(orientation="h", y=-.12, x=0, font=dict(size=11)))
    heat_fig = _high_temp_72h_panel(hours, dark=dark) if not hours.empty else None
    if heat_fig is not None:
        heat_fig.update_layout(title_text="", margin=dict(l=48, r=72 if heat_fig.layout.shapes else 18, t=48, b=48))
    state.update(fc_analysis=analysis, life_indices=indices, nwp_air_quality_for_analysis=air)
    summary = forecast_summary(frame, rain_frame=rain_frame)
    rain3 = numeric_series(rain_frame, "precipitation_3h").dropna()
    summary.update(three_count=len(rain3), three_total=rain3.sum(min_count=1),
                   three_start=rain_frame.loc[rain3.index[0], "timestamp"] - pd.Timedelta(hours=3) if len(rain3) else None,
                   three_end=rain_frame.loc[rain3.index[-1], "timestamp"] if len(rain3) else None)
    summary["hours"] = ctx["days"] * 24
    summary["precipitation_complete"] &= summary["valid_rain_hours"] == summary["hours"]
    daily = daily_forecasts(frame, ctx["future_data"], rain_frame=rain_frame)
    for day in daily:
        day["art"] = forecast_scene(ctx["city"], day["condition"])
    if current:
        stamp = current.get("valid_at")
        is_day = current.get("is_day")
        if is_day not in (0, 1) and stamp:
            # Same local solar-hour estimate as the alternate GFS wall source.
            # It is used only for illustration if the provider lacks a day flag.
            try:
                hour = beijing_time(stamp).hour
                is_day = 6 <= (hour - 8 + ctx["city"]["lon"] / 15) % 24 < 18
            except (ValueError, TypeError, OverflowError):
                is_day = None
        code = number(current.get("weather_code"))
        current = dict(current, condition=WEATHER_LABELS.get(code, "天气未知"),
                       art=scene_for(ctx["city"], code, is_day, large=True) if is_day is not None else None)
    return {"context": {k: v for k, v in ctx.items() if k not in ("data", "future_data")},
            "previous": bool(state.get("_forecast_previous_result")), "summary": summary,
            "daily": daily,
            "current": current, "trend": _trend(ctx, {}, dark, rain_frame=rain_frame),
            **_air_panel(air, extra.get("air_info"), dark),
            "notices": extra["notices"], "analysis": analysis,
            "life": [{**indices[key], "name": name} for key, (_, name) in LIFE_INDEX_META.items()
                     if key in indices],
            "wind": _fig(rose, dark), "wind_stats": stats,
            "heat": _fig(heat_fig, dark), "horizon": horizon, "peaks": peaks,
            "today": datetime.now(BEIJING).date()}


def _previous(session, body):
    _require_result(session, body)
    draft = dict(session.state)
    if not restore_previous(draft):
        raise HTTPException(404, "没有上一份预报。")
    draft["fc_extra"], draft["fc_previous_extra"] = draft["fc_previous_extra"], draft["fc_extra"]
    result = _result(session, draft)
    session.state.update(draft)
    session.state.pop("fc_verification", None)
    return result


def _verification_plots(session, var):
    data = session.state.get("fc_verification")
    if not data or not isinstance(var, str) or var not in data["variables"]:
        raise HTTPException(400, "请先运行预报验证并选择有效变量。")
    label = verify.VERIFY_VAR_LABELS[var]
    figures = [make(data["merged"], var, label) for make in (
        verify.make_scatter_1to1, verify.make_timeseries_overlay, verify.make_error_hist)]
    for trace in figures[1].data:
        if trace.name == "GFS 预报":
            trace.name = data["model_label"]
    return [_fig(fig, _theme(session)) for fig in figures]


def _paired_frame(frame, station, name, *, notes=None):
    from modules.dataset import time_note
    from modules.observation_validity import analysis_frame, pressure_level_mask

    notes = [] if notes is None else notes
    if time_note(frame):
        raise HTTPException(400, f"{name}资料含系统生成的日期或时刻，请提供完整的真实时间后再检验。")
    if frame is None or frame.empty or "timestamp" not in frame:
        raise HTTPException(400, f"{name}资料缺少有效时间列。")
    station = str(station or "").strip()
    if "station_id" in frame:
        ids = frame.station_id.astype("string").str.strip().replace("", pd.NA)
        stations = ids.dropna().unique()
        if not len(stations):
            raise HTTPException(400, f"{name}站号列全部为空。请补齐站号，确认是单站资料时也可删除空站号列。")
        if not station and len(stations) == 1:
            station = stations[0]
        if station not in stations:
            raise HTTPException(400, f"请在{name}站号栏填写文件中的一个站号。")
        if ids.isna().any():
            notes.append(f"{name}排除 {int(ids.isna().sum())} 条缺站号记录。")
        frame = frame.loc[ids.eq(station)]
    elif station:
        raise HTTPException(400, f"{name}资料缺少站号列，请检查文件或清空站号。")
    if pressure_level_mask(frame).any():
        raise HTTPException(400, f"{name}资料含气压层记录，地面验证请先选择地面站或仅上传地面资料。")
    present = [k for k in verify.VERIFY_VARS if k in frame]
    if not present:
        raise HTTPException(400, f"{name}资料至少需要气温、相对湿度、风速或降水中的一项。")
    data = analysis_frame(frame[["timestamp", *present]].copy())
    data["timestamp"] = beijing_times(data.timestamp)
    excluded = int((frame[present].notna() & data[present].isna()).to_numpy().sum())
    if excluded:
        notes.append(f"{name}排除 {excluded} 个无效要素值。")
    if "precipitation_3h" in frame:
        native = pd.to_numeric(frame.precipitation_3h, errors="coerce").notna()
        if native.any():
            if "precipitation" in data:
                data.loc[native, "precipitation"] = np.nan
            notes.append(f"{name}的 {int(native.sum())} 个原生三小时量不参与逐时降水配对。")
    if data.timestamp.isna().any():
        notes.append(f"{name}排除 {int(data.timestamp.isna().sum())} 条无有效时间的记录。")
    data = data.dropna(subset=["timestamp"]).sort_values("timestamp", kind="stable")
    if data.empty:
        raise HTTPException(400, f"{name}资料缺少有效时次。")
    return data


def _verification(session, body):
    from api.observations import fetch_history, parse_file

    notes = []
    local = body.get("mode") == "local"
    if local:
        if not body.get("forecast"):
            raise HTTPException(400, "请选择本地逐时预报文件。")
        fc = _paired_frame(parse_file(*body["forecast"])[0], body.get("fc_station"), "预报", notes=notes)
        model_label = "本地预报"
        first, last = fc.timestamp.min().date(), fc.timestamp.max().date()
    else:
        ctx = _require_result(session, body)
        city = ctx["city"]
        if ctx.get("provider") != "open_meteo":
            raise HTTPException(400, "Dynamical 请下载本次 GFS 预报并使用本地预报验证，避免跨渠道配对。")
        model_label = "Open-Meteo GFS 预报"
        first = last = None
    try:
        start = date.fromisoformat(body["start"]) if body.get("start") else first
        end = date.fromisoformat(body["end"]) if body.get("end") else last
        days = (end - start).days + 1
    except (TypeError, ValueError):
        raise HTTPException(400, "请选择有效的验证日期。") from None
    if not 1 <= days <= 366:
        raise HTTPException(400, "验证时段须为 1 至 366 个自然日。")
    if not local and end > datetime.now(BEIJING).date():
        raise HTTPException(400, "在线验证结束日期不得晚于今天。")
    src = body.get("source")
    if src == "upload" and body.get("file"):
        obs = parse_file(*body["file"])[0]
    elif src == "archive" and not local:
        obs = fetch_history(session, city["lat"], city["lon"], start, end)
    elif src == "session":
        obs = session.df
    else:
        raise HTTPException(400, "请选择已导入的观测数据，或上传观测文件。")
    obs = _paired_frame(obs, body.get("station"), "观测", notes=notes)
    obs = calendar_forecast(obs, start, days)
    if obs.empty:
        raise HTTPException(400, "观测资料不覆盖所选日期。")
    if local:
        fc = calendar_forecast(fc, start, days)
    else:
        fc = _gfs(session, city, sources.MODEL, days, start, start=start, end=end)
    merged = verify.align_obs_fc(obs, fc, notes=notes)
    metrics = verify.compute_metrics(merged)
    variables = {k: verify.VERIFY_VAR_LABELS[k] for k, v in metrics.items() if v["n"] >= 2}
    if not variables:
        raise HTTPException(400, "未找到至少两组有效整点配对。请检查日期、站点和气象要素。" + "".join(notes))
    paired = merged[[f"{k}_obs" for k in variables]].notna().any(axis=1)
    if not paired.all():
        notes.append(f"另有 {int((~paired).sum())} 个整点仅包含样本不足两组的要素，不计入有效配对数。")
        merged = merged.loc[paired]
    cols = ["timestamp"] + [f"{k}_{suffix}" for k in variables for suffix in ("obs", "fc")]
    token = uuid4().hex
    session.state["fc_verification"] = {"merged": merged[cols], "variables": variables,
                                        "model_label": model_label, "token": token}
    return {"variables": variables, "metrics": metrics, "count": len(merged), "token": token, "notes": notes,
            "figures": _verification_plots(session, next(iter(variables)))}


def _suggestions():
    by_name = {c["zh"]: c for c in places().values()}
    return [_normalize_city(by_name[name]) for name in RECOMMENDED]


def _dispatch(session, path, body):
    if not isinstance(body, dict):
        raise HTTPException(400, "请求格式不正确。")
    if path == "weather":
        result = _wall(session, update=body.get("update") is True, force=body.get("force") is True)
    elif path == "preferences":
        result = _save_preferences(session, body)
    elif path == "directory":
        result = {"cities": list(places().values())}
    elif path == "search":
        matches = _lookup(session, body)
        recent = session.state.setdefault("place_lookup", OrderedDict())
        result = {"cities": matches, "ids": [city_id(c) for c in matches]}
        for key, place in zip(result["ids"], matches, strict=True):
            recent[key] = place
            recent.move_to_end(key)
        while len(recent) > 40:
            recent.popitem(last=False)
    elif path == "forecast":
        result = _query(session, body) if body else _result(session, session.state)
    elif path == "air":
        result = _air_only(session, body)
    elif path == "previous":
        result = _previous(session, body)
    elif path == "trend":
        result = _trend(_require_result(session, body), body, _theme(session))
    elif path == "verify":
        result = _verification(session, body)
    elif path == "variable":
        data = session.state.get("fc_verification")
        if not data or data["token"] != body.get("token"):
            raise HTTPException(409, "验证结果已更新，请重新配对。")
        result = _verification_plots(session, body.get("variable"))
    elif path == "download":
        ctx = _require_result(session, body)
        output = forecast_export_frame(ctx)
        return download(export_data_csv(output), f"forecast_{ctx['city_id']}_{ctx['days']}d.csv",
                        "text/csv")
    else:
        raise HTTPException(404)
    if path in ("weather", "preferences") and not result["cities"]:
        result["suggestions"] = _suggestions()
    return json_response(result)


async def _endpoint(request):
    path = request.url.path.rsplit("/", 1)[-1]
    if path == "verify":
        async with request.form(max_files=2, max_fields=8, max_part_size=20 * 1024 * 1024) as form:
            fields = ("start", "end", "source", "station", "request_id", "mode", "fc_station")
            body = {key: form[key] for key in fields if isinstance(form.get(key), str)}
            for field in ("file", "forecast"):
                upload = form.get(field)
                if upload and getattr(upload, "filename", None):
                    if upload.size and upload.size > 20 * 1024 * 1024:
                        raise HTTPException(413, "单个文件最大 20 MiB。")
                    body[field] = (await upload.read(), upload.filename)
    else:
        body = await request.json() if request.method == "POST" else {}
    return await run_in_threadpool(_dispatch, request.state.session, path, body)


routes = [
    Route("/api/weather", _endpoint, methods=["GET", "POST"]),
    Route("/api/forecast", _endpoint, methods=["GET", "POST"]),
    Route("/api/weather/directory", _endpoint, methods=["GET"]),
    *(Route(f"/api/weather/{name}", _endpoint, methods=["POST"]) for name in ("preferences", "search")),
    *(Route(f"/api/forecast/{name}", _endpoint, methods=["POST"])
      for name in ("previous", "trend", "download", "verify", "variable", "air")),
]
