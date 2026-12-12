"""Keep Streamlit's host connection while displaying the same-origin workbench."""
from datetime import datetime, timezone
from urllib.parse import urlsplit

import streamlit as st

st.set_page_config(page_title="气象分析工作台", page_icon="🌤️", layout="wide",
                   initial_sidebar_state="collapsed")
st.html("""
<style>
  [data-testid="stMainBlockContainer"] {padding:0;max-width:none}
  [data-testid="stHeader"], [data-testid="stToolbar"] {display:none}
  iframe[title="气象分析工作台"] {
    position:fixed;inset:0;width:100%;height:100dvh;border:0;display:block;
  }
</style>
""")
# Community Cloud wraps the Streamlit frontend under /~/+/. Do not accept an
# arbitrary frame URL from a browser or from query parameters.
page = urlsplit(st.context.url or "")
prefix = "/~/+" if page.path.startswith("/~/+/") or (page.hostname or "").endswith(".streamlit.app") else ""
st.iframe(f"{prefix}/workbench/", height="stretch", alt="气象分析工作台")


@st.cache_resource(show_spinner=False)
def _check_weather_egress():
    """One bounded cloud diagnostic per process. Fixed public city centres only."""
    import json
    import requests
    from api import forecast as fc

    batch = dict(latitude="39.9000,31.2300,23.1300,30.5700,30.2700,30.5900",
                 longitude="116.4100,121.4700,113.2600,104.0600,120.1500,114.3000", timezone="auto")
    checks = (
        ("gfs", fc.WEATHER, dict(latitude=39.9, longitude=116.41, hourly=",".join(fc.FIELDS.values()),
                                 timezone="Asia/Shanghai", wind_speed_unit="ms", temperature_unit="celsius",
                                 precipitation_unit="mm", forecast_days=7, models="gfs_seamless")),
        ("wall", fc.WEATHER, dict(**batch, forecast_days=1, wind_speed_unit="ms",
                                  current="temperature_2m,relative_humidity_2m,weather_code,wind_speed_10m,is_day",
                                  daily="temperature_2m_max,temperature_2m_min")),
        ("air", fc.AIR, dict(**batch, current=",".join(fc.POLLUTANTS.values()))),
    )
    for label, url, params in checks:
        status = 0
        try:
            with requests.get(url, params=params, timeout=(4, 18), stream=True, allow_redirects=False) as resp:
                status = resp.status_code
                data = bytearray()
                for chunk in resp.iter_content(16384):
                    data.extend(chunk)
                    if status != 200 or len(data) >= 262144:
                        break
                if status != 200:
                    tags = ("blocked", "forbidden", "access denied", "cloudflare", "bad gateway")
                    if status == 429:
                        tags = ("daily", "hourly", "minutely", "monthly", "concurrent",
                                "day", "hour", "minute", "rate limit") + tags
                    reason = next((t for t in tags if t.encode() in data.lower()), "http")
                else:
                    parsed = json.loads(data)
                    if label == "gfs":
                        df = fc._hourly(parsed, fc.FIELDS)
                        reason = "valid" if len(df) == 168 and df.temperature.notna().any() else "incomplete"
                    else:
                        valid = len(parsed) == 6 and all(fc._wall_row(row, label == "air") for row in parsed)
                        reason = "valid" if valid else "incomplete"
        except Exception as exc:
            reason = type(exc).__name__
            if isinstance(exc, requests.ConnectionError):
                flags = ("NameResolutionError", "CERTIFICATE_VERIFY_FAILED", "Connection refused",
                         "Network is unreachable", "Connection reset", "timed out")
                reason = next((t for t in flags if t in str(exc)), reason)
        print(f"weather-check {label} status={status} category={reason}", flush=True)
    return True


if ((page.hostname or "").endswith(".streamlit.app")
        and datetime.now(timezone.utc) < datetime(2026, 12, 12, 15, tzinfo=timezone.utc)):
    _check_weather_egress()
