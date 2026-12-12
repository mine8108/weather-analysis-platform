"""Forecast-only hourly AQI estimates, and a distinct city monitoring fallback."""
from __future__ import annotations

import csv
from decimal import Decimal, ROUND_HALF_EVEN
from datetime import datetime
import math

import pandas as pd

from modules.aqi import level_of
from modules.city_catalog import CITY_LIBRARY
from modules.nwp.time_window import beijing_time
from modules.weather_view_model import number

STANDARD = "HJ 633—2026"
OWM = "https://api.openweathermap.org/data/2.5/air_pollution/forecast"
CITY = "https://quotsoft.net/air/data/china_cities_"
CAMS_NAME = "Open-Meteo · CAMS"
OWM_NAME = "OpenWeather"
MONITOR = "中国环境监测总站 · Quotsoft"
# HJ 633—2026 sections 4.2–4.3, 5.3.1 and table 3. Hourly reporting
# uses the daily concentration breakpoints for PM. CO is in tenths of mg/m³.
_BOUNDS = {
    "pm2_5": (0, 35, 60, 115, 150, 250, 350, 500),
    "pm10": (0, 50, 120, 250, 350, 420, 500, 600),
    "so2": (0, 150, 500, 650, 800),
    "no2": (0, 100, 200, 700, 1200, 2340, 3090, 3840),
    "co": (0, 50, 100, 350, 600, 900, 1200, 1500),
    "o3": (0, 160, 200, 300, 400, 800, 1000, 1200),
}
_INDEX = (0, 50, 100, 150, 200, 300, 400, 500)
_NAMES = dict(pm2_5="PM2.5", pm10="PM10", so2="SO₂", no2="NO₂", co="CO", o3="O₃")


def _subindex(key, value):
    bounds = _BOUNDS[key]
    factor = 10 if key == "co" else 1
    x = int((Decimal(str(value)) * factor).to_integral_value(rounding=ROUND_HALF_EVEN))
    if x >= bounds[-1]:
        return _INDEX[len(bounds) - 1]  # Hourly SO₂ is capped at 200.
    for i, upper in enumerate(bounds[1:]):
        if x <= upper:
            span = upper - bounds[i]
            delta = (x - bounds[i]) * (_INDEX[i + 1] - _INDEX[i])
            return _INDEX[i] + (delta + span - 1) // span


def estimate(concentrations):
    """Do not inject rounded values into upstream model arrays or other analysis pages."""
    valid = {k: v for k in _BOUNDS if (v := number(concentrations.get(k))) is not None and v >= 0}
    indices = {k: _subindex(k, v) for k, v in valid.items()}
    aqi = max(indices.values(), default=None)
    incomplete = len(indices) != len(_BOUNDS)
    if incomplete and (aqi is None or aqi <= 100):
        aqi = None
    primary = "、".join(_NAMES[k] for k, x in indices.items() if x == aqi) if aqi and aqi > 50 else None
    return dict(aqi=aqi, level=level_of(aqi) if aqi is not None else "数据不足",
                primary=primary, incomplete=incomplete)


def openweather_frame(payload, city, as_of):
    """The OpenWeather 1–5 index is deliberately ignored. Components are µg/m³."""
    coord = payload["coord"]
    if isinstance(coord, dict):
        lat, lon = coord["lat"], coord["lon"]
    elif isinstance(coord, list) and len(coord) == 2:
        lat, lon = coord  # Documented order for the array response.
    else:
        raise ValueError
    if not (abs(lat - city["lat"]) < .02 and abs(lon - city["lon"]) < .02):
        raise ValueError
    now = beijing_time(as_of).floor("h")
    rows = []
    raw = payload["list"]
    if not isinstance(raw, list) or not 1 <= len(raw) <= 144:
        raise ValueError
    for point in raw:
        stamp = beijing_time(pd.Timestamp(point["dt"], unit="s", tz="UTC"))
        if stamp != stamp.floor("h") or stamp < now - pd.Timedelta(hours=12) or stamp > now + pd.Timedelta(days=6):
            raise ValueError
        gases = point["components"]
        values = {k: number(gases.get(k)) for k in _BOUNDS}
        if values["co"] is not None:
            values["co"] /= 1000
        rows.append(dict(timestamp=stamp, **values, **estimate(values)))
    frame = pd.DataFrame(rows)
    if frame.timestamp.duplicated().any() or not frame.timestamp.is_monotonic_increasing:
        raise ValueError
    # Leave a break in the curve at every missing hour.
    frame = frame.set_index("timestamp").asfreq("h").reset_index()
    if not frame.loc[frame.timestamp >= now, "aqi"].notna().any():
        raise ValueError
    return frame


def city_name(city):
    """Only an explicit city or a close library coordinate can identify a city aggregate."""
    lat, lon = city["lat"], city["lon"]
    if not (17 <= lat <= 54 and 73 <= lon <= 135):
        return ""
    name = city.get("zh", "").removesuffix("市")
    if name and all("一" <= c <= "鿿" for c in name) and name not in ("坐标", "当前位置", "自定义"):
        return name
    for c in CITY_LIBRARY:
        if math.hypot(c["lat"] - lat, c["lon"] - lon) <= .06:
            return c["zh"]
    return ""


def monitoring_rows(header, tail, day):
    """Parse complete AQI rows only. Never pick a city from a shifted or duplicate column."""
    titles = next(csv.reader([header.splitlines()[0].decode("utf-8-sig")]))
    if titles[:3] != ["date", "hour", "type"] or len(titles) < 4:
        raise ValueError
    unique = {i: c for i, c in enumerate(titles[3:], 3) if c and titles.count(c) == 1}
    rows = []
    for line in tail.splitlines():
        if b",AQI," not in line:
            continue
        row = next(csv.reader([line.decode("utf-8-sig")]))
        if len(row) != len(titles) or row[0] != day.strftime("%Y%m%d") or row[2] != "AQI":
            continue
        hour = int(row[1])
        if not 0 <= hour <= 23:
            continue
        stamp = datetime.combine(day, datetime.min.time()).replace(hour=hour)
        data = {c: int(x) for i, c in unique.items()
                if (x := number(row[i])) is not None and x.is_integer() and 0 <= x <= 500}
        rows.append((stamp, data))
    return sorted(rows, key=lambda r: r[0], reverse=True)


def observed(rows, city, as_of):
    name = city_name(city)
    now = beijing_time(as_of)
    for stamp, data in rows:
        if name in data and pd.Timedelta(0) <= now - stamp <= pd.Timedelta(hours=4):
            value = data[name]
            return dict(kind="observed", source=MONITOR, city=name, aqi=value, level=level_of(value),
                        valid_at=stamp.isoformat(timespec="minutes"), standard="城市发布值")
    return None
