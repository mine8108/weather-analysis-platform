"""
可视化模块：时间序列图、风向玫瑰图、散点矩阵、综合看板、多站点对比
"""

from html import escape

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import plotly.express as px
from plotly.subplots import make_subplots
from config import (
    WIND_DIRECTIONS, LIMIT_STANDARD_LABEL,
    get_beaufort_level, get_wind_direction_name, get_dominant_wind_direction,
    safe_chart, FIELD_LABELS,
)
from modules.observation_validity import level_columns, pressure_level_mask
from modules.design_tokens import color_value, css_var, token_value


_MAX_PLOT_POINTS = 3000
MAX_GROUPS = 30


def observation_groups(df, limit=MAX_GROUPS):
    """同站同层才属于同一序列。超限时由调用方要求缩小范围，不能截掉后面的站。"""
    if df is None or df.empty:
        return []
    levels = level_columns(df)
    keys = (["station_id"] if "station_id" in df else []) + levels
    if not keys:
        return [("单站", df)]
    grouped = df.groupby(keys, dropna=False, observed=True, sort=True)
    if grouped.ngroups > limit:
        return []
    result = []
    for _, group in grouped:
        first = group.iloc[0]
        station = first.get("station_id", "单站")
        label = "缺失站号" if pd.isna(station) else str(station)
        if levels:
            tags = []
            for col in levels:
                value = first[col]
                if pd.isna(value) or str(value).strip().lower() in ("", "sfc", "surface", "地面"):
                    continue
                unit = "Pa" if col.lower() in ("pressure_level_pa", "isobaricinpa") else "hPa"
                try:
                    tags.append(f"{float(value):g} {unit}")
                except (ValueError, TypeError):
                    tags.append(str(value))
            if tags:
                label += " · " + "/".join(tags)
            elif not pressure_level_mask(group.head(1)).iloc[0]:
                label += " · 地面"
        result.append((label, group))
    return result


def _ordered(group):
    """有时间的序列只在有效时刻上绘图，整组没有时间则沿原行号展示。"""
    if "timestamp" not in group or not group.timestamp.notna().any():
        return group
    return group.loc[group.timestamp.notna()].sort_values("timestamp", kind="stable")


def _time_groups(df):
    # Never mix positional indices and datetimes on the same Plotly axis.
    if "timestamp" in df and df.timestamp.notna().any():
        df = df.loc[df.timestamp.notna()]
    return observation_groups(df)


def _safe_xaxis(df):
    if "timestamp" in df and df.timestamp.notna().any():
        return df["timestamp"]
    return df.index


def _axis_label(df):
    return "时间" if "timestamp" in df and df.timestamp.notna().any() else "原始行号"


def _group_color(idx, default):
    palette = px.colors.qualitative.Plotly
    return default if idx is None else palette[idx % len(palette)]


def _point_budgets(groups):
    """短序列保留全部记录，剩余显示点由长序列均分。"""
    lengths = [len(group) for _, group in groups]
    remaining = _MAX_PLOT_POINTS
    for n, i in enumerate(sorted(range(len(groups)), key=lengths.__getitem__)):
        lengths[i] = min(lengths[i], remaining // (len(groups) - n))
        remaining -= lengths[i]
    return lengths


def _downsample(df, max_points=_MAX_PLOT_POINTS, fields=None):
    """在单条序列上分配显示点，保留两端、要素极值和缺测断点后均匀补足。"""
    if df is None or len(df) <= max_points:
        return df
    if max_points < 2:
        return df.iloc[:max(0, max_points)]
    if fields is None:
        fields = df.select_dtypes(include="number").columns
    selected = {0, len(df) - 1}
    gaps = set()
    for field in fields:
        values = df[field]
        valid = values.notna().to_numpy()
        if not valid.any():
            continue
        first, last = np.flatnonzero(valid)[[0, -1]]
        for pos in (values.argmin(), values.argmax(), first, last):
            if len(selected) < max_points:
                selected.add(int(pos))
        if not valid.all():
            gaps.update(np.flatnonzero(~valid & np.r_[True, valid[:-1]]))
    # Preserve a missing point between two valid ranges whenever the budget allows.
    for positions in (np.array(sorted(gaps)), np.arange(len(df))):
        left = max_points - len(selected)
        if left <= 0:
            break
        if not len(positions):
            continue
        choices = np.setdiff1d(positions, list(selected), assume_unique=True)
        if len(choices) > left:
            choices = choices[((np.arange(left) + .5) * len(choices) / left).astype(int)]
        selected.update(choices)
    return df.iloc[sorted(selected)]


def _time_series(group, fields, budget, rolling_window=None):
    """滑动均值基于完整组内记录，抽稀只影响图形。"""
    display = _ordered(group)[(["timestamp"] if "timestamp" in group else []) + list(fields)]
    if rolling_window and rolling_window > 1 and len(display) >= rolling_window:
        source = display[fields[0]]
        minimum = max(1, (rolling_window + 1) // 2)
        rolled = source.rolling(rolling_window, min_periods=minimum).mean().where(source.notna())
        display = display.assign(_rolling=rolled)
        fields = [*fields, "_rolling"]
    return _downsample(display, budget, fields=fields)


def time_series_chart(df, field, title, color, y_label, unit="", rolling_window=None):
    if field not in df or not df[field].notna().any():
        return None
    groups = _time_groups(df)
    if not groups:
        return None
    fig = go.Figure()
    budgets = _point_budgets(groups)
    for i, (name, group) in enumerate(groups):
        if not group[field].notna().any():
            continue
        multi = len(groups) > 1
        prefix = escape(name) + " · " if multi else ""
        series_color = _group_color(i if multi else None, color)
        sampled = _time_series(group, [field], budgets[i], rolling_window)
        x = _safe_xaxis(sampled)
        fig.add_trace(go.Scatter(
            x=x, y=sampled[field], mode="lines+markers",
            name=prefix + title, legendgroup=str(i),
            line=dict(color=series_color, width=2), marker=dict(size=4),
            hovertemplate=f"%{{x}}<br>%{{fullData.name}}: %{{y:.1f}}{unit}<extra></extra>",
        ))
        if "_rolling" in sampled:
            fig.add_trace(go.Scatter(
                x=x, y=sampled["_rolling"], mode="lines", legendgroup=str(i),
                name=prefix + f"{rolling_window}期滑动均线",
                line=dict(color=series_color, width=2, dash="dash"),
                hovertemplate=f"%{{fullData.name}}: %{{y:.1f}}{unit}<extra></extra>",
            ))
    fig.update_layout(
        title=title, xaxis_title=_axis_label(df),
        yaxis_title=f"{y_label}{f' ({unit})' if unit else ''}",
        hovermode="x unified", height=350, legend=dict(orientation="h", y=-.24),
        margin=dict(l=40, r=20, t=40, b=40),
    )
    return fig


def wind_rose_chart(df):
    """风向风速玫瑰图（Plotly 极坐标）"""
    if "wind_speed" not in df.columns or "wind_direction" not in df.columns:
        return None

    wind = df[["wind_direction", "wind_speed"]].apply(pd.to_numeric, errors="coerce")
    wind = wind[wind.wind_direction.between(0, 360) & wind.wind_speed.ge(0)]
    if wind.empty:
        return None
    # North is centered at 0°, consistent with get_wind_direction_name.
    n_sectors = 16
    sector_width = 360 / n_sectors
    sectors = ((wind.wind_direction + sector_width / 2) // sector_width).astype(int) % n_sectors
    speed_labels = ["静风", "软风", "轻风", "微风", "和风", "清风", "强风", "劲风", "大风及以上"]
    levels = pd.cut(wind.wind_speed, [0, .3, 1.6, 3.4, 5.5, 8, 10.8, 13.9, 17.2, float("inf")],
                    right=False, labels=False)
    counts = pd.crosstab(levels, sectors).reindex(index=range(len(speed_labels)),
                                                  columns=range(n_sectors), fill_value=0)

    # 蒲福风级配色带改走共享 token：改造前这里是「暗色换成 #475569、其余 8 档
    # 亮暗共用」的写法，#dceef5 / #b0c4de 这类极浅色在深底上几乎不可见，
    # 而且与 nwp_forecast 的风玫瑰用了另一套 8 色（两处同图不同色）。
    # 这里必须取**具体色值**而非 var()：Plotly 画的是 SVG，不解析 CSS 自定义属性。
    colors = [token_value(f"beaufort-{i}") for i in range(1, 10)]

    fig = go.Figure()
    for j, label in enumerate(speed_labels):
        fig.add_trace(go.Barpolar(
            r=counts.iloc[j].tolist(),
            theta=[i * sector_width for i in range(n_sectors)],
            name=label,
            marker_color=colors[j],
            opacity=0.85,
            hovertemplate="%{theta}°<br>频次: %{r}<extra>%{fullData.name}</extra>",
        ))

    fig.update_layout(
        title="风向风速玫瑰图",
        polar=dict(
            radialaxis=dict(showticklabels=True, ticks=""),
            angularaxis=dict(
                direction="clockwise",
                rotation=90,
                tickmode="array",
                tickvals=[i * sector_width for i in range(n_sectors)],
                ticktext=WIND_DIRECTIONS,
            ),
            # 原来是 rgba(0,0,0,0.03)，在深色页面上会渲染成一块比页面更亮的灰，
            # 与卡片底色割裂；改为透明，由卡片自身底色承担
            bgcolor="rgba(0,0,0,0)",
        ),
        legend=dict(title="风速等级", y=0.5),
        height=500,
        margin=dict(l=20, r=20, t=40, b=20),
    )
    return fig


def dashboard_view(df):
    """综合看板分站分层绘制。气压与海平面气压保持为两条独立序列。"""
    groups = _time_groups(df)
    if not groups:
        return None
    specs = {
        "temperature": ("气温", "temp_color", 1, 1),
        "pressure": ("气压", "pres_color", 1, 2),
        "sea_level_pressure": ("海平面气压", "purple", 1, 2),
        "humidity": ("湿度", "humid_color", 2, 1),
        "wind_speed": ("风速", "wind_color", 2, 2),
    }
    available = [key for key in specs if key in df and df[key].notna().any()]
    if not available:
        return None
    both = {"pressure", "sea_level_pressure"} <= set(available)
    pressure_title = "海平面气压 (hPa)" if "sea_level_pressure" in available else "气压 (hPa)"
    if both:
        pressure_title = "气压与海平面气压 (hPa)"
    fig = make_subplots(
        rows=2, cols=2,
        subplot_titles=("气温 (℃)", pressure_title, "相对湿度 (%)", "风速 (m/s)"),
        vertical_spacing=0.18, horizontal_spacing=0.14,
    )
    multi = len(groups) > 1
    budgets = _point_budgets(groups)
    for i, (name, group) in enumerate(groups):
        visible = [key for key in available if group[key].notna().any()]
        if not visible:
            continue
        sampled = _time_series(group, visible, budgets[i], 5 if "temperature" in visible else None)
        x = _safe_xaxis(sampled)
        prefix = escape(name) + " · " if multi else ""
        for j, key in enumerate(visible):
            title, token, row, col = specs[key]
            color = _group_color(i if multi else None, color_value(token))
            common = dict(x=x, y=sampled[key], name=prefix + title, legendgroup=str(i),
                          showlegend=(multi and j == 0) or (not multi and both and col == 2 and row == 1),
                          hovertemplate="%{fullData.name}: %{y:.1f}<extra></extra>")
            if key == "wind_speed":
                trace = go.Bar(**common, marker_color=color, opacity=.78)
            else:
                dash = "dot" if key == "sea_level_pressure" and both else "solid"
                trace = go.Scatter(**common, mode="lines+markers", marker=dict(size=3),
                                   line=dict(color=color, width=2, dash=dash))
            fig.add_trace(trace, row=row, col=col)
            if key == "temperature" and "_rolling" in sampled:
                fig.add_trace(go.Scatter(
                    x=x, y=sampled["_rolling"], mode="lines", legendgroup=str(i),
                    line=dict(color=color, width=1.5, dash="dash"),
                    name=prefix + "5 个样本滑动均温", showlegend=False,
                ), row=1, col=1)
    fig.update_layout(
        title="气象要素综合看板", height=600 if multi or both else 540,
        showlegend=multi or both, legend=dict(orientation="h", y=-.19), barmode="group",
        hovermode="x unified", margin=dict(l=40, r=20, t=55, b=45), title_y=0.98,
    )
    fig.update_xaxes(tickangle=-45, nticks=8)
    fig.update_xaxes(title_text=_axis_label(df), row=2, col=1)
    fig.update_xaxes(title_text=_axis_label(df), row=2, col=2)
    return fig


def scatter_matrix(df):
    """散点矩阵分析要素间关系"""
    plot_fields = ["temperature", "pressure", "sea_level_pressure", "humidity", "wind_speed",
                  "so2", "nox", "no2", "pm25", "pm10"]
    available = [f for f in plot_fields if f in df.columns and not df[f].dropna().empty]
    # 修复 R-28：散点矩阵是 O(n²) 子图，变量数与点数都要设上限
    available = available[:6]
    sub = _downsample(df, 1500, fields=available)

    if len(available) < 2:
        return None

    labels = {
        "temperature": "气温 (℃)",
        "pressure": "气压 (hPa)",
        "sea_level_pressure": "海平面气压 (hPa)",
        "humidity": "相对湿度 (%)",
        "wind_speed": "风速 (m/s)",
        "so2": "SO₂ (μg/m³)",
        "nox": "NOx (μg/m³)",
        "no2": "NO₂ (μg/m³)",
        "pm25": "PM2.5 (μg/m³)",
        "pm10": "PM10 (μg/m³)",
    }

    n = len(available)
    fig = make_subplots(
        rows=n, cols=n,
        subplot_titles=[labels.get(f, f) for f in available],
        vertical_spacing=0.03,
        horizontal_spacing=0.03,
    )

    for i, fi in enumerate(available):
        for j, fj in enumerate(available):
            if i != j:
                fig.add_trace(
                    go.Scatter(
                        x=sub[fj], y=sub[fi],
                        mode="markers",
                        marker=dict(size=4, opacity=0.5, color=color_value("primary")),
                        showlegend=False,
                        hovertemplate=f"{labels.get(fj, fj)}: %{{x:.1f}}<br>{labels.get(fi, fi)}: %{{y:.1f}}<extra></extra>",
                    ),
                    row=i + 1, col=j + 1,
                )
            else:
                # 对角线：直方图
                fig.add_trace(
                    go.Histogram(
                        x=sub[fi],
                        marker_color=color_value("primary"),
                        showlegend=False,
                        nbinsx=20,
                    ),
                    row=i + 1, col=j + 1,
                )

    # 设置轴标签
    for i, f in enumerate(available):
        fig.update_xaxes(title_text=labels.get(f, f), row=n, col=i + 1)
        fig.update_yaxes(title_text=labels.get(f, f), row=i + 1, col=1)

    fig.update_layout(
        title="要素间散点矩阵",
        height=min(250 * n, 1400),  # 修复 R-28：变量多时不再无限增高
        margin=dict(l=60, r=20, t=60, b=60),
    )
    return fig


def multi_station_comparison(df):
    """多站点对比分析（增强版：站点筛选 + 统计摘要表）"""
    import streamlit as st
    from modules.ui.table import render_table
    if "station_id" not in df.columns or df["station_id"].nunique() < 2:
        return None

    stations = sorted(df["station_id"].dropna().unique())
    st.write(f"### [标签] 多站点对比 (共 {len(stations)} 个站点)")

    # 站点选择面板
    if "multi_station_selected" not in st.session_state:
        st.session_state["multi_station_selected"] = list(stations)

    with st.expander("站点管理", expanded=False):
        c1, c2, c3 = st.columns(3)
        with c1:
            if st.button("✓ 全选", use_container_width=True, key="ms_all"):
                st.session_state["multi_station_selected"] = list(stations)
                st.rerun()
        with c2:
            if st.button("✗ 取消", use_container_width=True, key="ms_none"):
                st.session_state["multi_station_selected"] = []
                st.rerun()
        with c3:
            if st.button("↻ 反选", use_container_width=True, key="ms_invert"):
                sel = set(st.session_state["multi_station_selected"])
                st.session_state["multi_station_selected"] = [s for s in stations if s not in sel]
                st.rerun()
        st.session_state["multi_station_selected"] = st.multiselect(
            "选择站点", stations,
            default=st.session_state["multi_station_selected"],
            key="ms_select"
        )

    selected = st.session_state["multi_station_selected"]
    if len(selected) < 2:
        st.info("请至少选择 2 个站点进行对比")
        return None

    # 选择对比要素
    compare_fields = ["temperature", "pressure", "sea_level_pressure", "humidity", "wind_speed", "visibility"]
    available = [f for f in compare_fields if f in df.columns]
    if not available:
        return None

    field = st.selectbox("选择对比要素", available, key="multi_station_field")

    fig, stats_rows = station_summary(df, selected, field)
    if fig is None:
        st.info(f"请选择不超过 {MAX_GROUPS} 组站点和层次。")
        return None
    safe_chart(fig, "多站点对比", use_container_width=True, key="multi_station_chart")
    st.write("**站点统计摘要**")
    if stats_rows:
        render_table(pd.DataFrame(stats_rows), hide_index=True, key="viz_station_table_page")
    return fig


def station_summary(df, selected, field):
    chosen = df if selected is None else df.loc[df["station_id"].isin(selected)]
    groups = observation_groups(chosen)
    if not groups:
        return None, []
    fig = go.Figure()
    stats_rows = []
    budgets = _point_budgets(groups)
    timed = "timestamp" in chosen and chosen.timestamp.notna().any()
    for idx, (station, group) in enumerate(groups):
        values = group[field].dropna()
        if values.empty:
            continue
        stats_rows.append({
            "站点": station, "均值": f"{values.mean():.1f}",
            "最大": f"{values.max():.1f}", "最小": f"{values.min():.1f}",
            "记录数": len(values),
        })
        if timed and not group.timestamp.notna().any():
            continue
        sampled = _time_series(group, [field], budgets[idx])
        fig.add_trace(go.Scatter(
            x=_safe_xaxis(sampled), y=sampled[field],
            mode="lines+markers", name=escape(station),
            line=dict(color=_group_color(idx, None), width=2), marker=dict(size=3),
        ))

    label = FIELD_LABELS.get(field, field)
    fig.update_layout(
        title=f"分站与分层对比 · {label}",
        xaxis_title=_axis_label(chosen), yaxis_title=label,
        hovermode="x unified", height=420,
        margin=dict(l=40, r=20, t=40, b=40),
        legend=dict(orientation="h", y=-.25, x=0),
    )
    return fig, stats_rows


def distribution_histogram(df, selected=None):
    """要素分布直方图（默认含降水量），支持多选要素叠加对比"""
    fields = ["precipitation", "temperature", "humidity", "wind_speed",
              "pressure", "sea_level_pressure", "visibility", "cloud_cover",
              "so2", "nox", "no2", "tsp", "pm25", "pm10"]
    available = [f for f in fields if f in df.columns and not df[f].dropna().empty]
    if not available:
        return None

    labels = {
        "precipitation": "降水量 (mm)",
        "temperature": "气温 (℃)",
        "humidity": "相对湿度 (%)",
        "wind_speed": "风速 (m/s)",
        "pressure": "气压 (hPa)",
        "sea_level_pressure": "海平面气压 (hPa)",
        "visibility": "能见度 (km)",
        "cloud_cover": "总云量",
        "so2": "SO₂ (μg/m³)",
        "nox": "NOx (μg/m³)",
        "no2": "NO₂ (μg/m³)",
        "tsp": "TSP (μg/m³)",
        "pm25": "PM2.5 (μg/m³)",
        "pm10": "PM10 (μg/m³)",
    }
    colors = {
        "precipitation": color_value("rain_color"),
        "temperature": color_value("temp_color"),
        "humidity": color_value("humid_color"),
        "wind_speed": color_value("wind_color"),
        "pressure": color_value("pres_color"),
        "sea_level_pressure": color_value("purple"),
        "visibility": color_value("vis_color"),
        "cloud_cover": color_value("purple"),
        "so2": color_value("so2_color"),
        "nox": color_value("nox_color"),
        "no2": color_value("nox_color"),
        "tsp": color_value("tsp_color"),
        "pm25": color_value("pm25_color"),
        "pm10": color_value("pm10_color"),
    }

    if selected is None:
        import streamlit as st
        default = ["precipitation"] if "precipitation" in available else [available[0]]
        selected = st.multiselect(
            "选择要素（可多选，叠加对比）",
            available,
            default=default,
            format_func=lambda f: labels.get(f, f),
            key="hist_fields",
        )
    if not selected:
        return None

    groups = observation_groups(df)
    if not groups:
        return None
    fig = go.Figure()
    for i, (name, group) in enumerate(groups):
        prefix = escape(name) + " · " if len(groups) > 1 else ""
        for j, f in enumerate(selected):
            values = group[f].dropna()
            if values.empty:
                continue
            fig.add_trace(go.Histogram(
                x=values, name=prefix + labels.get(f, f),
                opacity=0.6, nbinsx=30,
                marker_color=_group_color(i * len(selected) + j if len(groups) > 1 else None, colors[f]),
                hovertemplate="%{fullData.name}: %{x:.2f}<br>频次 %{y}<extra></extra>",
            ))

    fig.update_layout(
        barmode="overlay",
        title="要素分布直方图",
        xaxis_title="数值",
        yaxis_title="频次",
        height=420,
        margin=dict(l=40, r=20, t=40, b=40),
        legend=dict(orientation="h", y=-.25, x=0),
    )
    return fig


def precipitation_timeline(df, axes=None):
    """时序双要素对比：自由选择两个要素，图表类型自动适配，支持双y轴"""
    if "timestamp" not in df.columns:
        return None

    # ---- 要素配置 ----
    field_config = {
        "precipitation": ("降水量 (mm)", color_value("rain_color"), "mm", "bar", "sum"),
        "temperature":   ("气温 (℃)",    color_value("temp_color"), "℃",  "line", "mean"),
        "pressure":      ("气压 (hPa)",  color_value("pres_color"), "hPa", "line", "mean"),
        "sea_level_pressure": ("海平面气压 (hPa)", color_value("purple"), "hPa", "line", "mean"),
        "humidity":      ("相对湿度 (%)", color_value("humid_color"), "%",  "line", "mean"),
        "wind_speed":    ("风速 (m/s)",  color_value("wind_color"), "m/s", "bar", "mean"),
        "visibility":    ("能见度 (km)", color_value("vis_color"),   "km",  "line", "mean"),
        "cloud_cover":   ("总云量",      color_value("purple"),     "",    "line", "mean"),
        "so2":           ("SO₂ (μg/m³)", color_value("so2_color"),  "μg/m³", "line", "mean"),
        "no2":           ("NO₂ (μg/m³)", color_value("nox_color"), "μg/m³", "line", "mean"),
        "nox":           ("NOx (μg/m³)", color_value("nox_color"),  "μg/m³", "line", "mean"),
        "tsp":           ("TSP (μg/m³)", color_value("tsp_color"),  "μg/m³", "line", "mean"),
        "pm25":          ("PM2.5 (μg/m³)", color_value("pm25_color"), "μg/m³", "line", "mean"),
        "pm10":          ("PM10 (μg/m³)", color_value("pm10_color"), "μg/m³", "line", "mean"),
    }

    available_fields = [f for f in field_config if f in df.columns and not df[f].dropna().empty]
    if not available_fields:
        return None

    # 构建选择列表
    field_options = {"无（单轴显示）": None}
    for f in available_fields:
        name = field_config[f][0]
        field_options[name] = f

    # ---- 聚合 ----
    agg_map = {"原始（不聚合）": None, "3小时": "3h", "6小时": "6h", "12小时": "12h", "日累积": "1D"}

    if axes is not None:
        left_field, right_field, agg_freq = axes
        agg_sel = next(k for k, v in agg_map.items() if v == agg_freq)
    else:
        import streamlit as st
        c1, c2, c3 = st.columns(3)
        with c1:
            agg_sel = st.selectbox("时间聚合", list(agg_map.keys()), index=0, key="dual_agg")
        with c2:
            left_sel = st.selectbox("左轴要素", list(field_options.keys()),
                                    index=0 if "降水量" in field_options else 0, key="dual_left")
        with c3:
            right_sel = st.selectbox("右轴要素", list(field_options.keys()),
                                     index=list(field_options.keys()).index("降水量 (mm)") if "降水量 (mm)" in field_options else 0,
                                     key="dual_right")

        agg_freq = agg_map[agg_sel]
        left_field = field_options[left_sel]
        right_field = field_options[right_sel]

        if left_field is None and right_field is None:
            st.info("请至少选择一个要素")
            return None

    active = [field for field in (left_field, right_field) if field]
    if not active or len(set(active)) != len(active):
        if axes is None:
            st.warning("请选择至少一个要素，左右轴不能重复。")
        return None
    groups = observation_groups(df)
    if not groups:
        return None
    use_dual = len(active) == 2
    fig = make_subplots(specs=[[{"secondary_y": True}]]) if use_dual else go.Figure()
    multi = len(groups) > 1
    series = []
    for name, group in groups:
        clean = group.dropna(subset=["timestamp"]).sort_values("timestamp", kind="stable")
        if agg_freq:
            # Do not add rain belonging to ambiguous timestamps or unidentified stations.
            if "station_id" in clean and clean.station_id.isna().any():
                continue
            clean = clean.loc[~clean.timestamp.duplicated(keep=False)]
        if clean.empty:
            continue
        dff = clean[["timestamp", *active]]
        if agg_freq:
            windows = dff.set_index("timestamp").resample(agg_freq)
            # sum(min_count=1) preserves the distinction between no rain and no data.
            columns = {field: (windows[field].sum(min_count=1) if field_config[field][4] == "sum"
                               else windows[field].mean()) for field in active}
            dff = pd.DataFrame(columns).reset_index()
        series.append((name, dff))
    budgets = _point_budgets(series)
    for i, (name, dff) in enumerate(series):
        sampled = _downsample(dff, budgets[i], fields=active)
        for j, field in enumerate(active):
            if not sampled[field].notna().any():
                continue
            label, default, unit, kind, _ = field_config[field]
            prefix = escape(name) + " · " if multi else ""
            color = _group_color(i if multi else None, default)
            _add_dual_trace(fig, sampled, field, prefix + label, color, unit, kind,
                            bool(j) if use_dual else None, dashed=multi and j > 0)
    if not fig.data:
        return None
    if use_dual:
        l_name = field_config[left_field][0]
        r_name, r_color = field_config[right_field][:2]
        fig.update_yaxes(title_text=l_name, secondary_y=False, gridcolor=token_value("chart-grid"))
        fig.update_yaxes(title_text=r_name, secondary_y=True,
                         title_font_color=None if multi else r_color, tickfont_color=None if multi else r_color)
        title = f"{l_name} + {r_name}（双轴）{agg_sel}"
    else:
        a_name = field_config[active[0]][0]
        fig.update_yaxes(title_text=a_name, gridcolor=token_value("chart-grid"))
        title = f"{a_name} 时序{agg_sel}"

    fig.update_layout(
        title=dict(text=title, x=0.5, xanchor="center", y=0.97, yanchor="top", font=dict(size=14)),
        xaxis_title="时间",
        height=460,
        barmode="group",
        margin=dict(l=50, r=50, t=50, b=80),
        hovermode="x unified",
        legend=dict(orientation="h", yanchor="top", y=-0.22, xanchor="center", x=0.5),
    )
    fig.update_xaxes(tickangle=-45, nticks=12)

    return fig


def _add_dual_trace(fig, dff, field, name, color, unit, chart_type, secondary_y=None, *, dashed=False):
    """添加双要素 trace：bar 或 line，自动选择合适的图表类型
    secondary_y: 仅在 make_subplots 双轴图时传入 True/False，单轴图不传
    """
    x_data = dff["timestamp"]
    y_data = dff[field]

    if chart_type == "bar":
        trace = go.Bar(x=x_data, y=y_data, name=name,
                       marker_color=color, opacity=0.75, offsetgroup=name,
                       marker_pattern_shape="/" if dashed else "",
                       hovertemplate=f"%{{fullData.name}}: %{{y:.1f}} {unit}<extra></extra>")
    else:
        trace = go.Scatter(x=x_data, y=y_data, mode="lines+markers",
                           name=name,
                           line=dict(color=color, width=2, dash="dash" if dashed else "solid"), marker=dict(size=3),
                           hovertemplate=f"%{{fullData.name}}: %{{y:.1f}} {unit}<extra></extra>")

    if secondary_y is not None:
        fig.add_trace(trace, secondary_y=secondary_y)
    else:
        fig.add_trace(trace)


def _render_pollution_panel(df):
    """空气质量专用可视化面板"""
    import streamlit as st
    from modules.ui.table import render_table
    st.write("### [大气] 空气质量分析")
    st.caption(POLLUTION_NOTE)
    fig, rows = pollution_summary(df)
    if fig is None:
        st.info("需要 PM2.5、PM10、SO₂、NO₂ 或 NOx 浓度数据。多站资料请先选择站点。")
        return
    safe_chart(fig, "污染物浓度时序", key="viz_pollution_ts")
    st.write("**污染物统计摘要**")
    render_table(pd.DataFrame(rows), hide_index=True, key="viz_pollution_table_page")


POLLUTION_NOTE = (
    f"曲线为各时次浓度。表格按站点和北京时间自然日对照 {LIMIT_STANDARD_LABEL}，2031 年起切换限值。"
    "各项每天至少需要 20 个有效整点小时均值，同一时次的冲突值不计。合成时间、缺失站号、气压层和 "
    "2026-03-01 之前的资料仅作描述。无站号列时按单站处理。NO₂ 和 NOx 分别统计。仅供筛查，不能替代正式评价。"
)


def _pollution_daily(series, times, field):
    """Group one pollutant at one surface site. Never treat duplicate rows as more hours."""
    from config import AIR_DAILY_LIMITS, AIR_DAILY_MIN_HOURS

    if times is None:
        return 0, 0, "—", "仅作描述"
    usable = times.notna() & times.eq(times.dt.floor("h")) & series.notna()
    hourly = series.loc[usable].groupby(times.loc[usable]).agg(["min", "max"])
    unique = hourly.loc[hourly["min"].eq(hourly["max"]), "min"]
    daily = unique.groupby(unique.index.normalize()).agg(["count", "mean"])
    daily = daily.loc[daily["count"] >= AIR_DAILY_MIN_HOURS]
    limits = pd.Series(index=daily.index, dtype="float64")
    for start, table in AIR_DAILY_LIMITS:
        limits.loc[limits.index >= pd.Timestamp(start)] = table[field]
    limits = limits.dropna()
    if limits.empty:
        return 0, 0, "—", "没有可评日期"
    # HJ 663—2026 §6.3.3、表 3。以修约至整数的日均浓度对照限值。
    assessed = daily.loc[limits.index, "mean"].round(0)
    count = int(assessed.gt(limits).sum())
    used = " → ".join(f"{v:g}" for v in limits.unique())
    return len(assessed), count, used, "有日均超限" if count else "已评日均未超限"


def pollution_summary(df):
    from html import escape
    from modules.dataset import time_note
    from modules.nwp.time_window import beijing_times
    from modules.observation_validity import analysis_frame, level_columns, pressure_level_mask

    pollutants = {
        "pm25": ("PM2.5", color_value("pm25_color")),
        "pm10": ("PM10", color_value("pm10_color")),
        "so2": ("SO₂", color_value("so2_color")),
        "no2": ("NO₂", color_value("nox_color")),
        "nox": ("NOx", color_value("nox_color")),
    }
    df = analysis_frame(df).reset_index(drop=True)
    available = [(k, v) for k, v in pollutants.items() if k in df and df[k].notna().any()]
    if not available:
        return None, []
    keys = (["station_id"] if "station_id" in df else []) + level_columns(df)
    grouped = df.groupby(keys, dropna=False, sort=False, observed=True) if keys else [((), df)]
    if len(grouped) > 30:
        return None, []

    fig = make_subplots(rows=len(available), cols=1,
                        subplot_titles=[f"{v[0]} (μg/m³)" for _, v in available], vertical_spacing=.08)
    rows = []
    real_time = "timestamp" in df and not time_note(df)
    upper = pressure_level_mask(df)
    if real_time:
        df["timestamp"] = beijing_times(df["timestamp"])
    for n, (_, group) in enumerate(grouped):
        station = group["station_id"].iloc[0] if "station_id" in group else "单站"
        missing = pd.isna(station) or not str(station).strip()
        name = "缺失站号" if missing else str(station)
        if upper.loc[group.index].any():
            name += " · 气压层 " + "/".join(str(group[k].iloc[0]) for k in level_columns(df))
        can_assess = real_time and not missing and not upper.loc[group.index].any()
        if "timestamp" in group:
            group = group.sort_values("timestamp", kind="stable")
        times = group["timestamp"] if can_assess else None
        for i, (field, (label, color)) in enumerate(available, 1):
            vals = group[field].dropna()
            if vals.empty:
                continue
            days, over, limits, status = _pollution_daily(group[field], times, field)
            rows.append({"站点": name, "污染物": label, "样本均值 (μg/m³)": f"{vals.mean():.1f}",
                         "峰值 (μg/m³)": f"{vals.max():.1f}", "日均限值 (μg/m³)": limits,
                         "已评天数": days, "超限天数": over if days else "—",
                         "超限率": f"{over / days:.1%}" if days else "—", "日均筛查": status})
            sampled = _downsample(group, max_points=max(2, _MAX_PLOT_POINTS // len(grouped)))
            if len(sampled) < len(group):
                keep = sampled.index.union([vals.idxmin(), vals.idxmax()], sort=False)
                sampled = group.loc[group.index.isin(keep)]
            identifier = escape(name)
            fig.add_trace(go.Scatter(
                x=_safe_xaxis(sampled), y=sampled[field], mode="lines" if len(sampled) > 1 else "markers",
                line=dict(color=color if len(grouped) == 1 else px.colors.qualitative.Plotly[n % 10], width=2),
                name=f"{identifier} · {label}", hovertemplate=f"{label} %{{y:.1f}} μg/m³"),
                row=i, col=1)
    fig.update_layout(title=dict(text="分站污染物浓度时序", font=dict(size=14), x=0),
                      height=220 * len(available) + 80, showlegend=len(grouped) > 1,
                      hovermode="x unified", margin=dict(l=40, r=20, t=40, b=40),
                      plot_bgcolor="rgba(0,0,0,0)", paper_bgcolor="rgba(0,0,0,0)")
    grid_c = token_value("chart-grid")
    fig.update_xaxes(gridcolor=grid_c, zeroline=False)
    fig.update_yaxes(gridcolor=grid_c, zeroline=False)
    return fig, rows


def _get_corr_matrix(df):
    """提取数值字段计算相关系数矩阵"""
    num_fields = [
        "temperature", "pressure", "sea_level_pressure", "humidity", "wind_speed", "visibility",
        "precipitation", "cloud_cover", "so2", "nox", "no2", "pm25", "pm10"
    ]
    available = [f for f in num_fields if f in df.columns and not df[f].dropna().empty]
    if len(available) < 2:
        return None
    return df[available].corr()


_CORR_LABELS = {
    "temperature": "气温", "pressure": "气压", "sea_level_pressure": "海平面气压", "humidity": "湿度",
    "wind_speed": "风速", "visibility": "能见度", "precipitation": "降水",
    "cloud_cover": "云量", "so2": "SO₂", "nox": "NOx", "no2": "NO₂", "pm25": "PM2.5", "pm10": "PM10",
}


def correlation_heatmap(df):
    """全要素 Pearson 相关性热力图"""
    corr = _get_corr_matrix(df)
    if corr is None:
        return None

    fields = list(corr.columns)
    display_labels = [_CORR_LABELS.get(f, f) for f in fields]

    fig = go.Figure(data=go.Heatmap(
        z=corr.values,
        x=display_labels,
        y=display_labels,
        colorscale="RdBu_r",
        zmid=0,
        text=[[f"{v:.2f}" if pd.notna(v) else "—" for v in row] for row in corr.values],
        texttemplate="%{text}",
        textfont={"size": 11},
        hoverongaps=False,
        colorbar=dict(title="Pearson r"),
    ))

    fig.update_layout(
        title=dict(text="要素相关性矩阵 | 红=正相关 蓝=负相关", font=dict(size=14), x=0.5, xanchor="center"),
        height=480,
        margin=dict(l=80, r=20, t=80, b=20),
        xaxis=dict(side="top"),
    )
    return fig


def _render_correlation_analysis(corr, labels_map):
    """在热力图下方直接显示相关性解读"""

    import streamlit as st
    st.markdown("**相关性分析解读**")
    st.caption("按 |r| 降序排列，截取前 8 组")
    for line in correlation_notes(corr, labels_map):
        st.caption(line)


def correlation_notes(corr, labels_map=_CORR_LABELS):
    # 提取所有配对并排序（去重、排对角线，过滤NaN）
    pairs = []
    fields = list(corr.columns)
    for i in range(len(fields)):
        for j in range(i + 1, len(fields)):
            a, b = fields[i], fields[j]
            r = corr.loc[a, b]
            if r == r:  # NaN != NaN, so this filters NaN
                pairs.append((a, b, float(r)))
    pairs.sort(key=lambda x: abs(x[2]), reverse=True)

    # 分级
    label = lambda f: labels_map.get(f, f)

    lines = []
    shown = 0
    for a, b, r in pairs:
        if shown >= 8:
            break
        direction = "正相关" if r > 0 else "负相关"
        grade = "强" if abs(r) >= 0.7 else ("中等" if abs(r) >= 0.3 else "弱")
        icon = "🔴" if abs(r) >= 0.7 else ("🟠" if abs(r) >= 0.3 else "⚪")
        lines.append(f"{icon} {label(a)} ↔ {label(b)}：r={r:+.2f}（{grade}{direction}）")
        shown += 1

    return lines


def render_visualization_tab(df, source=""):
    """渲染可视化 Tab 全部内容"""
    import streamlit as st
    from modules.ui.table import render_table
    from modules.ui.downloads import download_button
    from modules.ui.shell import page_heading
    from modules.ui.data_context import render_data_context
    from modules.report.base import export_data_csv
    page_heading("可视化分析", "观测数据 · 多要素探索。图表、统计与导出使用同一筛选范围。")
    df = render_data_context(df, source)

    if df is None or df.empty:
        st.info("请先导入数据")
        if st.button("← 返回导入", key="viz_back"):
            stack = st.session_state.get("_nav_stack", [])
            st.session_state["active_tab"] = stack.pop() if stack else 0
            st.session_state["_nav_stack"] = stack
            st.session_state["_route_request"] = st.session_state["active_tab"]
            st.rerun()
        return

    # 惰性子模块选择（避免 7 个Tab 全量渲染）
    subtab_labels = ["综合看板", "风场分析", "要素关系", "统计摘要", "要素分布", "空气质量", "时序双要素"]
    if "viz_subtab" not in st.session_state:
        st.session_state["viz_subtab"] = st.session_state.get("visualization_mode", subtab_labels[0])
    with st.container(key="visualization_nav"):
        active = st.segmented_control("图表模块", subtab_labels, key="viz_subtab", width="stretch",
                                      label_visibility="collapsed", on_change=lambda: st.session_state.update(
                                          visualization_mode=st.session_state.get("viz_subtab") or subtab_labels[0]))
    active = active or subtab_labels[0]
    st.caption("时间与单位沿用当前数据集。时间曲线按站点和层次分配显示点，抽稀保留首尾和极值。"
               "统计与均线在抽稀前计算，CSV 保留筛选后的原值。")
    with st.popover("导出当前范围数据", icon=":material/download:"):
        download_button("下载观测 CSV", export_data_csv(df), file_name="观测分析当前范围.csv", mime="text/csv", key="viz_filtered_csv")
    active_idx = subtab_labels.index(active) if active in subtab_labels else 0
    groups = observation_groups(df)
    if not groups and active_idx != 5:
        st.info(f"请先筛选站点或缩小范围，图表一次最多展示 {MAX_GROUPS} 组站点与层次。")
        return
    if len(groups) > 1 and active_idx in (1, 2):
        idx = st.selectbox("站点与层次", range(len(groups)), format_func=lambda i: groups[i][0])
        df = groups[idx][1]

    if active_idx == 0:
        # 显示缺失字段提示
        dashboard_fields = ["temperature", "humidity", "wind_speed"]
        if "sea_level_pressure" not in df or not df.sea_level_pressure.notna().any():
            dashboard_fields.append("pressure")
        missing = [f for f in dashboard_fields if f not in df.columns or df[f].dropna().empty]
        if missing:
            field_names = {
                "temperature": "气温", "pressure": "气压",
                "humidity": "湿度", "wind_speed": "风速"
            }
            missing_names = [field_names.get(f, f) for f in missing]
            st.info(f"当前数据中缺少以下字段，对应图表将显示为空白：{', '.join(missing_names)}")
        
        dashboard = dashboard_view(df)
        if dashboard:
            safe_chart(dashboard, "综合看板", key="viz_dashboard")
        else:
            st.warning("缺少可视化所需的时间序列数据")

    if active_idx == 1:
        col_a, col_b = st.columns(2)
        with col_a:
            wind_rose = wind_rose_chart(df)
            if wind_rose:
                safe_chart(wind_rose, "风向玫瑰图", key="viz_wind_rose")
                st.caption("雷达半径为该风向出现的**样本频次**（观测页口径）；"
                           "数值预报页的玫瑰图半径为**出现频率百分比**，两者读法不同。")
            else:
                st.info("缺少风向风速数据，无法绘制玫瑰图")

        with col_b:
            if "wind_speed" in df.columns and "wind_direction" in df.columns:
                # 风速时间序列
                ts_wind = time_series_chart(
                    df, "wind_speed", "风速时间序列",
                    color_value("wind_color"), "风速", "m/s"
                )
                if ts_wind:
                    safe_chart(ts_wind, "风速时间序列", key="viz_ts_wind")

            # 风要素统计
            if "wind_speed" in df.columns:
                ws = df["wind_speed"].dropna()
                if len(ws) > 0:
                    avg_ws = ws.mean()
                    bf_level, bf_name = get_beaufort_level(avg_ws)
                    dom_dir_label = "缺少有效风向"
                    if "wind_direction" in df.columns:
                        wd = df["wind_direction"].dropna()
                        if len(wd) > 0:
                            dom_dir, dom_freq, dom_count = get_dominant_wind_direction(wd)
                            dom_pct = dom_freq * 100
                            dom_dir_label = f"{dom_dir} ({dom_count}/{len(wd)}={dom_pct:.0f}%)"
                    st.metric("平均风速", f"{avg_ws:.1f} m/s", f"{bf_name} ({bf_level}级)")
                    st.metric("主导风向", dom_dir_label)

    if active_idx == 2:
        scatter = scatter_matrix(df)
        if scatter:
            safe_chart(scatter, "要素关系散点矩阵", key="viz_scatter")
        else:
            st.info("至少需要两个以上有效要素字段")

        # 单要素时间序列选择
        st.write("---")
        st.write("**单要素时间序列**")
        ts_fields = ["temperature", "pressure", "sea_level_pressure", "humidity", "wind_speed", "visibility", "precipitation",
                    "so2", "nox", "tsp", "pm25", "pm10"]
        available_ts = [f for f in ts_fields if f in df.columns and not df[f].dropna().empty]
        if available_ts:
            selected_ts = st.selectbox("选择要素", available_ts, key="ts_select")
            ts_config = {
                "temperature": ("气温", color_value("temp_color"), "℃"),
                "pressure": ("气压", color_value("pres_color"), "hPa"),
                "sea_level_pressure": ("海平面气压", color_value("purple"), "hPa"),
                "humidity": ("相对湿度", color_value("humid_color"), "%"),
                "wind_speed": ("风速", color_value("wind_color"), "m/s"),
                "visibility": ("能见度", color_value("vis_color"), "km"),
                "precipitation": ("降水量", color_value("rain_color"), "mm"),
                "so2": ("SO₂", color_value("so2_color"), "μg/m³"),
                "nox": ("NOx", color_value("nox_color"), "μg/m³"),
                "tsp": ("TSP", color_value("tsp_color"), "μg/m³"),
                "pm25": ("PM2.5", color_value("pm25_color"), "μg/m³"),
                "pm10": ("PM10", color_value("pm10_color"), "μg/m³"),
            }
            if selected_ts in ts_config:
                title, color, unit = ts_config[selected_ts]
                ts_fig = time_series_chart(df, selected_ts, f"{title}时间序列", color, title, unit)
                if ts_fig:
                    safe_chart(ts_fig, f"{title}时间序列", key="viz_ts_single")

        # 相关性热力图
        st.write("---")
        st.write("**全要素相关性热力图**")
        heatmap = correlation_heatmap(df)
        if heatmap:
            safe_chart(heatmap, "相关性热力图", key="viz_corr_heatmap")
            # 相关性解读（直接展示，不展开）
            corr = _get_corr_matrix(df)
            if corr is not None and len(corr.columns) >= 2:
                _render_correlation_analysis(corr, _CORR_LABELS)
        else:
            st.info("至少需要两个以上有效数值要素")

    if active_idx == 3:
        # 统计摘要
        stats_fields = ["temperature", "pressure", "sea_level_pressure", "humidity", "wind_speed", "visibility",
                       "precipitation", "cloud_cover", "so2", "nox", "tsp", "pm25", "pm10"]
        available_stats = [f for f in stats_fields if f in df.columns]

        if available_stats:
            for name, group in groups:
                stats = group[available_stats].describe()
                stats.index = ["总数", "均值", "标准差", "最小值", "25%分位", "50%分位", "75%分位", "最大值"]
                if len(groups) > 1:
                    st.text(name)
                render_table(stats.round(2), float_precision=2)

        # 多站点对比
        multi_station_comparison(df)

    if active_idx == 4:
        st.write("### [分布] 要素分布直方图")
        st.caption("用于查看各气象要素的取值分布，默认展示降水量（可叠加其他要素对比）")
        hist_fig = distribution_histogram(df)
        if hist_fig:
            safe_chart(hist_fig, "要素分布直方图", key="viz_hist")
        else:
            st.info("当前数据中缺少可用于分布统计的要素字段")

    if active_idx == 5:
        _render_pollution_panel(df)

    if active_idx == 6:
        st.write("### [双轴] 时序双要素对比")
        st.caption("自由选择两个气象要素，系统自动适配图表类型（柱状/折线），支持双y轴独立缩放")
        if "timestamp" in df.columns:
            precip_fig = precipitation_timeline(df)
            if precip_fig:
                safe_chart(precip_fig, "时序双要素", key="viz_precip_time")
            else:
                st.info("暂无可用要素，请导入包含温度/降水/气压/湿度/风速等字段的数据")
        else:
            st.info("当前数据中缺少时间戳字段")

