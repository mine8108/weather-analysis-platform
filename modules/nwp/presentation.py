"""Forecast plot semantics: aligned axes, explicit accumulation, honest missing data."""
from __future__ import annotations

import numpy as np
import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots

from modules.chart_theme import apply as apply_theme
from modules.design_tokens import tokens_for
from modules.nwp.time_window import calendar_precipitation, daily_precipitation
from modules.weather_view_model import WEATHER_LABELS


def numeric_series(frame, field):
    value = frame[field] if field in frame else pd.Series(np.nan, index=frame.index)
    return pd.to_numeric(value, errors="coerce").replace([np.inf, -np.inf], np.nan)


def precipitation_windows(frame, hours=12):
    """Open-Meteo timestamps mark the END of the preceding one-hour interval.

    Right-closed bins contain (end-hours, end]. Partial/missing bins remain NaN.
    A missing or invalid value must never become a dry interval.
    """
    if hours not in (1, 3, 6, 12, 24):
        raise ValueError("不支持的降水累计窗口")
    series = pd.Series(numeric_series(frame, "precipitation").to_numpy(),
                       index=pd.DatetimeIndex(pd.to_datetime(frame["timestamp"])))
    series = series.where(series >= 0).sort_index()
    if series.index.has_duplicates:
        raise ValueError("降水时间轴包含重复时次")
    if series.empty:
        return pd.DataFrame(columns=["end", "start", "precipitation", "valid_hours", "complete"])
    grid = pd.date_range(series.index.min(), series.index.max(), freq="h")
    series = series.reindex(grid)
    grouped = series.resample(f"{hours}h", closed="right", label="right", origin="start_day")
    count = grouped.count()
    total = grouped.sum(min_count=hours).where(count == hours)
    result = pd.DataFrame({"end": total.index, "start": total.index - pd.Timedelta(hours=hours),
                           "precipitation": total.to_numpy(), "valid_hours": count.to_numpy(),
                           "complete": (count == hours).to_numpy()})
    return result


def chart_rain_windows(rain_frame, hours):
    """Avoid counting the native three-hour segment as missing hourly data."""
    windows = precipitation_windows(rain_frame, hours)
    native = numeric_series(rain_frame, "precipitation_3h").notna()
    if native.any():
        last_hourly = rain_frame.loc[native, "timestamp"].min() - pd.Timedelta(hours=3)
        windows = windows.loc[windows["start"] < last_hourly]
    return windows


def forecast_summary(frame, *, rain_frame=None):
    temp = numeric_series(frame, "temperature")
    wind = numeric_series(frame, "wind_speed")
    rain_frame = frame if rain_frame is None else rain_frame
    rain = numeric_series(rain_frame, "precipitation").where(lambda s: s >= 0)
    def extremum(series, high):
        if not series.notna().any():
            return {"value": None, "time": None}
        idx = series.idxmax() if high else series.idxmin()
        return {"value": float(series.loc[idx]), "time": str(frame.loc[idx, "timestamp"])}
    times = pd.DatetimeIndex(pd.to_datetime(rain_frame["timestamp"]))
    expected = len(pd.date_range(times.min(), times.max(), freq="h")) if len(times) else 0
    return {"maximum": extremum(temp, True), "minimum": extremum(temp, False),
            "wind_maximum": extremum(wind, True), "precipitation": float(rain.sum()) if rain.notna().any() else None,
            "precipitation_complete": bool(expected and len(times.unique()) == expected and rain.notna().all()),
            "valid_rain_hours": int(rain.notna().sum()), "hours": expected}


def daily_forecasts(frame, full, *, rain_frame=None):
    """Daily readings use Beijing dates. Do not split native intervals across midnight."""
    rows = []
    rain = daily_precipitation(calendar_precipitation(frame, full) if rain_frame is None else rain_frame)
    for day, values in frame.groupby(frame.timestamp.dt.normalize()):
        hours = int(rain.at[day.date(), "hours"])
        total = float(rain.at[day.date(), "total"]) if hours else None
        temps = numeric_series(values, "temperature").dropna()
        codes = numeric_series(values, "weather_code").dropna()
        clouds = numeric_series(values, "cloud_cover").where(lambda s: s.between(0, 100)).mean()
        condition = "天气待定"
        if not codes.empty:
            severe = codes.loc[codes >= 51]
            code = int(severe.max() if len(severe) else codes.mode().iloc[0])
            condition = WEATHER_LABELS.get(code, condition)
        elif pd.notna(clouds):
            condition = "晴" if clouds < 10 else "晴间多云" if clouds < 30 else "多云" if clouds < 80 else "阴"
        if total is not None and total >= .1 and (codes.empty or codes.max() < 51):
            condition = "有降水"
        rows.append(dict(date=day.date().isoformat(), low=temps.min(), high=temps.max(), samples=len(temps),
                         condition=condition, rain=total, rain_hours=hours,
                         wind=numeric_series(values, "wind_speed").max()))
        if len(rows) == 7:
            break
    return rows


def temperature_changes(hours):
    """Compare only pairs exactly 24 hours apart. An unavailable comparison is not a zero drop."""
    series = numeric_series(hours, "temperature").copy()
    series.index = pd.DatetimeIndex(hours.timestamp)
    good = series.dropna()
    drops = (series.shift(freq="24h") - series).dropna()
    return dict(minimum=good.min(), minimum_at=good.idxmin() if len(good) else None,
                maximum_at=good.idxmax() if len(good) else None,
                drop=max(0., float(drops.max())) if len(drops) else None,
                drop_at=drops.idxmax() if len(drops) and drops.max() > 0 else None, pairs=len(drops))


def forecast_figure(frame, *, apparent=True, precipitation_hours=12, probability=False, dark=False, context=None,
                    show_native=True, rain_frame=None):
    from html import escape
    t = tokens_for(dark)
    context = context or {}
    label = escape(str(context.get("city", {}).get("name", "")))
    source = escape(str(context.get("source", "Open-Meteo")))
    hover_context = f"{label} · {source}<br>有效时间 %{{x|%m/%d %H:%M}}（UTC+8）<br>"
    times = pd.to_datetime(frame["timestamp"])
    temp = numeric_series(frame, "temperature")
    prob = numeric_series(frame, "precipitation_probability").where(lambda s: s.between(0, 100))
    show_probability = probability and prob.notna().any()
    rows = 3 if show_probability else 2
    fig = make_subplots(rows=rows, cols=1, shared_xaxes=True,
                        row_heights=[.58, .25, .17] if show_probability else [.66, .34], vertical_spacing=.09)
    fig.add_trace(go.Scatter(x=times, y=temp, mode="lines", name="2 m 气温", connectgaps=False,
                            line=dict(color=t["temp"], width=2.4), hovertemplate=hover_context + "%{y:.1f} °C<extra>气温</extra>"), row=1, col=1)
    if apparent and numeric_series(frame, "apparent_temperature").notna().any():
        fig.add_trace(go.Scatter(x=times, y=numeric_series(frame, "apparent_temperature"), mode="lines",
                                name="体感温度", connectgaps=False, line=dict(color=t["wind"], width=1.8, dash="dash"),
                                hovertemplate=hover_context + "%{y:.1f} °C<extra>体感温度</extra>"), row=1, col=1)
    if temp.notna().any():
        for i, extrema_label, color in [(temp.idxmax(), "最高", t["temp"]), (temp.idxmin(), "最低", t["humid"])]:
            fig.add_trace(go.Scatter(x=[times.loc[i]], y=[temp.loc[i]], mode="markers+text",
                                    text=[f"{temp.loc[i]:z.1f}°C"],
                                    textposition="top center" if extrema_label == "最高" else "bottom center",
                                    cliponaxis=False, showlegend=False,
                                    marker=dict(size=8, color=color), textfont=dict(color=color, size=12),
                                    hovertemplate=hover_context + f"{extrema_label}气温 %{{y:.1f}} °C<extra></extra>"), row=1, col=1)
    if rain_frame is None:
        rain_frame = calendar_precipitation(frame, context.get("future_data")) if "future_data" in context else frame
    rain = chart_rain_windows(rain_frame, precipitation_hours)
    native = numeric_series(rain_frame, "precipitation_3h").where(lambda s: s >= 0)
    centers = rain["start"] + pd.Timedelta(hours=precipitation_hours / 2)
    custom = [[a.strftime("%m/%d %H:%M"), b.strftime("%m/%d %H:%M"), int(n)]
              for a, b, n in zip(rain["start"], rain["end"], rain["valid_hours"])]
    fig.add_trace(go.Bar(x=centers, y=rain["precipitation"], name=f"{precipitation_hours} 小时累计降水",
                        width=precipitation_hours * 3600000 * .72, marker_color=t["rain"], customdata=custom,
                        hovertemplate=f"{label} · {source}<br>" + "%{customdata[0]} 至 %{customdata[1]}（UTC+8）<br>%{y:.1f} mm<extra>累计降水</extra>"), row=2, col=1)
    if show_native and native.notna().any():
        ends = rain_frame.loc[native.notna(), "timestamp"]
        starts = ends - pd.Timedelta(hours=3)
        intervals = [[a.strftime("%m/%d %H:%M"), b.strftime("%m/%d %H:%M")] for a, b in zip(starts, ends)]
        fig.add_trace(go.Bar(x=starts + pd.Timedelta(minutes=90), y=native.dropna(), width=2.4 * 3600000,
                            marker_color="#128275", marker_pattern_shape="/", customdata=intervals,
                            name="原生 3 小时降水", hovertemplate=f"{label} · {source}<br>"
                            + "%{customdata[0]} 至 %{customdata[1]}（UTC+8）<br>%{y:.1f} mm<extra>原生 3 小时</extra>"),
                      row=2, col=1)
    if show_probability:
        fig.add_trace(go.Scatter(x=times, y=prob, name="降水概率（接口原值）", connectgaps=False,
                                line=dict(color=t["humid"], width=1.6, dash="dot"), hovertemplate="%{y:.0f}%<extra>降水概率</extra>"), row=3, col=1)
        fig.update_yaxes(title_text="概率 / %", range=[0, 100], row=3, col=1)
    fig.update_yaxes(title_text="气温 / °C", tickformat=".1f", hoverformat=".1f",
                     automargin=True, row=1, col=1)
    # Keep the default scale wide enough for distinct tenths on very dry days.
    fig.update_yaxes(title_text="降水 / mm", rangemode="tozero", tickformat=".1f", hoverformat=".1f",
                     autorangeoptions=dict(include=0.5), automargin=True, row=2, col=1)
    fig.update_xaxes(tickformat="%m/%d\n%H:%M", showgrid=True, matches="x", row=rows, col=1,
                     title_text="有效时间 · 北京时间（UTC+8）")
    fig.update_layout(height=430 if show_probability else 310,
                      margin=dict(l=38, r=18, t=35, b=34), hovermode="x unified", hoversubplots="axis",
                      legend=dict(orientation="h", x=0, y=1.15, font=dict(size=12)),
                      uirevision=f"{times.min()}|{times.max()}|{frame.get('station_id', pd.Series([''])) .iloc[0]}")
    apply_theme(fig, dark)
    return fig
