"""预报数据契约与 GFS 缓存键，由新旧两套界面共用。"""
import json

import pandas as pd

from .time_window import beijing_times


# 单点预报返回的变量 -> 标准字段映射（均衡集：核心四要素 + 湿度 + 风速）
_FC_HOURLY = [
    "temperature_2m",
    "relative_humidity_2m",
    "apparent_temperature",
    "precipitation",
    "wind_speed_10m",
    "wind_direction_10m",
    "weather_code",
    "precipitation_probability",
]


# ============================================================
# 二、数据获取
# ============================================================


# 数据 schema 版本：列集合变化时递增，使旧缓存（如缺 wind_direction 列）失效强制重拉
_GFS_FC_SCHEMA_VERSION = "v4"


# 缓存网格 0.01°（约 1 km）。GFS/Open-Meteo 的网格本身是公里级，四舍五入
# 到 0.01° 不会改变可用性，却能把“同城不同坐标”收敛到同一个键，显著提升
# 跨用户命中率，也限制用户换坐标刷缓存的空间。
_GFS_CACHE_GRID = 0.01


def _gfs_cache_coords(lat, lon):
    """把坐标归一到缓存网格，返回 (lat, lon)。"""
    step = _GFS_CACHE_GRID
    return (round(lat / step) * step, round(lon / step) * step)


def _gfs_forecast_cache_key(lat, lon, days, model, window=None):
    """基于请求参数生成短周期缓存 key（避免同一参数反复触发限流）。

    window: 形如 'YYYYmmdd_YYYYmmdd' 的过去窗口标识（hindcast 验证用）。

    这个格式与 `sql/schema.sql` 中 `put_gfs_cache` 的正则校验绑定：
    `^gfs_fc_cache_[^_]+_{lat:.4f}_{lon:.4f}_..._{model}$`。改动键格式时
    必须同步改 SQL，否则缓存写入会被服务端拒绝。
    """
    model_part = model if model else "blend"
    wpart = window if window else f"d{int(days)}"
    cache_lat, cache_lon = _gfs_cache_coords(lat, lon)
    return (f"gfs_fc_cache_{_GFS_FC_SCHEMA_VERSION}_{cache_lat:.4f}_"
            f"{cache_lon:.4f}_{wpart}_{model_part}")


def _cache_covers_today(frame, days, *, as_of=None):
    """A cache populated before Beijing midnight cannot cover today's last day."""
    if frame is None or frame.empty or "timestamp" not in frame:
        return False
    try:
        timestamps = beijing_times(frame["timestamp"])
        now = pd.Timestamp(as_of) if as_of is not None else pd.Timestamp.now(tz="Asia/Shanghai")
        if now.tzinfo is not None:
            now = now.tz_convert("Asia/Shanghai").tz_localize(None)
        today = now.normalize()
        return bool(timestamps.min() <= today and
                    timestamps.max() >= today + pd.Timedelta(days=days) - pd.Timedelta(hours=1))
    except (TypeError, ValueError, AttributeError):
        return False


# 缓存 TTL 由数据库 get_gfs_cache / put_gfs_cache 统一控制（1 小时）。


def _gfs_df_to_records(df):
    """DataFrame -> list[dict]（timestamp 转 ISO 字符串供 jsonb 存储）"""
    return json.loads(df.to_json(orient="records", date_format="iso"))


def _gfs_records_to_df(records):
    """list[dict] -> DataFrame（timestamp 转回 datetime）"""
    df = pd.DataFrame(records)
    if "timestamp" in df.columns:
        df["timestamp"] = pd.to_datetime(df["timestamp"])
    return df
