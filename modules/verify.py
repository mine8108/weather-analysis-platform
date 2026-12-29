"""
预报验证模块：GFS 预报 vs 实况 的定量可信度评估

方法学：
- 对齐：观测与预报按整点时间戳内连接（inner join），确保同一时刻配对。
- 指标：MAE / RMSE / Bias(平均误差) / 相关系数 r，纯 numpy 计算，无新依赖。
- 局限：Open-Meteo 对过去窗口返回的「预报」实为同窗口模式最优估计
  （非提前 N 天的业务级预报），属 hindcast 式验证，课程/展示级足够。

设计：本模块只负责计算与绘图（纯函数），UI 交互在 nwp_forecast.py 的
_render_forecast_verification 中完成，便于复用与测试。
"""

import numpy as np
import pandas as pd
import plotly.graph_objects as go

# 参与验证的变量（观测与 GFS 字段同名，已统一为标准字段）
VERIFY_VARS = ["temperature", "humidity", "wind_speed", "precipitation"]

VERIFY_VAR_LABELS = {
    "temperature": "气温 (℃)",
    "humidity": "相对湿度 (%)",
    "wind_speed": "风速 (m/s)",
    "precipitation": "降水 (mm)",
}


def align_obs_fc(obs_df, fc_df, freq="1h", *, notes=None):
    """按真实北京时间整点配对，非整点不平移，冲突重复值不任取一条。"""
    from modules.dataset import local_timestamps

    notes = [] if notes is None else notes
    common = [v for v in VERIFY_VARS if v in obs_df and v in fc_df]

    def unique_times(frame, label):
        data = frame[["timestamp", *common]].copy()
        data["timestamp"] = local_timestamps(data.timestamp)
        on_grid = data.timestamp.eq(data.timestamp.dt.floor(freq))
        if not on_grid.all():
            notes.append(f"{label}跳过 {int((~on_grid).sum())} 条无效时间或非整点记录。")
        data = data.loc[on_grid]
        repeated = data.duplicated()
        if repeated.any():
            notes.append(f"{label}合并 {int(repeated.sum())} 条配对要素相同的重复记录。")
            data = data.loc[~repeated]
        conflict = data.timestamp.duplicated(keep=False)
        if conflict.any():
            count = data.loc[conflict, "timestamp"].nunique()
            notes.append(f"{label}跳过 {count} 个有冲突的重复整点，共 {int(conflict.sum())} 条记录。")
        return data.loc[~conflict]

    obs = unique_times(obs_df, "观测")
    fc = unique_times(fc_df, "预报")
    merged = pd.merge(obs, fc, on="timestamp", suffixes=("_obs", "_fc"), how="inner", validate="1:1")
    if len(merged) != len(obs) or len(merged) != len(fc):
        notes.append(f"另有观测 {len(obs) - len(merged)} 个、预报 {len(fc) - len(merged)} 个整点在另一侧无对应时次。")
    usable = pd.Series(False, index=merged.index)
    for field in common:
        pair = [f"{field}_obs", f"{field}_fc"]
        for name in pair:
            merged[name] = pd.to_numeric(merged[name], errors="coerce").replace([np.inf, -np.inf], np.nan)
        present = merged[pair].notna().all(axis=1)
        usable |= present
        # Do not draw unpaired outliers on the comparison line.
        merged.loc[~present, pair] = np.nan
    if not usable.all():
        notes.append(f"跳过 {int((~usable).sum())} 个双方没有共同有效要素的整点。")
    return merged.loc[usable].sort_values("timestamp").reset_index(drop=True)


def compute_metrics(merged, var_names=None):
    """对每变量计算 MAE / RMSE / Bias / 相关系数 r。

    merged: align_obs_fc 的输出（含 <var>_obs / <var>_fc 列）。
    var_names: 指定变量；默认取 VERIFY_VARS 中的标准变量。
    返回 {var: {mae, rmse, bias, r, n}}，样本不足或无法数值化时指标为 NaN。
    """
    if var_names is None:
        var_names = list(VERIFY_VARS)

    out = {}
    for v in var_names:
        oc, fc = f"{v}_obs", f"{v}_fc"
        if oc not in merged.columns or fc not in merged.columns:
            continue
        try:
            o = merged[oc].to_numpy(dtype=float)
            f = merged[fc].to_numpy(dtype=float)
        except (ValueError, TypeError):
            # 列含非数值（如 Open-Meteo 的 station_id 字符串 'API(...)'），跳过该变量
            continue
        mask = np.isfinite(o) & np.isfinite(f)
        n = int(mask.sum())
        if n < 2:
            out[v] = {"mae": float("nan"), "rmse": float("nan"),
                      "bias": float("nan"), "r": float("nan"), "n": n}
            continue
        o, f = o[mask], f[mask]
        err = f - o
        mae = float(np.mean(np.abs(err)))
        rmse = float(np.sqrt(np.mean(err ** 2)))
        bias = float(np.mean(err))
        if np.std(o) > 0 and np.std(f) > 0:
            r = float(np.corrcoef(o, f)[0, 1])
        else:
            r = float("nan")
        out[v] = {"mae": mae, "rmse": rmse, "bias": bias, "r": r, "n": n}
    return out


# ============================================================
# 图表构建（纯函数，返回 go.Figure）
# ============================================================

def _hover_value(var, axis="y"):
    """Format only the displayed reading. Keep raw pairs for verification and export."""
    spec = ".0f" if var == "humidity" else ".1f"
    return f"%{{{axis}:{spec}}}"


def make_scatter_1to1(merged, var, label):
    """1:1 散点图：实况 vs 预报 + 理想对角线。"""
    o = merged[f"{var}_obs"].to_numpy(dtype=float)
    f = merged[f"{var}_fc"].to_numpy(dtype=float)
    mask = np.isfinite(o) & np.isfinite(f)
    o, f = o[mask], f[mask]
    if len(o) == 0:
        fig = go.Figure()
        fig.add_annotation(text="无有效配对样本", showarrow=False)
        return fig
    lo = float(min(o.min(), f.min()))
    hi = float(max(o.max(), f.max()))
    pad = (hi - lo) * 0.05 or 1.0
    fig = go.Figure()
    fig.add_trace(go.Scatter(
        x=o, y=f, mode="markers", name="样本",
        marker=dict(size=6, opacity=0.6, color="#3b82f6"),
        hovertemplate=f"实况 {_hover_value(var, 'x')}<br>预报 {_hover_value(var)}<extra></extra>",
    ))
    fig.add_trace(go.Scatter(
        x=[lo - pad, hi + pad], y=[lo - pad, hi + pad],
        mode="lines", name="1:1 理想线",
        line=dict(color="#ef4444", dash="dash"), hoverinfo="skip",
    ))
    fig.update_layout(
        title=f"{label} 实况 vs 预报 (1:1)",
        xaxis_title=f"实况 {label}",
        yaxis_title=f"预报 {label}",
        height=420, hovermode="closest",
        legend=dict(x=0.01, y=0.99, xanchor="left", yanchor="top"),
    )
    return fig


def make_timeseries_overlay(merged, var, label):
    """时间序列叠加：实况与 GFS 预报两条线。"""
    fig = go.Figure()
    fig.add_trace(go.Scatter(
        x=merged["timestamp"], y=merged[f"{var}_obs"], mode="lines",
        name="实况", line=dict(color="#22c55e", width=2),
        hovertemplate="%{x|%m-%d %H:%M}<br>实况 " + _hover_value(var) + "<extra></extra>",
    ))
    fig.add_trace(go.Scatter(
        x=merged["timestamp"], y=merged[f"{var}_fc"], mode="lines",
        name="GFS 预报", line=dict(color="#3b82f6", width=2, dash="dot"),
        hovertemplate="%{x|%m-%d %H:%M}<br>预报 " + _hover_value(var) + "<extra></extra>",
    ))
    fig.update_layout(
        title=f"{label} 时间序列对比",
        xaxis_title="时间", yaxis_title=label,
        height=420, hovermode="x unified",
        legend=dict(x=0.01, y=0.99, xanchor="left", yanchor="top"),
    )
    return fig


def make_error_hist(merged, var, label):
    """误差直方图：预报 − 实况。"""
    err = (merged[f"{var}_fc"].to_numpy(dtype=float)
           - merged[f"{var}_obs"].to_numpy(dtype=float))
    err = err[np.isfinite(err)]
    fig = go.Figure(go.Histogram(x=err, nbinsx=30, marker_color="#8b5cf6"))
    fig.update_layout(
        title=f"{label} 预报误差分布 (预报 − 实况)",
        xaxis_title="误差", yaxis_title="频数",
        height=420,
    )
    return fig
