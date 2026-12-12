"""空气质量、高温与风玫瑰图，供两个界面共用。"""
import numpy as np
import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots

from config import WIND_DIRECTIONS, _is_dark
from modules.design_tokens import token_value, color_value


# 国标六级 (AQI 区间, 等级, token 名)
# 色值统一由 design_tokens 提供：改造前本表与 config.AQI_LEVELS 各存一份 hex，
# 两处取值不同，同一个 AQI 等级在分析页与预报页呈现不同颜色。
_AQ_LEVELS = [
    (0, 50, "优", "aqi-1"),
    (51, 100, "良", "aqi-2"),
    (101, 150, "轻度污染", "aqi-3"),
    (151, 200, "中度污染", "aqi-4"),
    (201, 300, "重度污染", "aqi-5"),
    (301, 99999, "严重污染", "aqi-6"),
]


def _aq_color(token: str, dark: bool | None = None) -> str:
    """AQI token → 具体色值。

    图表场景必须用具体色值而非 var()：plotly.js 绘制的是 SVG，
    不会解析 CSS 自定义属性（本机实测 var() 会整段失效）。
    """
    return token_value(token, dark)


def air_quality_aqi_chart(aq_df, dark=None, *, estimate=False):
    """国标 AQI 折线 + 六级色带，色带 / 折线 / 图例三层互不遮挡。
    X 轴为 timestamp，与 GFS 时间轴对齐。

    针对原实现的三处可读性缺陷重写：
    ① 原「图例」是写在绘图区右下角的灰字注释：既不是真图例（没有色块与颜色的对应
       关系），又压在折线末端。现改为绘图区外的横向图例，六档各带色块与区间上限。
    ② 原实现画最高一档用 add_hrect(y0=300, y1=700)，而 Plotly 的 shape 参与
       autorange，Y 轴被撑到 0-700；AQI 只有几十时折线被压成贴底的水平线，
       起伏几乎不可读。现按峰值贴合分档边界显式设 range。
    ③ 原实现没有任何读数锚点。现补「现在」竖线、峰值点标记与峰值标注（含等级），
       悬停同时给出数值与等级，读者不必靠颜色记忆判断当前档位。
    """
    if dark is None:
        dark = _is_dark()

    index_name = "AQI 模式估算" if estimate else "国标 AQI"
    ts = aq_df["timestamp"]
    aqi = pd.to_numeric(aq_df["aqi"], errors="coerce")
    valid = aqi.dropna()

    def _level_of(v):
        """AQI 数值 → (等级名, 色值)。"""
        for lo, hi, nm, tok in _AQ_LEVELS:
            if lo <= v <= hi:
                return nm, _aq_color(tok, dark)
        return "—", token_value("text-muted", dark)

    fig = go.Figure()

    # ---- 一、六级背景色带（layer="below"：沉在折线之下，永不遮挡数据）----
    _band_edges = [0, 50, 100, 150, 200, 300, 500]
    for i, (_lo, _hi, _nm, tok) in enumerate(_AQ_LEVELS):
        fig.add_hrect(y0=_band_edges[i], y1=_band_edges[i + 1],
                      fillcolor=_aq_color(tok, dark), opacity=0.18, line_width=0, layer="below")
    # 分档色两两相近（中度/重度/严重尤其接近），补一条细虚线拉开识别度
    for _edge in _band_edges[1:-1]:
        fig.add_hline(y=_edge, line_width=1, line_dash="dot",
                      line_color="rgba(120,120,120,0.45)", layer="below")

    # ---- 二、AQI 折线（蓝色：六个分档色里没有蓝色，不会与任何色带混色）----
    if "level" in aq_df.columns:
        _levels = aq_df["level"].fillna("—").astype(str).to_numpy()
    else:
        _levels = np.array([_level_of(v)[0] if pd.notna(v) else "—" for v in aqi])
    fig.add_trace(go.Scatter(
        x=ts, y=aqi, mode="lines", name=index_name, connectgaps=False,
        line=dict(color="#1d4ed8" if not dark else "#60a5fa", width=2.6),
        customdata=_levels,
        hovertemplate="%{x|%m-%d %H:%M}<br>" + index_name + " %{y:.0f}（%{customdata}）<extra></extra>",
    ))

    # ---- 三、Y 轴：贴合数据峰值并抬到最近的分档边界，保证色带完整可辨 ----
    _peak = float(valid.max()) if len(valid) else 0.0
    _y_max = max(60.0, _peak * 1.25)
    for _cand in _band_edges[1:]:
        if _y_max <= _cand:
            _y_max = float(_cand)
            break

    # ---- 四、读数锚点：现在竖线 + 峰值点与峰值标注 ----
    now = pd.Timestamp.now(tz="Asia/Shanghai").tz_localize(None)
    try:
        if ts.min() <= now <= ts.max():
            fig.add_vline(x=now.value / 1_000_000, line_width=1.6, line_dash="dash",
                          line_color=token_value("chart-ref-line", dark),
                          annotation_text="现在", annotation_position="top left",
                          annotation_font=dict(
                              size=10,
                              color=token_value("chart-ref-line", dark)))
    except (TypeError, ValueError):
        pass  # 时间轴异常时跳过参考线，不影响折线本身
    if len(valid):
        _pk_i = valid.idxmax()
        _pk_x, _pk_y = ts.loc[_pk_i], float(valid.loc[_pk_i])
        _pk_name, _pk_col = _level_of(_pk_y)
        fig.add_trace(go.Scatter(
            x=[_pk_x], y=[_pk_y], mode="markers", name="峰值",
            showlegend=False, hoverinfo="skip",
            marker=dict(size=10, color=_pk_col,
                        line=dict(color=token_value("chart-marker-line", dark),
                                  width=1.5)),
        ))
        # 峰值贴近上边界时把标注翻到点下方，避免顶到图例或被裁掉
        _above = _pk_y <= _y_max * 0.75
        fig.add_annotation(
            x=_pk_x, y=_pk_y, text=f"峰值 {_pk_y:.0f} · {_pk_name}",
            showarrow=True, arrowhead=0, arrowwidth=1, arrowcolor=_pk_col,
            ax=0, ay=-34 if _above else 34,
            xanchor="center", yanchor="bottom" if _above else "top",
            font=dict(size=10, color=_pk_col),
            bgcolor=token_value("chart-tip-bg", dark),
            bordercolor=_pk_col, borderwidth=1, borderpad=3,
        )

    # ---- 五、真图例：色块 + 等级 + 区间上限，整体位于绘图区之外（零遮挡）----
    # 注意：_AQ_LEVELS 的第 4 个元素是 **token 名**（如 "aqi-1"），不是颜色值。
    # 直接喂给 Plotly 会抛 ValueError（Invalid value ... Received value: 'aqi-1'），
    # 由 safe_chart 兜住并显示为「图表加载出现异常」。这里必须经 _aq_color() 解析。
    for (_lo, _hi, nm, tok), top in zip(_AQ_LEVELS, _band_edges[1:-1] + [None]):
        label = (f"{nm.replace('污染', '')} >{_band_edges[-2]}" if top is None
                 else f"{nm.replace('污染', '')} ≤{top}")
        fig.add_trace(go.Scatter(
            x=[None], y=[None], mode="markers", name=label, showlegend=True,
            hoverinfo="skip",
            marker=dict(symbol="square", size=11, color=_aq_color(tok, dark),
                        line=dict(width=0)),
        ))

    # ---- 六、坐标轴与版式 ----
    fig.update_layout(
        xaxis_title="时间", yaxis_title=index_name,
        hovermode="x unified", height=360,
        margin=dict(l=48, r=20, t=64, b=56),
        paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
        legend=dict(
            orientation="h", yanchor="bottom", y=1.02, xanchor="left", x=0,
            font=dict(size=10), bgcolor="rgba(0,0,0,0)", borderwidth=0,
            itemsizing="constant", itemwidth=30,
        ),
    )
    fig.update_xaxes(tickformat="%m-%d %H:%M")
    fig.update_yaxes(range=[0, _y_max])
    return fig


def _high_temp_72h_panel(hh, dark=None):
    """Scale to available temperatures. Reference lines must not stretch a winter curve."""
    from modules.nwp.presentation import numeric_series
    if dark is None:
        dark = _is_dark()
    fig = make_subplots(specs=[[{"secondary_y": False}]])
    fig.add_trace(go.Scatter(
        x=hh["timestamp"], y=numeric_series(hh, "temperature"), mode="lines+markers",
        name="气温", line=dict(color=color_value("temp_color", dark), width=2), marker=dict(size=4),
    ))
    if numeric_series(hh, "apparent_temperature").notna().any():
        fig.add_trace(go.Scatter(
            x=hh["timestamp"], y=numeric_series(hh, "apparent_temperature"), mode="lines",
            name="体感温度", line=dict(color="#e67e22", width=2),
        ))
    fig.update_traces(hovertemplate="%{y:.1f} °C<extra>%{fullData.name}</extra>")
    temps = numeric_series(hh, "temperature").dropna()
    shown = pd.concat([temps, numeric_series(hh, "apparent_temperature")]).dropna()
    if shown.empty:
        return None
    lo, high = float(shown.min()), float(shown.max())
    margin = max(1.5, (high - lo) * .16)
    refs = [(0, "冰点 0°C", "#3485c9"), (35, "35°C", "#b88310"),
            (37, "37°C", "#d96c3d"), (40, "40°C", "#c0392b")]
    for thr, name, color in refs:
        if temps.empty or not temps.min() - margin <= thr <= temps.max() + margin:
            continue
        fig.add_hline(y=thr, line_dash="dash", line_color=color, line_width=1.4,
                      annotation_text=name, annotation_position="right", layer="below")
    fig.update_yaxes(range=[lo - margin, high + margin], zeroline=False,
                     tickformat=".1f", hoverformat=".1f", automargin=True)
    fig.update_xaxes(tickformat="%m/%d\n%H:%M", hoverformat="%m/%d %H:%M", nticks=5)
    fig.update_layout(
        title=dict(
            text="未来 72 小时气温变化",
            y=0.01, x=0.5, xanchor="center", yanchor="bottom",
            font=dict(size=14),
        ),
        xaxis_title="北京时间", yaxis_title="温度 (°C)",
        hovermode="x unified", height=380,
        margin=dict(l=40, r=20, t=20, b=40),
        legend=dict(
            orientation="h", x=0, y=1.02,
            xanchor="left", yanchor="bottom",
            bgcolor=token_value("chart-tip-bg", dark),
            bordercolor="#475569" if dark else "#ddd", borderwidth=1,
        ),
    )
    return fig


# ============================================================
# 风玫瑰：16 扇区频次权重 + 5 级风速着色 + 静风单列 + 主导风向
# 数据范围 = 整个预报期（fdf 全部小时）
# ============================================================

# 16 方位中文名（风向 = 风来自的方位）
_WIND_CN = {
    "N": "北风", "NNE": "东北偏北风", "NE": "东北风", "ENE": "东北偏东风",
    "E": "东风", "ESE": "东南偏东风", "SE": "东南风", "SSE": "东南偏南风",
    "S": "南风", "SSW": "西南偏南风", "SW": "西南风", "WSW": "西南偏西风",
    "W": "西风", "WNW": "西北偏西风", "NW": "西北风", "NNW": "西北偏北风",
}
# 蒲福风级 8 档分桶 (m/s)，静风（<0.5）单独列入图例不绘入玫瑰
_WS_BINS = [0.5, 1.6, 3.4, 5.5, 8.0, 10.8, 13.9, 17.2]
_WS_LABELS = ["0.5-1.5", "1.6-3.3", "3.4-5.4", "5.5-7.9",
              "8.0-10.7", "10.8-13.8", "13.9-17.1", "≥17.2"]
_WS_CN = ["软风", "轻风", "微风", "和风", "清风", "强风", "劲风", "大风及以上"]
# 蒲福风级配色带改走共享 token：改造前这里是 8 色、visualizer 的风玫瑰是另一套
# 9 色，同一个应用里两张风玫瑰图用不同颜色；且浅色档在暗色主题下几乎不可见。
_CALM_THRESHOLD = 0.5  # 静风阈值 (m/s)


def _direction_sectors(directions):
    """将 16 个风向分区的中心对准方位刻度，北风横跨 0°。"""
    return ((directions + 11.25) / 22.5).astype(int) % 16


def _wind_rose_stats(fdf):
    """频次权重统计：返回主导风向(英文/中文/占比%)与静风占比%。
    无有效数据返回 None。"""
    if fdf is None or fdf.empty:
        return None
    valid = fdf.dropna(subset=["wind_direction", "wind_speed"])
    if valid.empty:
        return None
    total = len(valid)
    calm_mask = valid["wind_speed"] < _CALM_THRESHOLD
    calm_pct = int(round(calm_mask.sum() / total * 100))
    active = valid[~calm_mask]
    if active.empty:
        return {"dominant_en": "—", "dominant_cn": "无有效风", "dominant_pct": 0,
                "calm_pct": calm_pct}
    dirs = active["wind_direction"].values
    sectors = _direction_sectors(dirs)
    counts = np.bincount(sectors, minlength=16)
    dom_idx = int(np.argmax(counts))
    dom_pct = int(round(counts[dom_idx] / len(active) * 100))
    dom_en = WIND_DIRECTIONS[dom_idx]
    return {
        "dominant_en": dom_en,
        "dominant_cn": _WIND_CN.get(dom_en, dom_en),
        "dominant_pct": dom_pct,
        "calm_pct": calm_pct,
    }


def _wind_rose_chart(fdf, dark=None):
    """风速风向玫瑰图（16 扇区频次权重，蒲福 8 级风速着色 + 静风图例项）。
    返回 (fig, stats)；无有效数据返回 (None, None)。"""
    if dark is None:
        dark = _is_dark()
    if fdf is None or fdf.empty:
        return None, None
    # 防御：列缺失（如旧缓存 fdf 不含 wind_direction）直接降级，避免 KeyError 崩块
    if "wind_direction" not in fdf.columns or "wind_speed" not in fdf.columns:
        return None, None
    valid = fdf.dropna(subset=["wind_direction", "wind_speed"])
    if valid.empty:
        return None, None

    bg = token_value("surface", dark)
    grid = token_value("chart-grid", dark)
    tick_col = token_value("chart-axis", dark)
    title_col = token_value("chart-title", dark)
    seg_line = token_value("chart-marker-line", dark)

    def _base_layout(fig):
        fig.update_layout(
            title=dict(text="风向风速玫瑰图", x=0.0, xanchor="left",
                       y=0.98, yanchor="top",
                       font=dict(size=15, color=title_col)),
            polar=dict(
                bgcolor="rgba(0,0,0,0)",
                # 径向频率刻度沿正东方向（模板样式），纯数字不带 % 后缀
                radialaxis=dict(angle=0, gridcolor=grid,
                                tickfont=dict(color=tick_col, size=10),
                                linecolor=grid),
                angularaxis=dict(
                    direction="clockwise", rotation=90,
                    tickmode="array",
                    tickvals=[i * 22.5 for i in range(16)],
                    ticktext=WIND_DIRECTIONS,
                    gridcolor=grid, tickfont=dict(color=tick_col, size=11),
                    linecolor=grid,
                ),
            ),
            showlegend=True,
            legend=dict(
                title=dict(text="风速等级 (m/s)",
                           font=dict(size=12, color=title_col)),
                orientation="v", x=1.04, xanchor="left",
                y=0.5, yanchor="middle",
                font=dict(size=12, color=tick_col),
            ),
            paper_bgcolor=bg, plot_bgcolor=bg,
            height=540, margin=dict(l=40, r=140, t=50, b=20),
        )
        return fig

    calm_mask = valid["wind_speed"] < _CALM_THRESHOLD
    active = valid[~calm_mask]
    theta16 = [i * 22.5 for i in range(16)]
    # 静风图例项（零值柱，仅用于图例展示）
    calm_trace = go.Barpolar(
        r=[0] * 16, theta=theta16, width=21,
        name=f"静风 (<{_CALM_THRESHOLD})",
        marker_color=token_value("beaufort-9", dark), marker_line_width=0,
        hoverinfo="skip",
    )
    if active.empty:
        # 全是静风：仍画一张空玫瑰，stats 里说明
        stats = _wind_rose_stats(fdf)
        fig = go.Figure([calm_trace])
        _base_layout(fig)
        fig.update_layout(polar=dict(radialaxis=dict(visible=False)))
        return fig, stats

    dirs = active["wind_direction"].values
    spds = active["wind_speed"].values
    sectors = _direction_sectors(dirs)
    ws_idx = np.digitize(spds, _WS_BINS) - 1
    ws_idx = np.clip(ws_idx, 0, len(_WS_LABELS) - 1)

    # 计数矩阵 [sector, level] -> 转频率百分比(基于 active 总数)
    counts = np.zeros((16, len(_WS_LABELS)))
    for s, w in zip(sectors, ws_idx):
        counts[s, w] += 1
    freq = counts / len(active) * 100.0

    stats = _wind_rose_stats(fdf)

    fig = go.Figure([calm_trace])
    for lvl in range(len(_WS_LABELS)):
        r = freq[:, lvl].tolist()
        fig.add_trace(go.Barpolar(
            r=r, theta=theta16, width=21,
            name=f"{_WS_CN[lvl]} ({_WS_LABELS[lvl]})",
            marker_color=token_value(f"beaufort-{lvl+1}", dark),
            marker_line_color=seg_line,
            marker_line_width=1,
            hovertemplate="%{theta}°<br>" + _WS_CN[lvl] + " (" +
                          _WS_LABELS[lvl] + " m/s)<br>频率 %{r:.1f}%<extra></extra>",
        ))

    _base_layout(fig)
    return fig, stats
