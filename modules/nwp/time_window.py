"""Calendar-day and forward hourly forecast windows in Beijing time."""
from __future__ import annotations

import pandas as pd


def beijing_time(value):
    """Return a naive Beijing timestamp; naive input already denotes Beijing time."""
    stamp = pd.Timestamp(value)
    if pd.isna(stamp):
        raise ValueError("预报请求时间无效")
    if stamp.tzinfo is not None:
        stamp = stamp.tz_convert("Asia/Shanghai").tz_localize(None)
    return stamp


def beijing_times(values):
    """Open-Meteo's naive times are local; timezone-aware times are converted."""
    timestamps = pd.to_datetime(values, errors="coerce")
    if isinstance(timestamps.dtype, pd.DatetimeTZDtype):
        timestamps = timestamps.dt.tz_convert("Asia/Shanghai").dt.tz_localize(None)
    return timestamps


def calendar_forecast(frame, as_of, days):
    """Keep the selected natural days starting on the request's Beijing date."""
    if frame is None or frame.empty or "timestamp" not in frame:
        raise ValueError("预报返回为空，原有结果已保留")
    start = beijing_time(as_of).normalize()
    times = beijing_times(frame["timestamp"])
    selected = frame.loc[(times >= start) & (times < start + pd.Timedelta(days=days))].copy()
    selected["timestamp"] = times.loc[selected.index]
    return selected


def calendar_precipitation(frame, full=None):
    """Rain intervals ending in (first midnight, last midnight] in Beijing time.

    Keep instantaneous values in calendar_forecast. A missing final boundary is
    a missing interval, never an invitation to borrow the first row's rainfall.
    The native 3 h series remains separate, including at the hourly transition.
    """
    times = beijing_times(frame["timestamp"])
    start = times.min().normalize()
    end = times.max().normalize() + pd.Timedelta(days=1)
    source = frame if full is None else full
    values = source.set_index(beijing_times(source["timestamp"]))
    grid = pd.date_range(start, end, freq="h", inclusive="right", name="timestamp")
    rain = pd.DataFrame(index=grid)
    for field in ("precipitation", "precipitation_3h"):
        if field not in values and field != "precipitation":
            continue
        series = pd.to_numeric(values.get(field, pd.Series(dtype=float)), errors="coerce")
        rain[field] = series.where(series.ge(0) & series.lt(float("inf"))).reindex(grid)
    if "precipitation_3h" in rain:
        # Never count a covered hour twice. If even one hourly amount is
        # available, keep that native hour; don't estimate the other two.
        rain.loc[grid < start + pd.Timedelta(hours=3), "precipitation_3h"] = float("nan")
        occupied = rain.precipitation.notna().rolling(3, min_periods=1).max().astype(bool)
        rain.loc[occupied, "precipitation_3h"] = float("nan")
        last_end = start
        for stamp in rain.index[rain.precipitation_3h.notna()]:
            if stamp - last_end < pd.Timedelta(hours=3):
                rain.loc[stamp, "precipitation_3h"] = float("nan")
            else:
                last_end = stamp
    return rain.reset_index()


def daily_precipitation(rain):
    """Sum observed intervals by their covered date, leaving gaps visible.

    Do not apportion a native 3-hour interval spanning two different dates.
    It still remains available in the period total, chart and CSV.
    """
    day = (rain.timestamp - pd.Timedelta(hours=1)).dt.normalize()
    one = rain["precipitation"]
    three = pd.Series(float("nan"), index=one.index)
    if "precipitation_3h" in rain:
        three = rain["precipitation_3h"].where(rain.timestamp - pd.Timedelta(hours=3) >= day)
    values = one.fillna(0) + three.fillna(0)
    coverage = one.notna().astype(int) + three.notna().astype(int) * 3
    grouped = pd.DataFrame({"total": values, "hours": coverage}).groupby(day.dt.date).sum()
    grouped["total"] = grouped["total"].where(grouped.hours > 0)
    return grouped


def forecast_export_frame(context):
    """Export native end times, without moving the next midnight's rain to 23:00."""
    frame = context["data"]
    rain = calendar_precipitation(frame, context.get("future_data")).set_index("timestamp")
    output = frame.assign(timestamp=beijing_times(frame.timestamp)).set_index("timestamp")
    if rain.iloc[-1].notna().any():
        # Only the accumulation belongs to this period, not the next day's
        # temperature, wind, etc. Preserve the station for later verification.
        output = output.reindex(output.index.append(rain.index[-1:]))
        if "station_id" in output:
            output.loc[rain.index[-1], "station_id"] = frame["station_id"].iloc[0]
    for field in rain:
        output[field] = rain[field].reindex(output.index)
    output = output.reset_index()
    start = (output.timestamp - pd.Timedelta(hours=1)).where(output.precipitation.notna())
    if "precipitation_3h" in output:
        start = start.mask(output.precipitation_3h.notna(), output.timestamp - pd.Timedelta(hours=3))
    output["precipitation_interval_start"] = start
    output["forecast_source"] = context.get("source", "")
    output["init_time_utc"] = context.get("provider_metadata", {}).get("init_time", "")
    return output


def forward_rainfall(frame, as_of, hours=72):
    """Next available interval ends, strictly later than the request time."""
    first = beijing_time(as_of).floor("h") + pd.Timedelta(hours=1)
    ends = pd.date_range(first, periods=hours, freq="h", name="timestamp")
    return frame.set_index(beijing_times(frame.timestamp)).precipitation.reindex(ends)


def future_hourly_forecast(frame, as_of, hours=72):
    """Select hourly valid times in [request time, request time + hours).

    The API reports instantaneous values on whole hours and precipitation for
    the preceding hour.  Coverage counts distinct expected whole-hour stamps.
    """
    request_time = beijing_time(as_of)
    first = request_time.ceil("h")
    end = request_time + pd.Timedelta(hours=hours)
    expected = pd.date_range(first, periods=hours, freq="h")
    times = beijing_times(frame["timestamp"])
    selected = frame.loc[(times >= request_time) & (times < end)].copy()
    selected["timestamp"] = times.loc[selected.index]
    selected_times = beijing_times(selected["timestamp"])
    complete = pd.DatetimeIndex(selected_times).equals(expected)
    return selected, {"requested_at": request_time, "first": first,
                      "last": expected[-1], "expected": hours,
                      "present": int(selected_times.nunique()), "complete": complete}
