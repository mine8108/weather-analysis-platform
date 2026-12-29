"""Authenticated observation imports, analysis, ERA5 delivery and Word/CSV export."""
from __future__ import annotations

from datetime import date
import json
import logging
import math
from pathlib import Path
import secrets
import time

import pandas as pd
import requests
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.routing import Route

from api.core import download, json_response, reserve_outbound
from api.weather_sources import open_meteo_429_fields
from config import FIELD_LABELS, STANDARD_FIELDS, FIELD_RANGES
from modules import dataset, observation_io as files, warn_rules
from modules.analysis_service import analyze_observations
from modules.data_quality import collect_issues, compute_quality_score, range_check
from modules.observation_validity import analysis_frame, level_note, pressure_level_mask


def require(ok, message="参数格式有误，请检查后重试。"):
    if not ok:
        raise HTTPException(400, message)


async def payload(request):
    body = await request.json()
    require(isinstance(body, dict))
    return body


def number(value, lo=-1e6, hi=1e6):
    try:
        value = float(value)
    except (TypeError, OverflowError, ValueError):
        raise HTTPException(400, "请填写有效数值。") from None
    require(math.isfinite(value) and lo <= value <= hi, f"数值须在 {lo:g} 至 {hi:g} 之间。")
    return value


def dates(start, end):
    try:
        start, end = [date.fromisoformat(str(x)) for x in (start, end)]
    except (ValueError, TypeError):
        raise HTTPException(400, "请填写有效起止日期。") from None
    require(start <= end, "起始日期不能晚于结束日期。")
    return start, end


_DATE_NAMES = {"date", "日期", "年月日", "obs_date", "date_utc", "year_month_day",
               "yyyymmdd", "date_str", "观测日期", "记录日期"}
_CLOCK_NAMES = {"time", "时间", "时刻", "观测时间", "观测时次", "obs_time", "time_str",
                "time_utc", "utc_time", "obs_time_utc", "local_time"}
_HOUR_NAMES = {"hour", "hh", "时"}
_OTHER_TIMES = {"datetime_str", "report_time", "forecast_time", "fcst_time",
                "yyyymmddhh", "unixtime", "timestamps", "date_time"}
_CLOCK = r"\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:[Zz]|[+-]\d{2}:?\d{2})?"


def _time_text(series):
    return series.astype("string").str.strip().str.replace(r"\.0+$", "", regex=True)


def _clock_text(text):
    """Use a consistent HH / HHMM / HHMMSS width across the whole column."""
    numeric = text.str.fullmatch(r"\d{1,6}").fillna(False)
    size = text[numeric].str.len().max() if numeric.any() else 6
    width = 2 if size <= 2 else 4 if size <= 4 else 6
    packed = text.str.zfill(width).str.ljust(6, "0")
    clock = packed.str.slice(0, 2) + ":" + packed.str.slice(2, 4) + ":" + packed.str.slice(4)
    return text.where(text.str.fullmatch(_CLOCK)).where(~numeric, clock)


def _parse_times(df, column):
    """Select the time basis once, before the generic alias mapper runs."""
    names = [c for c in df if dataset.canonical_name(c) == "timestamp"
             or c.lower() in _DATE_NAMES | _CLOCK_NAMES | _OTHER_TIMES]
    # An unnamed spreadsheet index is a fallback only, never the preferred time column.
    primary = [c for c in names if c.lower() not in ("unnamed", "unnamed: 0", "t")]
    date_cols = [c for c in primary if c.lower() in _DATE_NAMES]
    clocks = [c for c in df if c.lower() in _CLOCK_NAMES | _HOUR_NAMES]

    def install(parsed, selected, method):
        # Keep unused candidate columns under unambiguous names when a user selects one.
        for c in names:
            if c in selected:
                df.drop(columns=[c], inplace=True)
            elif c in df:
                saved = "原始_" + c
                while saved in df:
                    saved = "_" + saved
                df.rename(columns={c: saved}, inplace=True)
                method += f" · {c} 另存为 {saved}"
        df["timestamp"] = parsed
        return method

    if column == "__sequence__":
        df.attrs[dataset.TIME_FLAG] = "sequence"
        today = pd.Timestamp.now("Asia/Shanghai").tz_localize(None).normalize()
        return install(pd.date_range(today, periods=len(df), freq="h"), (), "序号时间轴，日期及小时由系统生成")
    if column:
        require(column in df, "没有找到指定的时间列。")
    else:
        if (len(date_cols) == len(clocks) == 1 and set(primary) <= set(date_cols + clocks)
                and _clock_text(_time_text(df[clocks[0]])).notna().any()):
            day, clock = date_cols[0], clocks[0]
            raw_day = _time_text(df[day]).str.replace("[年月]", "-", regex=True).str.replace("日", "")
            dates_only = pd.to_datetime(raw_day, format="mixed", errors="coerce")
            require(pd.api.types.is_datetime64_any_dtype(dates_only)
                    and not isinstance(dates_only.dtype, pd.DatetimeTZDtype)
                    and dates_only.dropna().eq(dates_only.dropna().dt.normalize()).all(),
                    "日期列已含时刻或时区，请使用「指定时间列」选择完整的时间列。")
            values = dates_only.dt.strftime("%Y-%m-%d").astype("string") + " " + _clock_text(_time_text(df[clock]))
            utc = day.lower() in dataset.UTC_TIME_NAMES or clock.lower() in dataset.UTC_TIME_NAMES
            method = f"日期与时刻拼接 · {day} + {clock}" + (" · UTC 转北京时间" if utc else " · 北京时间")
            return install(dataset.local_timestamps(values, utc=utc), (day, clock), method)

        candidates = primary or names or [c for c in df if c.lower() in ("analysis_time", "init_time", "base_time")]
        if len(candidates) > 1:
            # Local and UTC copies can represent the same instants. Compare only
            # complete dates here, never pandas' implicit date for a bare clock.
            first = candidates[0]
            for other in candidates[1:]:
                utc = first.lower() in dataset.UTC_TIME_NAMES
                utc_other = other.lower() in dataset.UTC_TIME_NAMES
                if utc == utc_other and df[first].equals(df[other]):
                    continue
                a, b = _time_text(df[first]), _time_text(df[other])
                same = (a.dropna().str.match(r"\d{4}[-/]").all() and
                        b.dropna().str.match(r"\d{4}[-/]").all() and
                        dataset.local_timestamps(a, utc=utc).equals(dataset.local_timestamps(b, utc=utc_other)))
                require(same, "存在多个可能的时间列，请使用「指定时间列」选择用于分析的完整日期时间列。")
        column = candidates[0] if candidates else None
        parts = files._detect_multi_col_date(df)
        if parts and (not column or column.lower() in _CLOCK_NAMES):
            cols, _ = parts
            keys = ["year", "month"] + ["hour" if c.lower() in _HOUR_NAMES else "day" for c in cols[2:]]
            data = {key: pd.to_numeric(df[col], errors="coerce") for key, col in zip(keys, cols)}
            if "day" not in data:
                df.attrs[dataset.TIME_FLAG] = "date"
                data["day"] = 1
            parsed = pd.to_datetime(data, errors="coerce")
            method = "多列拼接 · " + " / ".join(cols)
            if column:
                require("hour" not in data, "同时存在时刻列和小时列，请先确定一套时间字段。")
                utc = column.lower() in dataset.UTC_TIME_NAMES
                combined = parsed.dt.strftime("%Y-%m-%d").astype("string") + " " + _clock_text(_time_text(df[column]))
                parsed = dataset.local_timestamps(combined, utc=utc)
                method += f" / {column}" + (" · UTC 转北京时间" if utc else "")
            return install(parsed, (column,), method)
        if column is None:
            unknown = [c for c in df if dataset.canonical_name(c) not in STANDARD_FIELDS]
            column, _ = files._scan_content_pattern(df[unknown])
        if column is None:
            return "未识别时间，保留原始行顺序。可指定时间列或选择序号时间轴。"

    utc = column.lower() in dataset.UTC_TIME_NAMES
    method = f"时间列 · {column}" + (" · UTC 转北京时间" if utc else "")
    text = _time_text(df[column])
    if column.lower() == "unixtime":
        parsed = pd.to_datetime(pd.to_numeric(text, errors="coerce"), unit="s", utc=True, errors="coerce")
        method += " · UTC 转北京时间"
    else:
        if text.str.contains("年").any():
            text = text.str.replace("[年月]", "-", regex=True).str.replace("日", " ").str.replace("时", ":").str.replace("分", "")
        # Normalize compact dates row by row. A majority format must not hide
        # clock-only rows or erase the precision of YYYYMMDDHHMM stamps.
        compact = text.str.fullmatch(r"\d{8}(?:\d{2}){0,3}").fillna(False)
        if compact.any():
            packed = text[compact].str.ljust(14, "0")
            text = text.where(~compact, packed.str.replace(
                r"(\d{4})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})", r"\1-\2-\3 \4:\5:\6", regex=True))
        clock = text.str.fullmatch(_CLOCK).fillna(False) | text.str.fullmatch(r"\d{1,6}").fillna(False)
        if clock.any():
            today = pd.Timestamp.now("UTC" if utc else "Asia/Shanghai").strftime("%Y-%m-%d ")
            text = text.where(~clock, today + _clock_text(text[clock]))
            df.attrs[dataset.TIME_FLAG] = "date" if clock.all() else "mixed"
        parsed = dataset.local_timestamps(text, utc=utc)
    return install(parsed, (column,), method)


def parse_file(data: bytes, filename: str, time_column=None):
    """Return a normalized frame and the detected time convention, with no global data cache."""
    require(0 < len(data) <= files._MAX_UPLOAD_BYTES, "请选择不超过 20 MiB 的非空文件。")
    suffix = Path(filename or "").suffix.lower()
    require(suffix in (".csv", ".txt", ".xlsx"), "仅支持 CSV、TXT 和 XLSX 文件。")
    try:
        frame = files.read_excel_content(data) if suffix == ".xlsx" else files._read_csv_content(data)
        require(not frame.empty, "文件中没有观测记录。")
        frame.columns = [str(c).strip() for c in frame]
        require(frame.columns.is_unique, "存在重复列名，请先为各列设置不同的名称。")
        dataset.recover_time_basis(frame)
        method = _parse_times(frame, time_column)
        if dataset.time_note(frame) and time_column != "__sequence__":
            method += " · " + dataset.time_note(frame)
        if "timestamp" in frame:
            require(frame.timestamp.notna().any(), "无法解析时间，请填写正确的时间列名，或使用序号时间轴。")
            # Keep the selected time first in the upload preview and exported CSV.
            if frame.columns[0] != "timestamp":
                frame = frame[["timestamp", *[c for c in frame if c != "timestamp"]]]
        df = dataset.canonicalize(frame)
        if "timestamp" in df:
            df = df.sort_values("timestamp", kind="stable", ignore_index=True)
            method += f" · 有效 {df.timestamp.count():,}/{len(df):,} 条"
        files._check_shape(df)
        return df, method
    except dataset.ColumnConflict as exc:
        raise HTTPException(400, str(exc)) from None
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(400, "请检查文件格式和时间列。文件最多 20 万行、200 列、200 万个单元格，XLSX 解压后限 50 MiB。") from exc


def fetch_history(session, lat, lon, start, end, kind="weather"):
    """Retrieve one bounded, quota-accounted Open-Meteo historical series."""
    lat, lon = number(lat, -90, 90), number(lon, -180, 180)
    start, end = dates(start, end)
    require(((end - start).days + 1) * 24 <= files._MAX_ROWS, "逐小时记录超过 20 万条，请分段获取。")
    require(kind in ("weather", "air"))
    weather = kind == "weather"
    url = ("https://archive-api.open-meteo.com/v1/archive" if weather
           else "https://air-quality-api.open-meteo.com/v1/air-quality")
    aq = {"pm2_5": "pm25", "pm10": "pm10", "sulphur_dioxide": "so2", "nitrogen_dioxide": "no2"}
    params = dict(latitude=lat, longitude=lon, start_date=start.isoformat(), end_date=end.isoformat(),
                  timezone="Asia/Shanghai", hourly=",".join(aq))
    if weather:
        params.update(wind_speed_unit="ms", hourly="temperature_2m,relative_humidity_2m,surface_pressure,wind_speed_10m,wind_direction_10m,cloud_cover,precipitation,weather_code")
    started = time.monotonic()
    reserve_outbound(session)
    try:
        with requests.get(url, params=params, stream=True, timeout=(5, 30), allow_redirects=False) as resp:
            if resp.status_code != 200:
                if resp.status_code == 429:
                    logging.getLogger(__name__).warning(
                        "weather provider=Open-Meteo status=429 category=http elapsed_ms=%d operation=history_%s %s",
                        (time.monotonic() - started) * 1000, kind, open_meteo_429_fields(resp))
                raise HTTPException(502, "数据源暂时不可用，请检查地点和日期后重试。")
            raw = bytearray()
            for chunk in resp.iter_content(65536):
                raw.extend(chunk)
                if len(raw) > 5 * 1024 * 1024:
                    raise HTTPException(413, "数据量过大，请缩短日期范围。")
            data = json.loads(raw)
        if weather:
            df, error = files.weather_frame(data, lat, lon)
            if error or df is None:
                raise ValueError
        else:
            hourly = data["hourly"]
            df = pd.DataFrame({"timestamp": pd.to_datetime(hourly["time"]),
                               **{dst: hourly[src] for src, dst in aq.items() if hourly.get(src) is not None}})
        if df.empty or df.timestamp.duplicated().any() or not df.drop(columns=["timestamp", "station_id"], errors="ignore").notna().any().any():
            raise ValueError
        return df
    except (requests.RequestException, TypeError, ValueError, KeyError, AttributeError) as exc:
        raise HTTPException(502, "未获得有效的逐时资料，请检查日期、地点或稍后重试。") from exc


def _summary(df, source, method=""):
    require(df is not None and not df.empty, "请先导入数据。")
    issues = collect_issues(df)
    if dataset.time_note(df):
        method = " · ".join(filter(None, [method or dataset.time_note(df), "不用于时段预警和预报检验"]))
    method = " · ".join(filter(None, [method, level_note(pressure_level_mask(df))]))
    return dict(source=source, method=method, rows=len(df), columns=list(df),
                known=[col for col in df if col in STANDARD_FIELDS or col == "no2"],
                missing=round(100 * df.isna().sum().sum() / df.size, 2), issues=issues,
                score=compute_quality_score(df, issues), preview=df.head(20))


def _import(session, data):
    kind = data.get("kind")
    method = ""
    append = False
    if kind == "undo":
        if (type(data.get("expectedRevision")) is not int or data["expectedRevision"] != session.revision
                or "obs_previous" not in session.state):
            raise HTTPException(409, "工作区已变更或没有可恢复的数据，请刷新后核对。")
        df, source, method_info = session.state["obs_previous"]
        if method_info and method_info[0] == source:
            method = method_info[1]
    elif kind == "file":
        df, method = parse_file(data["content"], data["filename"], data["column"])
        source = files._safe_source_name(data["filename"])
    elif kind == "manual":
        if "expectedRevision" in data and (type(data["expectedRevision"]) is not int
                                           or data["expectedRevision"] != session.revision):
            raise HTTPException(409, "当前数据集已变动，请重新预览后再追加。")
        rows = data.get("rows")
        require(isinstance(rows, list) and 0 < len(rows) <= files._MAX_ROWS, "请填写观测记录。")
        records = []
        for row in rows:
            require(isinstance(row, dict) and row.get("timestamp"), "请填写每条记录的时间。")
            record = {"timestamp": str(row["timestamp"])[:40]}
            try:
                date.fromisoformat(record["timestamp"][:10])
            except ValueError:
                raise HTTPException(400, "手动录入需要完整的年月日和时刻。") from None
            for key in (*FIELD_RANGES, "weather_code", "wind_direction"):
                if row.get(key) not in (None, ""):
                    limit = {"humidity": 100, "wind_direction": 360, "cloud_cover": 10, "weather_code": 99}.get(key)
                    value = number(row[key], 0, limit) if limit else number(row[key])
                    if key == "weather_code":
                        require(value.is_integer(), "天气码应为整数。")
                    record[key] = value
            if row.get("station_id") is not None:
                station = str(row["station_id"]).strip()
                require(len(station) <= 80 and station.isprintable(), "站号应不超过 80 个可打印字符。")
                if station:
                    record["station_id"] = station
            records.append(record)
        manual = dataset.canonicalize(pd.DataFrame(records))
        require(pd.api.types.is_datetime64_any_dtype(manual.timestamp) and not manual.timestamp.isna().any(),
                "存在无效时间，请检查后提交。")
        append = data.get("append") is True and session.df is not None
        previous = session.df if append else None
        if any(frame is not None and "station_id" in frame
               for frame in (previous, manual)):
            require("station_id" in manual and manual.station_id.notna().all(),
                    "数据中含有站号，请为每条手动记录填写站号，避免覆盖其他站点。")
        try:
            df, plan = files.plan_manual_merge(previous, manual)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        source = session.source if append else "手动录入"
        method = (f"新增 {plan['added']} 条，更新 {plan['replaced']} 条，保留原记录 {plan['unchanged']} 条"
                  + (f" · 本批重复 {plan['duplicates']} 条，各要素以最后填写的值为准" if plan["duplicates"] else ""))
    elif kind in ("weather", "air", "both"):
        args = [data.get(key) for key in ("lat", "lon", "start", "end")]
        df = fetch_history(session, *args, "weather" if kind == "both" else kind)
        if kind == "both":
            air = fetch_history(session, *args, "air")
            df = df.merge(air, how="left", on="timestamp", validate="1:1")
        source = f"Open-Meteo · {float(args[0]):.3f}°, {float(args[1]):.3f}°"
        method = "北京时间逐小时资料"
        if kind != "air":
            method += " · 此渠道未提供能见度，无法据此判定雾、霾"
        if kind != "weather":
            method += " · NO₂ 单独记录，不代替 NOx"
    else:
        raise HTTPException(400, "请选择导入来源。")
    try:
        files._check_shape(df)
    except ValueError as exc:
        raise HTTPException(400, "合并后的数据量超过上限，请分批导入。") from exc
    if kind == "manual" and data.get("preview") is True:
        return json_response(dict(plan, revision=session.revision))
    summary = _summary(df, source, method)
    session.adopt(df, source, remember=kind != "undo")
    if not append:
        session.state.pop("dataset_id", None)
    session.state["obs_method"] = (session.source, method)
    return json_response(summary)


async def import_observations(request):
    if request.headers.get("content-type", "").startswith("multipart/form-data"):
        async with request.form(max_files=1, max_fields=3, max_part_size=files._MAX_UPLOAD_BYTES) as form:
            file = form.get("file")
            require(hasattr(file, "read"), "请先选择文件。")
            body = dict(kind="file", content=await file.read(files._MAX_UPLOAD_BYTES + 1),
                        filename=file.filename or "", column=str(form.get("column", "")).strip())
    else:
        body = await payload(request)
        require(body.get("kind") != "file")
    return await run_in_threadpool(_import, request.state.session, body)


async def quality(request):
    s = request.state.session
    source, method = s.state.get("obs_method", (None, ""))
    if request.method == "POST":
        body = await payload(request)
        require(s.df is not None, "请先导入数据。")
        return await run_in_threadpool(lambda: json_response({"rows": len(_filtered(s, body))}))
    return await run_in_threadpool(lambda: json_response(_summary(s.df, s.source, method if s.source == source else "")))


async def template(request):
    path = Path(__file__).resolve().parents[1] / "templates" / "data_template.csv"
    return download(path.read_bytes(), "气象数据模板.csv", "text/csv")


async def era_catalog(request):
    from modules import era5_guide as era
    products = {label: dict(meta, years=era.available_years(label),
                            latest=era.latest_date(label).isoformat())
                for label, meta in era.ERA5_PRODUCTS.items()}
    return json_response(dict(products=products, presets=era.PRESETS, groups=era.GROUP_ORDER,
                              scales=era.SCALES, levels=era.PRESSURE_LEVELS, years=era.available_years(),
                              days=era._ALL_DAYS, times=era._ALL_HOURS))


def _era(body):
    from modules import era5_guide as era
    product = body.get("product")
    require(isinstance(product, str) and product in era.ERA5_PRODUCTS, "请选择有效的 ERA5 产品。")
    meta = era.ERA5_PRODUCTS[product]

    def picks(key, options, label, default=None):
        values = body.get(key, default)
        require(isinstance(values, list) and 0 < len(values) <= len(options)
                and all(isinstance(x, str) and x in options for x in values),
                f"请至少选择一项有效的{label}。")
        return list(dict.fromkeys(values))

    variables = picks("variables", meta["variables"], "变量")
    fixed = all(meta["variables"][v]["invariant"] for v in variables)
    by_hour = body.get("byHour", False)
    require(isinstance(by_hour, bool) and (not by_hour or product == era.MONTHLY),
            "仅 ERA5-Land 月均值支持按小时分别求月均。")
    if fixed:
        data = era.build_payload(product, [], [], variables)
    else:
        years = picks("years", list(map(str, era.available_years(product))), "年份")
        months = picks("months", list(map(str, range(1, 13))), "月份")
        levels = picks("levels", era.PRESSURE_LEVELS, "气压层") if meta["type"] == "pressure" else []
        days = times = None
        if meta["allow_day"]:
            days = picks("days", era._ALL_DAYS, "日期", era._ALL_DAYS)
        else:
            require(not body.get("days"), "月均值无需选择日期。")
        if meta["allow_day"] or by_hour:
            times = picks("times", era._ALL_HOURS, "UTC 时次", era._ALL_HOURS)
        else:
            require(body.get("times") in (None, [], ["00:00"]), "整月平均仅接受 00:00。")
        area = body.get("area")
        require(isinstance(area, list) and len(area) == 4)
        box = [number(x, -limit, limit) for x, limit in zip(area, [90, 180, 90, 180])]
        data = era.build_payload(product, years, months, variables, levels, box,
                                 days=days, times=times, by_hour=by_hour)
    problems = era.validate_payload(product, data)
    require(not problems, "。".join(problems))
    try:
        batches = era.request_batches(product, data)
    except ValueError as err:
        raise HTTPException(400, str(err)) from None
    counts = [era.field_count(part) for part in batches]
    require(max(counts) <= meta["field_limit"], "单批字段数超限，请缩短时段或减少变量和层次。")
    if body.get("zip"):
        return download(era.build_script_pack(product, data, batches), "era5_download_pack.zip", "application/zip")
    return json_response(dict(count=sum(counts), limit=meta["field_limit"], largest=max(counts),
                              batches=len(batches), warnings=era.plan_warnings(product, data, batches),
                              preview=era._payload_preview(batches[0]), selection=era._payload_preview(data)))


async def era_request(request):
    return await run_in_threadpool(_era, await payload(request))


FIELDS = ("precipitation", "temperature", "pressure", "sea_level_pressure", "humidity", "wind_speed", "visibility",
          "cloud_cover", "so2", "nox", "no2", "tsp", "pm25", "pm10")
LABELS = dict(FIELD_LABELS, no2="NO₂ (μg/m³)")


def _filtered(session, body):
    df = session.df
    station = body.get("focus")
    if station and df is not None:
        require(isinstance(station, str) and "station_id" in df, "站点选择无效。")
        df = df.loc[df.station_id == station]
        require(not df.empty, "没有找到指定站点。")
    selected = body.get("range")
    if df is None or df.empty or not selected:
        return df
    require(isinstance(selected, list) and len(selected) == 2 and "timestamp" in df)
    start, end = dates(*selected)
    times = pd.to_datetime(df.timestamp, errors="coerce")
    # Match calendar dates including subsecond observations at the very end of a day.
    mask = times.dt.normalize().between(pd.Timestamp(start), pd.Timestamp(end))
    require(mask.any(), "这个日期范围没有观测记录，请重新选择。")
    return df.loc[mask].copy()


def _numeric(df):
    return analysis_frame(df)


def _thresholds(data):
    defaults = warn_rules.default_custom()
    require(isinstance(data, dict))
    for group, levels in defaults.items():
        values = data.get(group, {})
        require(isinstance(values, dict))
        for key, default in levels.items():
            value = number(values.get(key, default), -100 if group in ("high_temp", "frost") else 0, 100000)
            if group == "thunder":
                require(1 <= value <= 24 and value.is_integer(), "雷电窗口须为 1 至 24 的整数小时。")
            levels[key] = value
        if group != "rainstorm":
            order = [levels[k] for k in ("蓝色", "黄色", "橙色", "红色") if k in levels]
            require(order == sorted(order, reverse=group in ("fog", "frost", "haze")),
                    "请按蓝、黄、橙、红等级设置阈值，高温与风速递增，能见度与霜冻温度递减。")
    return defaults


async def thresholds(request):
    session = request.state.session
    if request.method == "POST":
        session.state["_custom_thresholds"] = _thresholds(await payload(request))
        session.state.pop("obs_preview", None)
    return json_response(session.state.get("_custom_thresholds") or warn_rules.default_custom())


def _analyze(session, df, *, prepared=None, issues=None):
    from modules.analyzer import generate_advice
    with warn_rules.threshold_context(session.state.get("_custom_thresholds")):
        analysis = analyze_observations(df, prepared=prepared, issues=issues)
    custom = session.state.get("_custom_thresholds")
    if custom and custom != warn_rules.default_custom():
        names = {"high_temp": "高温 ℃", "gale": "大风 m/s", "fog": "大雾 m", "rainstorm": "暴雨 mm",
                 "haze": "霾 m", "frost": "霜冻 ℃", "thunder": "雷电窗口 h"}
        defaults = warn_rules.default_custom()
        changes = [f"{names[group]} {key if key != 'hours' else ''} {value:g}"
                   for group, rules in custom.items() for key, value in rules.items()
                   if value != defaults[group][key]]
        analysis["notes"].append("本次使用的自定义阈值为 " + "、".join(changes))
    public, agri = generate_advice(analysis["warnings"], observation=True)
    analysis.update(public=public, agriculture=agri)
    return analysis


def _charts(session, body):
    from modules import visualizer as viz
    from modules.chart_theme import apply
    from modules.design_tokens import chart_theme_context, color_value
    from config import get_beaufort_level, get_dominant_wind_direction

    filtered = _filtered(session, body)
    require(filtered is not None and not filtered.empty, "请先导入数据。")
    df = _numeric(filtered)
    choices = {f: LABELS[f] for f in FIELDS if f in df and df[f].notna().any()}
    mode = body.get("mode", "dashboard")
    require(mode in ("dashboard", "wind", "relation", "stats", "hist", "air", "dual"), "未知的图表类型。")
    figures, tables, notes = [], [], []
    scope = level_note(pressure_level_mask(filtered))
    if scope:
        notes.append(scope)
    issues = (collect_issues if mode == "dashboard" else range_check)(filtered, prepared=df)
    for issue in issues:
        if issue.get("excluded"):
            notes.append(f'{issue["field"]} · {issue["detail"]}')
    out = dict(rows=len(df), fields=choices, figures=figures, tables=tables, notes=notes)
    dark = body.get("dark") is True

    def chart(fig):
        if fig is not None and fig.data:
            figures.append(json.loads(apply(fig, dark=dark).to_json()))

    def tab(title, data):
        tables.append(dict(title=title, data=data))

    from html import escape

    def add_group_chart(fig, label):
        if fig is not None and len(groups) > 1:
            fig.update_layout(title_text=f"{fig.layout.title.text} · {escape(label)}")
        chart(fig)

    groups = viz.observation_groups(df) if mode != "air" else []
    group_hint = (f"一次最多显示 {viz.MAX_GROUPS} 组站点与层次。"
                  "请在筛选范围内填写站号或先缩小资料范围。")
    if mode in ("dashboard", "wind", "relation", "stats", "dual"):
        if "timestamp" in df and df.timestamp.isna().any():
            notes.append("缺少有效时间的记录不参加时段聚合。有时间轴时，时序图只展示时间有效的记录。")
        if len(df) > 3000:
            notes.append("时间曲线按站点和层次分配显示点，保留首尾和极值。均值与统计在抽稀前计算。")

    with chart_theme_context(dark):
        if mode not in ("stats", "air", "dual") and not groups:
            notes.append(group_hint)
            if mode == "dashboard":
                out["analysis"] = _analyze(session, filtered, prepared=df, issues=issues)
        elif mode == "dashboard":
            keys = ("temperature", "pressure", "humidity", "wind_speed")
            missing = [LABELS[k] for k in keys if k not in choices
                       and not (k == "pressure" and "sea_level_pressure" in choices)]
            if missing:
                notes.append("看板缺少 " + "、".join(missing))
            if len(missing) < len(keys):
                chart(viz.dashboard_view(df))
            if "temperature" in choices and any(len(g) >= 5 for _, g in groups):
                notes.append("气温虚线为同站同层最近 5 个样本的滑动均温，至少需要 3 个有效值。")
            if "pressure" in choices and "sea_level_pressure" in choices:
                notes.append("气压面板中，实线为气压，点线为海平面气压。")
            out["analysis"] = _analyze(session, filtered, prepared=df, issues=issues)
        elif mode == "wind":
            if len(groups) > 4:
                notes.append("风玫瑰图一次最多展示 4 组站点与层次，请缩小范围查看。")
            for name, group in groups:
                if len(groups) <= 4:
                    add_group_chart(viz.wind_rose_chart(group), name)
                prefix = name + " · " if len(groups) > 1 else ""
                if "wind_speed" in choices and group.wind_speed.notna().any():
                    mean = group.wind_speed.mean()
                    level, scale = get_beaufort_level(round(float(mean), 1))
                    notes.append(f"{prefix}平均风速 {mean:.1f} m/s · {scale}（{level} 级）")
                if "wind_direction" in group and group.wind_direction.between(0, 360).any():
                    wd = group.wind_direction[group.wind_direction.between(0, 360)]
                    direction, freq, count = get_dominant_wind_direction(wd)
                    notes.append(f"{prefix}主导风向 {direction} · {count}/{len(wd)}（{freq:.1%}）。")
            if figures:
                notes.append("风玫瑰图半径为风向和风速均有效的样本频次。")
            if "wind_speed" in choices:
                chart(viz.time_series_chart(df, "wind_speed", "风速时间序列", color_value("wind_color"), "风速", "m/s"))
        elif mode == "relation":
            if len(groups) <= 4:
                for name, group in groups:
                    add_group_chart(viz.scatter_matrix(group), name)
                    add_group_chart(viz.correlation_heatmap(group), name)
                    corr = viz._get_corr_matrix(group)
                    if corr is not None:
                        prefix = name + " · " if len(groups) > 1 else ""
                        notes.extend(prefix + line for line in viz.correlation_notes(corr))
            else:
                notes.append("散点矩阵和相关系数一次最多展示 4 组站点与层次，请缩小范围查看。")
            field = body.get("field") or next(iter(choices), None)
            if field:
                require(isinstance(field, str) and field in choices)
                chart(viz.time_series_chart(df, field, choices[field], color_value("primary"), choices[field]))
        elif mode == "stats":
            if choices and not groups:
                notes.append(group_hint)
            for name, group in groups if choices else []:
                summary = group[list(choices)].describe().round(2)
                summary.index = ["总数", "均值", "标准差", "最小值", "25%分位", "中位数", "75%分位", "最大值"]
                title = "要素统计" + (" · " + name if len(groups) > 1 else "")
                tab(title, summary.rename(columns=choices).rename_axis("统计量").reset_index())
            if choices and (len(groups) > 1 or ("station_id" in df and df.station_id.nunique() > 1)):
                selected = None
                if "station_id" in df and df.station_id.nunique() > 1:
                    stations = sorted(df.station_id.dropna().unique().tolist())
                    out["stations"] = stations
                    selected = body.get("stations", stations[:12])
                    require(isinstance(selected, list) and len(selected) <= len(stations)
                            and all(isinstance(x, str) and x in stations for x in selected))
                    selected = out["selected"] = list(dict.fromkeys(selected))
                field = body.get("field") or next(iter(choices))
                require(isinstance(field, str) and field in choices)
                if selected == []:
                    notes.append("请至少选择一个站点。")
                else:
                    fig, rows = viz.station_summary(df, selected, field)
                    chart(fig)
                    if fig is None:
                        notes.append(f"请减少所选站点，最多可对比 {viz.MAX_GROUPS} 组站点与层次。")
                    elif rows:
                        tab("站点统计 · " + choices[field], rows)
        elif mode == "hist":
            selected = body.get("fields", list(choices)[:1])
            require(isinstance(selected, list) and len(selected) <= len(choices)
                    and all(isinstance(key, str) and key in choices for key in selected))
            chart(viz.distribution_histogram(df, list(dict.fromkeys(selected))))
        elif mode == "air":
            fig, rows = viz.pollution_summary(df)
            chart(fig)
            if rows:
                tab("污染物统计与日均筛查", rows)
                notes.append(viz.POLLUTION_NOTE)
            elif any(key in choices for key in ("pm25", "pm10", "so2", "no2", "nox")):
                notes.append("空气质量图一次最多比较 30 组站点和层次，请先缩小范围或选择站点。")
            else:
                notes.append("没有可用的 PM2.5、PM10、SO₂、NO₂ 或 NOx 浓度。")
        elif mode == "dual":
            if "timestamp" in df and choices:
                fields = list(choices) + [None, None]
                left, right = body.get("left", fields[0]), body.get("right", fields[1])
                agg = body.get("agg")
                require(agg in (None, "3h", "6h", "12h", "1D"))
                require(all(key is None or (isinstance(key, str) and key in choices) for key in (left, right)))
                require(left != right, "请至少选择一个要素，左右轴不能重复。")
                if agg and "station_id" in df and df.station_id.nunique() > 1:
                    stations = sorted(df.station_id.dropna().unique().tolist())
                    out["dualStations"] = stations
                    station = body.get("station", "")
                    require(isinstance(station, str) and (not station or station in stations))
                    if station:
                        df = df.loc[df.station_id == station]
                        groups = viz.observation_groups(df)
                        notes.append(f"仅聚合站点 {station} 的数据。")
                if agg:
                    require(df.timestamp.notna().any() and (df.timestamp.max() - df.timestamp.min()).days <= 36525,
                            "聚合需要有效且跨度不超过 100 年的时间轴。")
                    notes.append("按站点和层次分别聚合。降水为有效记录小计，其他要素取平均。缺站号或同组重复时刻不参与聚合。")
                if not groups:
                    notes.append(group_hint)
                else:
                    chart(viz.precipitation_timeline(df, (left, right, agg)))
            else:
                notes.append("双轴图需要时间列和至少一个有效数值要素。")
    return json_response(out)


async def charts(request):
    return await run_in_threadpool(_charts, request.state.session, await payload(request))


def _export(session, body):
    from modules.report.base import export_data_csv
    from modules.report.preview import preview_html
    from modules.reporter import export_report_word
    from modules.nwp.time_window import forecast_export_frame

    action = body.get("action")
    frame = _filtered(session, body)
    forecast = session.state.get("fc_df")
    context = session.state.get("fc_result_context")
    has_obs = frame is not None and not frame.empty
    has_fc = forecast is not None and not forecast.empty
    if action == "observations":
        require(has_obs, "请先导入观测数据。")
        return download(export_data_csv(frame), "筛选观测数据.csv", "text/csv")
    if action == "forecast":
        require(has_fc, "请先生成预报。")
        if context:
            forecast = forecast_export_frame(context)
        return download(export_data_csv(forecast), "逐时预报.csv", "text/csv")
    if action == "word":
        previous = session.state.get("obs_preview")
        require(previous and previous["token"] == body.get("token"), "预览已更新，请重新生成。")
        return download(previous["doc"], "气象分析报告.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
    require(action == "preview")
    if not (has_obs or has_fc):
        return json_response({"empty": True})
    style = body.get("style", "professional")
    require(style in ("professional", "plain"))
    # CSV is intentionally returned above from the original observations.
    # Word, charts and events must all use the same per-cell exclusions.
    prepared = _numeric(frame)
    assessment = _analyze(session, frame, prepared=prepared)
    fc, indices = None, None
    forecast_count = len(forecast) if has_fc else 0
    if has_fc and context:
        from api.forecast import assess_forecast
        current = (session.state.get("fc_extra") or {}).get("current")
        fc, indices, *_ = assess_forecast(context, current, session.state.get("_custom_thresholds", {}))
        forecast = forecast_export_frame(context)
        forecast.attrs["requested_at"] = context.get("requested_at")
        forecast.attrs["instant_range"] = (context["data"].timestamp.min(), context["data"].timestamp.max())
    elif has_fc:
        from modules.nwp.calc import _analyze_forecast
        with warn_rules.threshold_context(session.state.get("_custom_thresholds")):
            fc = _analyze_forecast(forecast)
        indices = session.state.get("life_indices")
    source = session.source if has_obs else ""
    if body.get("focus"):
        source += " · 站点 " + files._safe_source_name(body["focus"])
    notes = assessment["notes"] if has_obs else []
    doc = export_report_word(prepared, assessment["warnings"], assessment["score"], source,
                             forecast_df=forecast, forecast_analysis=fc, plain_language=style == "plain",
                             life_indices=indices, analysis_notes=notes, observations_prepared=True)
    if not doc:
        raise HTTPException(500, "生成 Word 报告失败。")
    token = secrets.token_urlsafe(24)
    html = preview_html(doc)
    session.state["obs_preview"] = dict(doc=doc, token=token)
    return json_response(dict(token=token, preview=html, obsRows=len(frame) if has_obs else 0,
                              fcRows=forecast_count, rainTail=bool(has_fc and len(forecast) > forecast_count),
                              notes=notes))


async def export(request):
    return await run_in_threadpool(_export, request.state.session, await payload(request))


routes = [
    Route("/api/observations/import", import_observations, methods=["POST"]),
    Route("/api/observations/quality", quality, methods=["GET", "POST"]),
    Route("/api/observations/template", template),
    Route("/api/observations/era5", era_catalog),
    Route("/api/observations/era5", era_request, methods=["POST"]),
    Route("/api/observations/thresholds", thresholds, methods=["GET", "POST"]),
    Route("/api/observations/charts", charts, methods=["POST"]),
    Route("/api/observations/export", export, methods=["POST"]),
]
