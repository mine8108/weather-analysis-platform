"""观测原表、分析副本和地面事件的适用范围。"""
from __future__ import annotations

import numpy as np
import pandas as pd

from config import FIELD_RANGES


# 这里是工作台按标准单位接收数据的宽边界，用于排除单位错误和占位值。
# FIELD_RANGES 是较窄的复核提示范围。极端低温、强风等不能只因超过提示线就删除。
_LIMITS = {
    "temperature": (-150, 80), "dewpoint": (-150, 80),
    "pressure": (0, 1200), "sea_level_pressure": (0, 1200),
    "wind_speed": (0, 300), "wind_direction": (0, 360),
    "humidity": (0, 100), "cloud_cover": (0, 10), "weather_code": (0, 99),
    "precipitation": (0, np.inf), "visibility": (0, np.inf),
    **{key: (0, np.inf) for key in ("pm25", "pm10", "so2", "no2", "nox", "tsp")},
}
_LEVEL_NAMES = frozenset({
    "pressure_level_hpa", "pressure_level", "pressure_level_pa", "level_hpa",
    "isobaricinhpa", "isobaricinpa", "气压层", "气压层(hpa)", "气压层（hpa）",
})


def level_columns(df):
    """只识别明确的垂直坐标。本站气压偏低不能证明这是一条气压层记录。"""
    return [c for c in df.columns if str(c).replace(" ", "").strip().lower() in _LEVEL_NAMES]


def pressure_level_mask(df):
    """按行识别气压层，允许一张表中同时存在地面和高空资料。"""
    upper = pd.Series(False, index=df.index)
    for column in level_columns(df):
        values = df[column]
        if pd.api.types.is_numeric_dtype(values):
            upper |= values.notna()
        else:
            text = values.astype("string").str.strip().str.lower()
            upper |= text.notna() & ~text.isin(("", "surface", "sfc", "地面"))
    # 兼容早期导出仅剩 300hPa 或 ERA5_300hPa 这类站号的表格。
    if "station_id" in df and not upper.all():
        upper |= df["station_id"].astype("string").str.contains(
            r"(?:^|[_\s-])\d{1,4}(?:\.0+)?\s*hpa\s*$", case=False, na=False)
    return upper


def level_note(upper):
    count = int(upper.sum())
    if not count:
        return ""
    text = f"{count:,} 条气压层记录仅作图表和描述性统计，不参与地面事件判定和出行、农业建议。"
    if count < len(upper):
        text += f"地面事件只检查其余 {len(upper) - count:,} 条记录。"
    return text


def numeric_fields(df):
    return [key for key in df if key in _LIMITS or key in FIELD_RANGES]


def valid_values(field, values, upper):
    """将确定无效的单元格置空。保留行位置，避免缺测时次被压缩。"""
    numeric = pd.to_numeric(values, errors="coerce").astype("float64")
    valid = np.isfinite(numeric)
    if field in _LIMITS:
        lo, hi = _LIMITS[field]
        if field == "humidity":
            # 气压层相对湿度可出现过饱和，单独提示复核。
            hi = np.where(upper, 200, hi)
        valid &= numeric.between(lo, hi)
    if field in ("pressure", "sea_level_pressure"):
        valid &= numeric.gt(0)
    elif field == "weather_code":
        valid &= numeric.eq(numeric.round())
    elif field in ("precipitation", "visibility"):
        # 已转换为 mm、km 的观测列。不能把 999 之类可能真实的降水值全局替换。
        valid &= ~numeric.isin((9999, 99999, 32766))
    return numeric.where(valid)


def analysis_frame(df):
    """为统计、图表、报告与预报验证生成数值副本。原始值留在会话和 CSV 中。"""
    if df is None:
        return None
    frame = df.copy(deep=False)
    upper = pressure_level_mask(df)
    for field in numeric_fields(df):
        frame[field] = valid_values(field, df[field], upper)
    if "timestamp" in frame:
        frame["timestamp"] = pd.to_datetime(frame.timestamp, errors="coerce", format="mixed")
    return frame
