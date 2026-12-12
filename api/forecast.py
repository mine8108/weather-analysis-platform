"""Weather and forecast endpoints. Only server-held clients access quota and GFS RPCs."""
from __future__ import annotations

import json
import time
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo
from uuid import uuid4

import numpy as np
import pandas as pd
import requests
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.routing import Route

from api.core import download, json_response, reserve_outbound
from config import AQI_STANDARD_LABEL, LIFE_INDEX_META, WARN_LEVEL_ORDER
from modules import gfs_cache, verify
from modules.aqi import comprehensive_aqi
from modules.chart_theme import apply as apply_theme
from modules.city_catalog import (
    CITY_LIBRARY, MAX_CITIES, _clean_city_name, _normalize_city, parse_lat_lon,
)
from modules.forecast_context import commit_success, make_intent, restore_previous
from modules.nwp.calc import _analyze_forecast, _calc_life_indices, heat_index
from modules.nwp.contract import (
    _FC_HOURLY, _cache_covers_today, _gfs_cache_coords, _gfs_forecast_cache_key,
    _gfs_df_to_records, _gfs_records_to_df,
)
from modules.nwp.figures import _high_temp_72h_panel, _wind_rose_chart, air_quality_aqi_chart
from modules.nwp.presentation import (
    forecast_figure, forecast_summary, numeric_series, precipitation_windows,
)
from modules.nwp.time_window import beijing_times, calendar_forecast, future_hourly_forecast
from modules.report.base import export_data_csv
from modules.warn_rules import threshold_context
from modules.weather_view_model import build_cards, city_id, number

BEIJING = ZoneInfo("Asia/Shanghai")
WEATHER = "https://api.open-meteo.com/v1/forecast"
AIR = "https://air-quality-api.open-meteo.com/v1/air-quality"
SEARCH = "https://geocoding-api.open-meteo.com/v1/search"
REVERSE = "https://api.bigdatacloud.net/data/reverse-geocode-client"
POLLUTANTS = {"pm2_5": "pm2_5", "pm10": "pm10", "co": "carbon_monoxide",
              "no2": "nitrogen_dioxide", "so2": "sulphur_dioxide", "o3": "ozone"}
FIELDS = dict(zip(("temperature", "humidity", "apparent_temperature", "precipitation",
                   "wind_speed", "wind_direction", "weather_code", "precipitation_probability"),
                  _FC_HOURLY, strict=True))
BAD_DATA = "气象服务暂未提供有效数据，请稍后重试。"


def _fetch(session, url, params):
    # Direct calls only. Streaming bounds the decoded payload even on compressed responses.
    reserve_outbound(session)
    try:
        with requests.get(url, params=params, timeout=(4, 18), stream=True, allow_redirects=False) as r:
            if r.status_code != 200:
                raise HTTPException(502, BAD_DATA)
            raw = bytearray()
            for chunk in r.iter_content(65536):
                raw.extend(chunk)
                if len(raw) > 5 * 1024 * 1024:
                    raise HTTPException(502, "气象服务响应过大，请缩短日期区间。")
            result = json.loads(raw)
    except (ValueError, requests.RequestException, RecursionError):
        raise HTTPException(502, BAD_DATA) from None
    if not isinstance(result, (dict, list)):
        raise HTTPException(502, BAD_DATA)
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
    aq = comprehensive_aqi(concentrations)
    return {**concentrations, "aqi": aq["aqi"], "level": aq["level"], "primary": aq["primary"]}


def _wall_row(row, air):
    cur = row.get("current") or {}
    if air:
        values = _air_values(cur)
        if values["aqi"] is None:
            raise ValueError
        return values
    if number(cur.get("temperature_2m")) is None:
        raise ValueError
    daily = row.get("daily") or {}
    return {"temp": cur.get("temperature_2m"), "humidity": cur.get("relative_humidity_2m"),
            "wind": cur.get("wind_speed_10m"), "code": cur.get("weather_code"),
            "is_day": cur.get("is_day", 1), "valid_at": cur.get("time"),
            "timezone": row.get("timezone"), "fetched_at": datetime.now(timezone.utc).isoformat(),
            "t_max": (daily.get("temperature_2m_max") or [None])[0],
            "t_min": (daily.get("temperature_2m_min") or [None])[0]}


def _wall(session, *, update, force=False):
    cities, visible = _preferences(session)
    active = (session.state.get("fc_result_context") or {}).get("city_id")
    ids = [city_id(c) for c in cities]
    data = {}
    errors = []
    now = time.monotonic()
    for air, name, ttl in ((False, "weather", 600), (True, "air", 1800)):
        cache = session.state.get("wall_" + name, {})
        pending = [i for i in ids if force or i not in cache or now - cache[i][0] >= ttl]
        if pending and visible and update:
            batch = [c for c in cities if city_id(c) in pending]
            params = {"latitude": ",".join(f"{c['lat']:.4f}" for c in batch),
                      "longitude": ",".join(f"{c['lon']:.4f}" for c in batch), "timezone": "auto"}
            if air:
                params["current"] = ",".join(POLLUTANTS.values())
            else:
                params.update(current="temperature_2m,relative_humidity_2m,weather_code,wind_speed_10m,is_day",
                              daily="temperature_2m_max,temperature_2m_min", forecast_days=1, wind_speed_unit="ms")
            try:
                rows = _fetch(session, AIR if air else WEATHER, params)
                if not isinstance(rows, list):
                    rows = [rows]
                if len(rows) != len(batch):
                    raise HTTPException(502, BAD_DATA)
                for key, row in zip(pending, rows):
                    try:
                        cache[key] = (now, _wall_row(row, air))
                    except (ValueError, TypeError, IndexError, KeyError, AttributeError):
                        errors.append(BAD_DATA)
            except HTTPException as exc:
                errors.append(exc.detail)
            session.state["wall_" + name] = {k: cache[k] for k in ids if k in cache}
        data[name] = {k: dict(cache[k][1], stale=k in pending and cache[k][0] != now)
                      for k in ids if k in cache}
    return {"visible": visible, "cities": cities, "maximum": MAX_CITIES,
            "cards": build_cards(cities, data["weather"], data["air"], active_city=active),
            "message": next(iter(errors), ""), "today": datetime.now(BEIJING).date().isoformat()}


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


def _gfs(session, city, model, days, as_of, *, start=None, end=None):
    lat, lon = _gfs_cache_coords(city["lat"], city["lon"])
    window = f"{start:%Y%m%d}_{end:%Y%m%d}" if start else None
    key = _gfs_forecast_cache_key(lat, lon, days, model, window)
    local = session.state.get("gfs_cache")
    if local and local[0] == key and time.monotonic() - local[1] < 3600:
        if window or _cache_covers_today(local[2], days, as_of=as_of):
            return local[2]
    rows = gfs_cache.read_from(session.admin, key)
    if rows:
        try:
            cached = _gfs_records_to_df(rows)
            if set(FIELDS).issubset(cached) and (window or _cache_covers_today(cached, days, as_of=as_of)):
                return cached
        except (ValueError, KeyError, TypeError):
            pass
    params = {"latitude": lat, "longitude": lon, "hourly": ",".join(_FC_HOURLY),
              "timezone": "Asia/Shanghai", "wind_speed_unit": "ms",
              "temperature_unit": "celsius", "precipitation_unit": "mm"}
    if window:
        params.update(start_date=start.isoformat(), end_date=end.isoformat())
    else:
        params["forecast_days"] = days
    if model:
        params["models"] = model
    data = _fetch(session, WEATHER, params)
    frame = _hourly(data, FIELDS)
    first = pd.Timestamp(start) if window else pd.Timestamp(as_of).tz_convert(BEIJING).tz_localize(None).normalize()
    if (len(frame) > days * 24 or frame.timestamp.min() < first
            or frame.timestamp.max() >= first + pd.Timedelta(days=days)
            or not frame[["temperature", "precipitation", "wind_speed"]].notna().any().any()):
        raise HTTPException(502, BAD_DATA)
    units = data.get("hourly_units") or {}
    if units.get("wind_speed_10m", "m/s") == "km/h":
        frame["wind_speed"] /= 3.6
    elif units.get("wind_speed_10m", "m/s") not in ("m/s", "ms"):
        raise HTTPException(502, "气象服务返回了不支持的风速单位。")
    for variable, low, high in (("precipitation", 0, np.inf), ("wind_speed", 0, np.inf),
                                ("humidity", 0, 100), ("wind_direction", 0, 360),
                                ("precipitation_probability", 0, 100)):
        frame[variable] = frame[variable].where(frame[variable].between(low, high))
    frame["station_id"] = f"GFS({lat:.2f},{lon:.2f})"
    frame.attrs["weather_metadata"] = {"fetched_at": datetime.now(timezone.utc).isoformat(),
                                      "grid_lat": data.get("latitude"), "grid_lon": data.get("longitude")}
    session.state["gfs_cache"] = (key, time.monotonic(), frame)
    if len(frame) <= 1000 and session.admin is not None:
        rows = _gfs_df_to_records(frame)
        if len(json.dumps(rows).encode()) <= 100_000:
            gfs_cache.save_to(session.admin, key, lat, lon, days, model, rows)
    return frame


def _air_forecast(session, city, days, as_of):
    days = min(days, 7)
    params = {"latitude": city["lat"], "longitude": city["lon"], "timezone": "Asia/Shanghai",
              "hourly": ",".join(POLLUTANTS.values()), "forecast_days": days}
    cached = session.state.get("aq_cache")
    if cached and cached[0] == params and time.monotonic() - cached[1] < 3600:
        if _cache_covers_today(cached[2], days, as_of=as_of):
            return cached[2]
    h = _hourly(_fetch(session, AIR, params), POLLUTANTS)
    results = [_air_values({raw: row[k] for k, raw in POLLUTANTS.items()}) for _, row in h.iterrows()]
    frame = pd.DataFrame(results)
    frame["timestamp"] = h["timestamp"]
    frame = calendar_forecast(frame, as_of, days)
    if frame.empty or not frame["aqi"].notna().any():
        raise HTTPException(502, BAD_DATA)
    session.state["aq_cache"] = (params, time.monotonic(), frame)
    return frame


def _current(session, city, model):
    params = {"latitude": city["lat"], "longitude": city["lon"], "timezone": "Asia/Shanghai",
              "current": ",".join(k for k in _FC_HOURLY if k != "precipitation_probability"),
              "wind_speed_unit": "ms", "temperature_unit": "celsius", "precipitation_unit": "mm"}
    if model:
        params["models"] = model
    cached = session.state.get("fc_current")
    if cached and cached[0] == params and time.monotonic() - cached[1] < 600:
        return cached[2]
    data = _fetch(session, WEATHER, params)
    cur = data.get("current") if isinstance(data, dict) else None
    if not isinstance(cur, dict) or number(cur.get("temperature_2m")) is None:
        raise HTTPException(502, BAD_DATA)
    result = {name: number(cur.get(raw)) for name, raw in FIELDS.items()}
    result["valid_at"] = cur.get("time")
    session.state["fc_current"] = (params, time.monotonic(), result)
    return result


def _theme(session):
    return session.state.get("metadata", {}).get("theme") == "dark"


def _fig(fig, dark):
    if fig is None:
        return None
    return json.loads(apply_theme(fig, dark).to_json())


def _trend(context, options, dark):
    frame = context["data"]
    window = options.get("hours", 12)
    if type(window) is not int or window not in (1, 3, 6, 12, 24):
        raise HTTPException(400, "不支持的降水累计窗口。")
    fig = forecast_figure(frame, apparent=options.get("apparent", True) is True,
                          precipitation_hours=window, probability=options.get("probability") is True,
                          context=context, dark=dark)
    fig.update_layout(margin=dict(l=56, r=22, t=52, b=48), height=420)
    return {"figure": json.loads(fig.to_json()), "hours": window,
            "incomplete": int((~precipitation_windows(frame, window)["complete"]).sum()),
            "has_probability": numeric_series(frame, "precipitation_probability").between(0, 100).any()}


def _require_result(session, body):
    ctx = session.state.get("fc_result_context")
    if not ctx or ctx["request_id"] != body.get("request_id"):
        raise HTTPException(409, "当前预报已更新或过期，请刷新页面。")
    return ctx


def _query(session, body):
    model, days = body.get("model", "gfs_seamless"), body.get("days", 7)
    if type(days) is not int or not 1 <= days <= 16 or model not in ("gfs_seamless", None):
        raise HTTPException(400, "请选择有效模式及 1 至 16 天的预报时段。")
    if body.get("city_id"):
        city = next((c for c in _preferences(session)[0] + _suggestions()
                     if city_id(c) == body["city_id"]), None)
    else:
        city = _normalize_city({"zh": "坐标", "lat": body.get("lat"), "lon": body.get("lon")})
        if city:
            city["zh"] = f"{city['lat']:.2f}°, {city['lon']:.2f}°"
            city = next((c for c in _preferences(session)[0] if city_id(c) == city_id(city)), city)
    if not city:
        raise HTTPException(400, "该城市或坐标无效，请重新选择。")
    source = body.get("source")
    if source not in ("import", "charts", "forecast", "vision", "export", "codec", "manual", "admin", "cloud"):
        source = "forecast"
    intent = make_intent(city, days, model=model, source_route=source)
    as_of = intent["requested_at"]
    full = _gfs(session, city, model, max(4, days), as_of)
    draft = {}
    try:
        frame = calendar_forecast(full, as_of, days)
        commit_success(draft, intent, frame, future_frame=full)
    except ValueError:
        raise HTTPException(502, BAD_DATA) from None
    extra = {"air": None, "current": None, "notices": []}
    try:
        extra["air"] = _air_forecast(session, city, days, as_of)
    except HTTPException as exc:
        extra["notices"].append("空气质量暂缺。" + exc.detail)
    try:
        extra["current"] = _current(session, city, model)
    except HTTPException:
        extra["notices"].append("当前模式天气暂缺，采用最近可用的逐时预报。")
    prior = session.state
    draft.update(fc_extra=extra, _forecast_previous_result=prior.get("fc_result_context"),
                 fc_previous_extra=prior.get("fc_extra"))
    result = _result(session, draft)
    prior.update(draft)
    prior.pop("fc_verification", None)
    return result


def _result(session, state):
    ctx = state.get("fc_result_context")
    if not ctx:
        return {"context": None, "today": datetime.now(BEIJING).date()}
    frame = ctx["data"]
    dark = _theme(session)
    extra = state["fc_extra"]
    current, air = extra["current"], extra["air"]
    hours, horizon = future_hourly_forecast(ctx["future_data"], ctx["requested_at"])
    hi = heat_index(numeric_series(hours, "temperature"), numeric_series(hours, "humidity"))
    peaks = {"temperature": numeric_series(hours, "temperature").max(),
             "apparent": numeric_series(hours, "apparent_temperature").max(),
             "heat_index": float(hi[np.isfinite(hi)].max()) if np.isfinite(hi).any() else None}
    if current is None and not hours.empty:
        row = hours.iloc[0]
        current = {**{k: row.get(k) for k in FIELDS}, "valid_at": row.timestamp, "fallback": True}
    indices = _calc_life_indices(hours, current, as_of=ctx["requested_at"], complete=horizon["complete"])
    with threshold_context(session.state.get("_custom_thresholds", {})):
        analysis = _analyze_forecast(frame)
    analysis["warnings"].sort(key=lambda warning: WARN_LEVEL_ORDER.get(warning["level"], 9))
    rose, stats = _wind_rose_chart(frame, dark=dark)
    if rose is not None:
        rose.update_layout(height=465, margin=dict(l=30, r=30, t=42, b=8), title_text="",
                           legend=dict(orientation="h", y=-.12, x=0, font=dict(size=11)))
    heat_fig = _high_temp_72h_panel(hours, dark=dark) if not hours.empty else None
    if heat_fig is not None:
        heat_fig.update_layout(title_text="", margin=dict(l=50, r=88, t=18, b=46))
    aq_fig = air_quality_aqi_chart(air, dark=dark) if air is not None else None
    state.update(fc_analysis=analysis, life_indices=indices, nwp_air_quality_for_analysis=air)
    summary = forecast_summary(frame)
    summary["hours"] = ctx["days"] * 24
    summary["precipitation_complete"] &= summary["valid_rain_hours"] == summary["hours"]
    return {"context": {k: v for k, v in ctx.items() if k not in ("data", "future_data")},
            "previous": bool(state.get("_forecast_previous_result")), "summary": summary,
            "current": current, "trend": _trend(ctx, {}, dark), "air": _fig(aq_fig, dark),
            "aq_standard": AQI_STANDARD_LABEL, "notices": extra["notices"], "analysis": analysis,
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


def _paired_frame(frame, station, name):
    from modules.dataset import time_note

    if time_note(frame):
        raise HTTPException(400, f"{name}资料含系统生成的日期或时刻，请提供完整的真实时间后再检验。")
    if frame is None or frame.empty or "timestamp" not in frame:
        raise HTTPException(400, f"{name}资料缺少有效时间列。")
    if "station_id" in frame:
        stations = frame["station_id"].dropna().astype(str).unique()
        if len(stations) > 1 or station:
            if station not in stations:
                raise HTTPException(400, f"请在{name}站号栏填写文件中的一个站号。")
            frame = frame.loc[frame.station_id.astype(str) == station]
    present = [k for k in verify.VERIFY_VARS if k in frame]
    if not present:
        raise HTTPException(400, f"{name}资料至少需要气温、相对湿度、风速或降水中的一项。")
    data = frame[["timestamp", *present]].copy()
    data["timestamp"] = beijing_times(data.timestamp)
    for field in present:
        data[field] = pd.to_numeric(data[field], errors="coerce")
    data = data.dropna(subset=["timestamp"]).sort_values("timestamp", kind="stable")
    if data.empty:
        raise HTTPException(400, f"{name}资料缺少有效时次。")
    return data


def _verification(session, body):
    from api.observations import fetch_history, parse_file

    local = body.get("mode") == "local"
    if local:
        if not body.get("forecast"):
            raise HTTPException(400, "请选择本地逐时预报文件。")
        fc = _paired_frame(parse_file(*body["forecast"])[0], body.get("fc_station"), "预报")
        model_label = "本地预报"
        first, last = fc.timestamp.min().date(), fc.timestamp.max().date()
    else:
        ctx = _require_result(session, body)
        city = ctx["city"]
        model_label = "GFS 预报" if ctx["model"] else "自动混合预报"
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
    obs = _paired_frame(obs, body.get("station"), "观测")
    obs = calendar_forecast(obs, start, days)
    if obs.empty:
        raise HTTPException(400, "观测资料不覆盖所选日期。")
    if local:
        fc = calendar_forecast(fc, start, days)
    else:
        fc = _gfs(session, city, ctx["model"], days, start, start=start, end=end)
    merged = verify.align_obs_fc(obs, fc).sort_values("timestamp")
    metrics = verify.compute_metrics(merged)
    variables = {k: verify.VERIFY_VAR_LABELS[k] for k, v in metrics.items() if v["n"] >= 2}
    if not variables:
        raise HTTPException(400, "未找到至少两组有效整点配对。请检查日期、站点和气象要素。")
    cols = ["timestamp"] + [f"{k}_{suffix}" for k in variables for suffix in ("obs", "fc")]
    token = uuid4().hex
    session.state["fc_verification"] = {"merged": merged[cols], "variables": variables,
                                        "model_label": model_label, "token": token}
    return {"variables": variables, "metrics": metrics, "count": len(merged), "token": token,
            "figures": _verification_plots(session, next(iter(variables)))}


def _suggestions():
    return [city for city in CITY_LIBRARY if city["zh"] in ("北京", "杭州", "南昌")]


def _dispatch(session, path, body):
    if not isinstance(body, dict):
        raise HTTPException(400, "请求格式不正确。")
    if path == "weather":
        result = _wall(session, update=body.get("update") is True, force=body.get("force") is True)
    elif path == "preferences":
        result = _save_preferences(session, body)
    elif path == "search":
        result = {"cities": _lookup(session, body)}
    elif path == "forecast":
        result = _query(session, body) if body else _result(session, session.state)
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
        return download(export_data_csv(ctx["data"]), f"forecast_{ctx['city_id']}_{ctx['days']}d.csv",
                        "text/csv")
    else:
        raise HTTPException(404)
    if path in ("weather", "preferences") and not result["cities"]:
        suggestions = _suggestions()
        result["suggestions"] = suggestions
        result["cards"] = build_cards(suggestions, {})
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
    *(Route(f"/api/weather/{name}", _endpoint, methods=["POST"]) for name in ("preferences", "search")),
    *(Route(f"/api/forecast/{name}", _endpoint, methods=["POST"])
      for name in ("previous", "trend", "download", "verify", "variable")),
]
