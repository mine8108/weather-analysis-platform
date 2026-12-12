"""Streamlit 页面和独立 API 共用的文件读取及观测转换，用户数据不在这里缓存。"""
import re
import zipfile
from io import BytesIO, StringIO

import pandas as pd

from modules.dataset import station_dtypes


# 安全修复（P-07）：上传资源限制
_MAX_UPLOAD_BYTES = 20 * 1024 * 1024            # 单文件原始大小上限 20MB
_MAX_XLSX_UNCOMPRESSED = 50 * 1024 * 1024       # xlsx 解压后体积上限 50MB（防 zip 炸弹）
# 安全修复（SEC-03）：结构上限。只有字节上限时，20MB 的高列/高行文件
# 仍可把单进程 worker 占满数分钟并触发 OOM。
_MAX_ROWS = 200_000
_MAX_COLS = 200
_MAX_CELLS = 2_000_000


def _check_shape(df) -> None:
    """行/列/单元格上限校验（SEC-03）。"""
    if df is None:
        return
    rows, cols = df.shape
    if cols > _MAX_COLS:
        raise ValueError(f"列数过多（{cols} 列，上限 {_MAX_COLS} 列），请先裁剪数据。")
    if rows > _MAX_ROWS:
        raise ValueError(f"行数过多（{rows} 行，上限 {_MAX_ROWS} 行），请先裁剪数据。")
    if rows * cols > _MAX_CELLS:
        raise ValueError(
            f"数据规模过大（{rows * cols} 个单元格，上限 {_MAX_CELLS} 个），请先裁剪数据。"
        )


def _check_xlsx_bomb(data: bytes) -> None:
    """校验 xlsx 解压后体积，防 zip 炸弹（压缩比悬殊的恶意文件耗尽内存）。"""
    try:
        with zipfile.ZipFile(BytesIO(data)) as z:
            total = sum(i.file_size for i in z.infolist())
    except zipfile.BadZipFile as e:
        raise ValueError("Excel 文件格式无效（不是有效的 xlsx 文件）。") from e
    if total > _MAX_XLSX_UNCOMPRESSED:
        raise ValueError(
            f"Excel 内容过大（解压后约 {total / 1048576:.0f} MB），"
            f"上限 {_MAX_XLSX_UNCOMPRESSED // 1048576} MB。"
        )


def _read_csv_content(content: bytes) -> pd.DataFrame:
    """按编码回退解析 CSV（SEC-03：限制 nrows，避免超大文件先全量进内存）。"""
    encodings = ["utf-8-sig", "gb18030", "gbk", "gb2312"]
    df = None
    for enc in encodings:
        try:
            text = content.decode(enc, errors="strict")
            header = text.partition("\n")[0]
            sep = "\t" if "\t" in header and "," not in header else ","
            columns = pd.read_csv(StringIO(text), sep=sep, nrows=0).columns
            if len(columns) > _MAX_COLS:
                raise ValueError("文件列数超过 200，请裁剪后上传。")
            limit = min(_MAX_ROWS, _MAX_CELLS // max(1, len(columns)))
            candidate = pd.read_csv(
                StringIO(text), sep=sep, nrows=limit + 1, dtype=station_dtypes(columns),
            )
            _check_shape(candidate)
            if len(candidate.columns) >= 1:
                df = candidate
                break
        except (UnicodeError, pd.errors.ParserError, pd.errors.EmptyDataError):
            continue
    if df is None:
        raise ValueError("无法解码 CSV，请保存为 UTF-8 或 GB18030 编码后重试。")
    # 去除全空行
    return df.dropna(how="all").reset_index(drop=True)


def read_excel_content(data):
    _check_xlsx_bomb(data)
    from openpyxl import load_workbook
    book = load_workbook(BytesIO(data), read_only=True, data_only=True, keep_links=False)
    try:
        sheet = book.worksheets[0]
        rows, cols = max(0, (sheet.max_row or 1) - 1), sheet.max_column or 0
        if rows > _MAX_ROWS or cols > _MAX_COLS or rows * cols > _MAX_CELLS:
            raise ValueError("Excel 表格范围过大，请删除多余行列后上传。")
    finally:
        book.close()
    columns = pd.read_excel(BytesIO(data), engine="openpyxl", nrows=0).columns
    df = pd.read_excel(
        BytesIO(data), engine="openpyxl", nrows=_MAX_ROWS + 1, dtype=station_dtypes(columns)
    )
    df = df.dropna(how="all").reset_index(drop=True)
    _check_shape(df)
    return df


def _detect_multi_col_date(df):
    """检测是否存在 year/month/day/hour 多列组合，返回 (cols, fmt_str) 或 None"""
    col_map = {}
    for c in df.columns:
        cl = c.strip().lower()
        if cl in ("year", "年", "yyyy"):
            col_map["year"] = c
        elif cl in ("month", "月", "mm"):
            col_map["month"] = c
        elif cl in ("day", "日", "dd"):
            col_map["day"] = c
        elif cl in ("hour", "时", "hh"):
            col_map["hour"] = c

    # 至少需要 year + month
    if "year" not in col_map or "month" not in col_map:
        return None

    cols = [col_map["year"], col_map["month"]]
    fmt = "{year}-{month:0>2}"
    if "day" in col_map:
        cols.append(col_map["day"])
        fmt += "-{day:0>2}"
    if "hour" in col_map:
        cols.append(col_map["hour"])
        fmt += " {hour:0>2}:00"

    return cols, fmt


_DATE_PATTERNS = [
    (re.compile(r'^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}'), "ISO 日期时间"),
    (re.compile(r'^\d{4}-\d{2}-\d{2}$'), "ISO 日期"),
    (re.compile(r'^\d{4}/\d{2}/\d{2}[T ]?\d{2}:\d{2}'), "斜线日期时间"),
    (re.compile(r'^\d{4}/\d{2}/\d{2}$'), "斜线日期"),
    (re.compile(r'^\d{12}$'), "紧凑日期时间 YYYYMMDDHHMM"),
    (re.compile(r'^\d{10}$'), "紧凑日期时间 YYYYMMDDHH"),
    (re.compile(r'^\d{8}$'), "紧凑日期 YYYYMMDD"),
]


def _scan_content_pattern(df):
    """扫描所有列的内容，返回 (col_name, 置信度) 或 (None, 0)"""
    best_col, best_score = None, 0
    sample_size = min(30, len(df))

    for c in df.columns:
        # 跳过已经检测过的
        vals = df[c].dropna().head(sample_size).astype(str)
        if len(vals) == 0:
            continue

        matched = 0
        for v in vals:
            v = v.strip().strip("'\"")
            if any(p.search(v) for p, _ in _DATE_PATTERNS):
                matched += 1

        score = matched / len(vals) if len(vals) > 0 else 0
        if score > best_score and score >= 0.6:
            best_score = score
            best_col = c

    return best_col, best_score


def _safe_source_name(name, limit=80) -> str:
    """上传文件名只取可打印字符并截断（SEC-39），避免 Markdown/文档回显污染。"""
    s = "".join(ch for ch in str(name or "") if ch.isprintable()).strip()
    return s[:limit] or "未命名"


def merge_manual_rows(df, manual_df):
    """把手动录入并入现有数据集，按时间与站点去重，可重复调用。

    修复：旧流程每次渲染导入向导都把 session_state 里的全部手动记录重新
    concat 进 df，用户返回上一步再前进就会得到重复行。这里以
    (timestamp, station_id) 为键保留最新一条，重复调用结果不变。
    """
    if manual_df is None or manual_df.empty:
        return df
    from modules.dataset import canonicalize
    if df is None or df.empty:
        merged = canonicalize(manual_df)
    else:
        merged = pd.concat([canonicalize(df), canonicalize(manual_df)], ignore_index=True)
    if "timestamp" in merged.columns:
        subset = ["timestamp"]
        if "station_id" in merged.columns:
            subset.append("station_id")
        merged = merged.drop_duplicates(subset=subset, keep="last")
        merged = merged.sort_values("timestamp")
    else:
        merged = merged.drop_duplicates(keep="last")
    return merged.reset_index(drop=True)


def weather_frame(data, lat, lon):
    if "hourly" not in data:
        return None, "API 返回异常（可能是该位置或时段无数据），请调整参数后重试。"

    hourly = data["hourly"]
    df = pd.DataFrame({
        "timestamp": pd.to_datetime(hourly["time"]),
        "temperature": hourly["temperature_2m"],
        "humidity": hourly["relative_humidity_2m"],
        "pressure": hourly["surface_pressure"],
        "wind_speed": hourly["wind_speed_10m"],
        "wind_direction": hourly["wind_direction_10m"],
        "cloud_cover": hourly["cloud_cover"],
        "precipitation": hourly["precipitation"],
        "weather_code": hourly["weather_code"],
        "visibility": [None] * len(hourly["time"]),
    })

    # 接入边界使用响应单位校验，兼容历史缓存中的 km/h。
    units = data.get("hourly_units") or {}
    wind_unit = units.get("wind_speed_10m", "m/s")
    if wind_unit not in {"m/s", "km/h"}:
        return None, f"API 返回不支持的风速单位：{wind_unit}"
    df["wind_speed"] = pd.to_numeric(df["wind_speed"], errors="coerce")
    if wind_unit == "km/h":
        df["wind_speed"] /= 3.6
    if units.get("cloud_cover", "%") != "%":
        return None, "API 返回不支持的云量单位"
    df["cloud_cover"] = pd.to_numeric(df["cloud_cover"], errors="coerce") / 10.0
    df["station_id"] = f"API({lat:.1f},{lon:.1f})"
    return df, None
