"""Trusted place names and complete weather illustrations shared by wall and forecast."""
from __future__ import annotations

from functools import lru_cache
import json
from pathlib import Path

from .city_catalog import CITY_LIBRARY, _normalize_city
from .city_landmarks import landmark_for_city
from .weather_view_model import WEATHER_LABELS, city_id, number, weather_scene

DATA = Path(__file__).resolve().parents[1] / "assets" / "landmarks"
RECOMMENDED = ("南昌", "上海", "重庆", "北京", "九江", "赣州")
_KINDS = {"sunny": "clear", "partly-cloudy": "cloud", "cloudy": "cloud", "overcast": "overcast",
          "fog": "fog", "snow": "snow", "thunder": "rain", "rain": "rain"}
# Night paintings reuse the same viewpoint. Sharing a painting never changes the
# forecast label or weather code, which also controls the heavy-rain overlay.
_NIGHT_KINDS = {"clear": "clear", "cloud": "overcast", "overcast": "overcast", "rain": "rain"}
_CODES = {label: code for code, label in WEATHER_LABELS.items()}
# These existing model categories can use a denser rain curtain. Never infer
# a warning or a rainfall total from the illustration or a phase-only flag.
_DOWNPOUR = {65, 82, 97, 99}


@lru_cache(maxsize=1)
def places():
    """Reuse existing coordinates so adding a known city keeps its account identity."""
    original = {c["zh"].removeprefix("中国"): c for c in CITY_LIBRARY}
    result = {}
    for row in json.loads((DATA / "places.json").read_text(encoding="utf-8")):
        name = row["name"]
        city = original.get(name) or {"zh": name, "lat": row["lat"], "lon": row["lon"],
                                      "region": row["province"], "en": row["aliases"].split()[0]}
        city = _normalize_city(city)
        key = city_id(city)
        mark = landmark_for_city(city)
        result[key] = dict(city, id=key, province=row["province"], code=row["code"],
                           aliases=row["aliases"], landmark=mark["name"] if mark else "")
    return result


@lru_cache(maxsize=1)
def illustrations():
    return json.loads((DATA / "scenes.json").read_text(encoding="utf-8"))


def scene_for(city, code, is_day, *, large=False, precipitation=None):
    """Return one image plus a same-condition fallback. Unknown weather has no picture."""
    value = number(code)
    if value in WEATHER_LABELS:
        weather = weather_scene(value)
    elif precipitation in ("rain", "snow", "overcast"):
        weather = precipitation
    else:
        return None
    kind = _KINDS[weather]
    generic = "sky-" + ("night" if not is_day and kind == "clear" else kind)
    catalog = illustrations()
    mark = landmark_for_city(city)
    chosen = f"{mark['id']}-{kind}" if mark else None
    if mark and not is_day and kind in _NIGHT_KINDS:
        painted = f"{mark['id']}-{_NIGHT_KINDS[kind]}-night"
        if painted in catalog:
            chosen = painted
    size = "scenes" if large else "cards"

    def image(key):
        item = catalog[key]
        base = f"static/weather/art/{size}/{key}."
        result = {"key": key, "src": f"{base}{item[size]}.webp",
                  "size": item["size"], "tones": item["tones"]}
        if not large:
            result["avif"] = f"{base}{item['avif']}.avif"
        return result

    custom = chosen in catalog
    return {"image": image(chosen if custom else generic), "fallback": image(generic) if custom else None,
            "landmark": mark["name"] if custom else "", "night": not is_day,
            "overcast": weather == "overcast", "downpour": value in _DOWNPOUR}


def forecast_scene(city, condition):
    # A daily aggregate has no single local hour. Use the daytime version for that day.
    return scene_for(city, _CODES.get(condition), True, large=True)
