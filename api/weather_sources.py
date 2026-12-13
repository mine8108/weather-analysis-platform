"""Adapters for public weather sources. HTTP requests and quotas stay with the callers."""
import json
import re
from datetime import datetime, timezone

import numpy as np
import pandas as pd

from modules.nwp.time_window import beijing_time
from modules.weather_view_model import number

DYNAMICAL = "https://api.dynamical.org/v1/forecasts"
TIMER = "https://www.7timer.info/bin/civil.php"
MODEL = "ncep_gfs013"
PRODUCT = "noaa-gfs-forecast"
UNITS = {"temperature_2m": "degree_Celsius", "relative_humidity_2m": "percent",
         "wind_u_10m": "m s-1", "wind_v_10m": "m s-1", "precipitation_surface": "kg m-2 s-1"}
CLOUD = "total_cloud_cover_atmosphere"
RAIN, SNOW = "categorical_rain_surface", "categorical_snow_surface"


def _limit_reason(response):
    """Inspect only a small error document. Never echo provider text or read errors."""
    body = bytearray()
    try:
        for chunk in response.iter_content(2048):
            if len(body) + len(chunk) >= 2048:
                return None
            body.extend(chunk)
        data = json.loads(body)
    except Exception:
        # A broken stream or decoder must never replace the 429 or prevent fallback.
        return None
    reason = data.get("reason") if isinstance(data, dict) else None
    if isinstance(reason, str):
        reason = reason.strip().lower()
        if reason.startswith("too many concurrent requests"):
            return "concurrent"
        for period in ("minutely", "hourly", "daily"):
            if reason.startswith(period + " api request limit exceeded"):
                return period
    return None


def open_meteo_429_fields(response):
    """Only fixed labels and bounded numbers may enter the server log."""
    stamp = datetime.now(timezone.utc).isoformat(timespec="milliseconds")

    def numeric(name, *, fractional=False):
        value = response.headers.get(name, "")
        pattern = r"[0-9]{1,10}(?:\.[0-9]{1,8})?" if fractional else r"[0-9]{1,10}"
        return value if isinstance(value, str) and re.fullmatch(pattern, value) else "-"

    window = numeric("X-RateLimit-Window")
    reason = _limit_reason(response)
    source = "body"
    if not reason:
        reason = {"60": "minutely", "3600": "hourly", "86400": "daily"}.get(window, "unknown")
        source = "window" if reason != "unknown" else "unknown"
    return (f"at={stamp} reason={reason} reason_source={source}"
            f" retry_after_s={numeric('Retry-After')} window_s={window}"
            f" limit={numeric('X-RateLimit-Limit', fractional=True)}"
            f" remaining={numeric('X-RateLimit-Remaining', fractional=True)}"
            f" reset_unix={numeric('X-RateLimit-Reset')}")


def queries(cities, *, wall=False, days=7):
    variables = [*UNITS, CLOUD]
    if wall:
        variables.extend((RAIN, SNOW))
    return {"queries": [
        {"queryId": str(i), "dataProductId": PRODUCT, "initTime": "latest",
         "location": {"latitude": round(c["lat"], 4), "longitude": round(c["lon"], 4)},
         "variables": variables, "maxLeadTimeHours": 48 if wall else min(384, 24 * (days + 1))}
        for i, c in enumerate(cities)]}


def results(payload, count):
    rows = payload["results"]
    if not isinstance(rows, list):
        raise ValueError
    by_id = {r["queryId"]: r for r in rows if isinstance(r, dict)}
    if len(by_id) != len(rows) or not set(by_id) <= {str(i) for i in range(count)}:
        raise ValueError
    return [by_id.get(str(i)) for i in range(count)]


def dynamical_frame(row, city, as_of):
    """Use one NOAA GFS run. No interpolation of missing hours or splitting multihour rain."""
    if row["dataProduct"]["id"] != PRODUCT or len(row["forecasts"]) != 1:
        raise ValueError
    point = row["point"]["selected"]
    lat, lon = float(point["latitude"]), float(point["longitude"])
    if not (abs(lat - city["lat"]) <= .13 and abs((lon - city["lon"] + 180) % 360 - 180) <= .13):
        raise ValueError
    for name, unit in UNITS.items():
        if row["variables"][name]["unit"] != unit:
            raise ValueError
    run = row["forecasts"][0]
    init = pd.Timestamp(run["initTime"])
    now = beijing_time(as_of)
    if init.tzinfo is None or not pd.Timedelta(0) <= now - beijing_time(init) <= pd.Timedelta(hours=24):
        raise ValueError
    times = pd.to_datetime(run["validTimes"], utc=True, errors="raise")
    leads = run["leadTimeHours"]
    if (not 1 <= len(times) <= 209 or not times.is_monotonic_increasing or times.has_duplicates
            or len(leads) != len(times) or not (times == init + pd.to_timedelta(leads, unit="h")).all()
            or any(type(h) not in (int, float) or not 0 <= h <= 384 or h % 1
                   or (h > 120 and h % 3) for h in leads)):
        raise ValueError
    frame = pd.DataFrame({"timestamp": times.tz_convert("Asia/Shanghai").tz_localize(None)})
    def series(name):
        values = run["data"][name]
        if not isinstance(values, list) or len(values) != len(times):
            raise ValueError
        return pd.to_numeric(pd.Series(values), errors="coerce").replace([np.inf, -np.inf], np.nan)

    temp = series("temperature_2m")
    frame["temperature"] = temp.where(temp.between(-100, 65))
    rh = series("relative_humidity_2m")
    frame["humidity"] = rh.where(rh.between(0, 100))
    u, v = series("wind_u_10m"), series("wind_v_10m")
    frame["wind_speed"] = np.hypot(u, v)
    frame["wind_direction"] = (np.degrees(np.arctan2(-u, -v)) % 360).where(frame.wind_speed > 0)
    # Dynamical publishes mean kg m-2 s-1 over the preceding native step.
    rate = series("precipitation_surface")
    rate = rate.where(rate >= 0)
    hours = pd.Series(leads)
    frame["precipitation"] = (rate * 3600).where(hours.between(1, 120))
    frame["precipitation_3h"] = (rate * 10800).where(hours > 120)
    for field in ("apparent_temperature", "precipitation_probability", "weather_code"):
        frame[field] = np.nan
    if CLOUD in run["data"] and (row["variables"].get(CLOUD) or {}).get("unit") == "percent":
        try:
            clouds = series(CLOUD)
            frame["cloud_cover"] = clouds.where(clouds.between(0, 100))
        except ValueError:
            pass  # Only used to estimate the sky condition. Keep valid core fields.
    frame["station_id"] = f"GFS-Dynamical({lat:.2f},{lon:.2f})"
    if not frame.loc[frame.timestamp >= now.floor("h"), "temperature"].notna().any():
        raise ValueError
    frame.attrs["weather_metadata"] = dict(provider="dynamical", grid_lat=lat, grid_lon=lon,
                                           init_time=init.tz_convert("UTC").isoformat(),
                                           fetched_at=datetime.now(timezone.utc).isoformat())
    return frame


def _snapshot(temp, humidity, wind, code, day, stamp, source):
    return dict(temp=float(temp), humidity=humidity, wind=wind, code=code, is_day=int(day),
                valid_at=stamp.isoformat(timespec="minutes"), timezone="Asia/Shanghai",
                fetched_at=datetime.now(timezone.utc).isoformat(), source=source)


def _wall_points(hourly):
    """Keep distinct, valid native samples in Beijing time."""
    if not isinstance(hourly, dict):
        return {}
    times, values = hourly.get("time"), hourly.get("temperature_2m")
    if not isinstance(times, list) or not isinstance(values, list) or len(times) != len(values):
        return {}
    lookup = {}
    try:
        for t, v in zip(times, values):
            stamp, temp = beijing_time(t), number(v)
            if stamp in lookup or stamp != stamp.floor("h"):
                return {}
            lookup[stamp] = temp if temp is not None and -100 <= temp <= 65 else None
    except (TypeError, ValueError, OverflowError):
        return {}
    return lookup


def wall_temperatures(hourly, as_of, *, daily=None, step=1):
    """Prefer the Beijing calendar day. Never turn a partial day into a daily range."""
    now = beijing_time(as_of)
    today, start = now.normalize(), now.ceil("h")
    date = today.date().isoformat()
    result = dict(wall_date=date, trend=None)
    lookup = _wall_points(hourly)
    # A three-hourly product need not start at the next clock hour.
    first = min((t for t in lookup if t >= start), default=start) if step == 3 else start
    ahead = [lookup.get(first + pd.Timedelta(hours=i)) for i in range(0, 24, step)]
    if first - start < pd.Timedelta(hours=step) and ahead.count(None) <= len(ahead) // 2:
        result["trend"] = dict(first=first.isoformat(timespec="minutes"), step=step, values=ahead)

    if isinstance(daily, dict) and isinstance(daily.get("time"), list) and date in daily["time"]:
        i = daily["time"].index(date)
        low, high = daily.get("temperature_2m_min"), daily.get("temperature_2m_max")
        if isinstance(low, list) and isinstance(high, list) and i < min(len(low), len(high)):
            lo, hi = number(low[i]), number(high[i])
            if lo is not None and hi is not None and -100 <= lo <= hi <= 65:
                return dict(result, t_min=lo, t_max=hi, range_period="today")

    hours = [lookup.get(today + pd.Timedelta(hours=i)) for i in range(24)]
    if step == 1 and None not in hours:
        return dict(result, t_min=min(hours), t_max=max(hours), range_period="today")
    if result["trend"] and None not in ahead:
        return dict(result, t_min=min(ahead), t_max=max(ahead), range_period="next24")
    return result


def _precipitation_art(row, index):
    """Phase flags describe a model interval. Use them only for the illustration."""
    def flag(key):
        field = row["variables"].get(key)
        values = row["forecasts"][0]["data"].get(key)
        if (isinstance(field, dict) and field.get("unit") == "1"
                and isinstance(values, list) and len(values) == len(row["forecasts"][0]["validTimes"])):
            return number(values[index])

    flags = flag(RAIN), flag(SNOW)
    return {(1, 0): "rain", (0, 1): "snow"}.get(flags, "overcast")


def dynamical_weather(row, city, as_of):
    frame = dynamical_frame(row, city, as_of)
    now = beijing_time(as_of)
    values = frame.loc[frame.timestamp == now.floor("h")]
    if values.empty or number(values.iloc[0].temperature) is None:
        raise ValueError
    rec = values.iloc[0]
    clouds, rain = number(rec.get("cloud_cover")), number(rec.precipitation)
    code = None
    if clouds is not None and 0 <= clouds <= 100:
        code = 0 if clouds < 10 else 1 if clouds < 30 else 2 if clouds < 80 else 3
    day = 6 <= (now.hour - 8 + city["lon"] / 15) % 24 < 18
    result = _snapshot(rec.temperature, number(rec.humidity), number(rec.wind_speed), code,
                       day, rec.timestamp, "Dynamical · GFS")
    result.update(wall_temperatures({"time": frame.timestamp.tolist(),
                                     "temperature_2m": frame.temperature.tolist()}, as_of))
    result["condition"] = "有降水" if rain is not None and rain >= .1 else "模式预报"
    if result["condition"] == "有降水":
        result["code"] = None
        result["precipitation_art"] = _precipitation_art(row, rec.name)
    elif code is not None:
        result.pop("condition")
    return result


_TIMER_CODES = {"clear": 0, "pcloudy": 1, "mcloudy": 2, "cloudy": 3, "fog": 45,
                "lightrain": 61, "oshower": 80, "ishower": 80, "rain": 63,
                "lightsnow": 71, "snow": 73, "ts": 95, "tsrain": 95}


def timer_weather(data, as_of):
    """CIVIL is a 3-hour forecast. Its wind-speed categories are not m/s."""
    if data["product"] != "civil":
        raise ValueError
    now = beijing_time(as_of)
    init = beijing_time(datetime.strptime(data["init"], "%Y%m%d%H").replace(tzinfo=timezone.utc))
    if not pd.Timedelta(0) <= now - init <= pd.Timedelta(hours=24):
        raise ValueError
    choices = [(init + pd.Timedelta(hours=int(row["timepoint"])), row) for row in data["dataseries"]]
    stamp, row = min(choices, key=lambda pair: abs(pair[0] - now))
    temp = number(row.get("temp2m"))
    if abs(stamp - now) > pd.Timedelta(minutes=90) or temp is None or not -76 <= temp <= 60:
        raise ValueError
    humidity = number(str(row.get("rh2m", "")).rstrip("%"))
    weather = str(row.get("weather", ""))
    code = _TIMER_CODES.get(weather.removesuffix("night").removesuffix("day"))
    result = _snapshot(temp, humidity if humidity is not None and 0 <= humidity <= 100 else None,
                       None, code, not weather.endswith("night"), stamp, "7Timer! · 3 小时预报")
    result.update(wall_temperatures({"time": [t for t, _ in choices],
                                     "temperature_2m": [r.get("temp2m") for _, r in choices]}, as_of, step=3))
    return result
