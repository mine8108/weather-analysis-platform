"""Authenticated observation imports, analysis, ERA5 delivery and Word/CSV export."""
from __future__ import annotations

from datetime import date
import json
import logging
import math
from pathlib import Path
import secrets
import time

import numpy as np
import pandas as pd
import requests
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.routing import Route

from api.core import download, json_response, reserve_outbound
from api.weather_sources import open_meteo_429_fields
from config import FIELD_LABELS, STANDARD_FIELDS, FIELD_RANGES, FIELD_ALIASES, LIMIT_STANDARD_LABEL
from modules import dataset, observation_io as files, warn_rules
from modules.analysis_service import analyze_observations
from modules.data_quality import collect_issues, compute_quality_score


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


def _parse_times(df, column):
    if column == "__sequence__":
        df.attrs[dataset.TIME_FLAG] = "sequence"
        df["timestamp"] = pd.date_range(pd.Timestamp.now("Asia/Shanghai").tz_localize(None).normalize(), periods=len(df), freq="h")
        return "序号时间轴，日期及小时由系统生成"
    if column:
        require(column in df, "没有找到指定的时间列。")
    else:
        aliases = {k.lower() for k, v in FIELD_ALIASES.items() if v == "timestamp"}
        aliases.update("datetime_str report_time forecast_time fcst_time analysis_time init_time obs_date time_utc date_utc local_time datetime_utc utc_time year_month_day yyyymmdd yyyymmddhh date_str time_str unixtime timestamps date_time obs_time_utc base_time".split())
        column = next((c for c in df if c.lower() in aliases), None)
        if column is None:
            parts = files._detect_multi_col_date(df)
            if parts:
                cols, _ = parts
                names = ["year", "month"]
                names.extend("hour" if c.lower() in ("hour", "时", "hh") else "day" for c in cols[2:])
                data = {name: pd.to_numeric(df[col], errors="coerce") for name, col in zip(names, cols)}
                if "day" not in data:
                    df.attrs[dataset.TIME_FLAG] = "date"
                    data["day"] = 1
                df["timestamp"] = pd.to_datetime(data, errors="coerce")
                return "多列拼接 · " + " / ".join(cols)
            column, _ = files._scan_content_pattern(df)
        if column is None:
            return "未识别时间，保留原始行顺序。可指定时间列或选择序号时间轴。"

    series = df[column]
    method = f"时间列 · {column}"
    text = series.astype("string").str.strip().str.replace(r"\.0+$", "", regex=True)
    sample = text.dropna().head(60)
    # Mixed date/time-only columns also get a date assigned by pandas.
    if text.str.fullmatch(r"\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?").any():
        df.attrs[dataset.TIME_FLAG] = "date"
    if column.lower() == "unixtime":
        parsed = pd.to_datetime(pd.to_numeric(series, errors="coerce"), unit="s", utc=True, errors="coerce")
    elif len(sample) and sample.str.fullmatch(r"\d{8}(?:\d{2}){0,3}").mean() >= 0.6:
        fmt = {8: "%Y%m%d", 10: "%Y%m%d%H", 12: "%Y%m%d%H%M", 14: "%Y%m%d%H%M%S"}
        parsed = pd.to_datetime(text, format=fmt.get(int(sample.str.len().mode().iloc[0]), "mixed"), errors="coerce")
    elif len(sample) and sample.str.fullmatch(r"(?:\d{1,6}|\d{1,2}:\d{2}(?::\d{2})?)").all():
        # Numeric CSV inference drops leading zeros. Infer HH / HHMM / HHMMSS
        # from the whole numeric column, never from the length of a single cell.
        numeric = text.str.fullmatch(r"\d{1,6}").fillna(False)
        size = text[numeric].str.len().max() if numeric.any() else 6
        width = 2 if size <= 2 else 4 if size <= 4 else 6
        clock = text.str.replace(r"^(\d{1,2}:\d{2})$", r"\1:00", regex=True).str.replace(":", "", regex=False)
        clock = clock.where(~numeric, text.str.zfill(width).str.ljust(6, "0"))
        parsed = pd.to_datetime(pd.Timestamp.now("Asia/Shanghai").strftime("%Y-%m-%d ") + clock.str.zfill(6),
                                format="%Y-%m-%d %H%M%S", errors="coerce")
        df.attrs[dataset.TIME_FLAG] = "date"
        method += " · 仅提供时刻，日期由系统补齐"
    else:
        if sample.str.contains("年").any():
            text = text.str.replace("[年月]", "-", regex=True).str.replace("日", " ").str.replace("时", ":").str.replace("分", "")
        # Canonicalize per-row mixed UTC offsets and local datetimes together.
        parsed = dataset.canonicalize(pd.DataFrame({"timestamp": text}))["timestamp"]
        if not pd.api.types.is_datetime64_any_dtype(parsed):
            parsed = pd.to_datetime(text, format="mixed", errors="coerce")
    df["timestamp"] = parsed
    return method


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
        method = _parse_times(frame, time_column)
        if "timestamp" in frame:
            require(frame.timestamp.notna().any(), "无法解析时间，请填写正确的时间列名，或使用序号时间轴。")
            # Canonicalization keeps the first alias. Prefer our parsed values
            # to the original column, especially for compact numeric dates.
            if frame.columns[0] != "timestamp":
                frame = frame[["timestamp", *[c for c in frame if c != "timestamp"]]]
        df = dataset.canonicalize(frame)
        if "timestamp" in df:
            df = df.sort_values("timestamp", kind="stable", ignore_index=True)
            method += f" · 有效 {df.timestamp.count():,}/{len(df):,} 条"
        files._check_shape(df)
        return df, method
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
                               **{dst: hourly.get(src) for src, dst in aq.items()}})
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
    return dict(source=source, method=method, rows=len(df), columns=list(df),
                known=[col for col in df if col in STANDARD_FIELDS or col == "no2"],
                missing=round(100 * df.isna().sum().sum() / df.size, 2), issues=issues,
                score=compute_quality_score(df, issues), preview=df.head(20))


def _import(session, data):
    kind = data.get("kind")
    method = ""
    append = False
    if kind == "file":
        df, method = parse_file(data["content"], data["filename"], data["column"])
        source = files._safe_source_name(data["filename"])
    elif kind == "manual":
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
            if row.get("station_id"):
                record["station_id"] = files._safe_source_name(row["station_id"])
            records.append(record)
        manual = dataset.canonicalize(pd.DataFrame(records))
        require(pd.api.types.is_datetime64_any_dtype(manual.timestamp) and not manual.timestamp.isna().any(),
                "存在无效时间，请检查后提交。")
        append = data.get("append") is True and session.df is not None
        df = files.merge_manual_rows(session.df if append else None, manual)
        if append:
            dataset.inherit_time_basis(df, session.df)
        source = session.source if append else "手动录入"
        method = "按站点与时间合并，重复记录保留最后一条"
    elif kind in ("weather", "air", "both"):
        args = [data.get(key) for key in ("lat", "lon", "start", "end")]
        df = fetch_history(session, *args, "weather" if kind == "both" else kind)
        if kind == "both":
            air = fetch_history(session, *args, "air")
            df = df.merge(air, how="left", on="timestamp", validate="1:1")
        source = f"Open-Meteo · {float(args[0]):.3f}°, {float(args[1]):.3f}°"
        method = "北京时间逐小时资料" + (" · NO₂ 单独记录，不代替 NOx" if kind != "weather" else "")
    else:
        raise HTTPException(400, "请选择导入来源。")
    try:
        files._check_shape(df)
    except ValueError as exc:
        raise HTTPException(400, "合并后的数据量超过上限，请分批导入。") from exc
    summary = _summary(df, source, method)
    session.adopt(df, source)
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


FIELDS = ("precipitation", "temperature", "pressure", "humidity", "wind_speed", "visibility",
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
    if df is None:
        return None
    frame = df.copy(deep=False)
    for key in (*FIELDS, "weather_code", "wind_direction"):
        if key in frame:
            frame[key] = pd.to_numeric(frame[key], errors="coerce").replace([np.inf, -np.inf], np.nan)
    if "timestamp" in frame:
        frame["timestamp"] = pd.to_datetime(frame.timestamp, errors="coerce")
    return frame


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


def _analyze(session, df):
    from modules.analyzer import generate_advice
    note = dataset.time_note(df)
    if note:
        return dict(status="unavailable", score=compute_quality_score(df, collect_issues(df)),
                    warnings=[], public=[], agriculture=[],
                    notes=[note + "，未用于按实际时长判定预警事件。"])
    if df is not None and "station_id" in df and df.station_id.nunique() > 500:
        # Keep large networks available for charts, quality and exports without
        # silently combining unrelated stations in event detection.
        return dict(status="unavailable", score=compute_quality_score(df, collect_issues(df)),
                    warnings=[], public=[], agriculture=[],
                    notes=["站点过多，未逐站判定事件。请在时间范围旁指定单个站号后查看该站事件。"])
    with warn_rules.threshold_context(session.state.get("_custom_thresholds")):
        analysis = analyze_observations(df)
    custom = session.state.get("_custom_thresholds")
    if custom and custom != warn_rules.default_custom():
        names = {"high_temp": "高温 ℃", "gale": "大风 m/s", "fog": "大雾 m", "rainstorm": "暴雨 mm",
                 "haze": "霾 m", "frost": "霜冻 ℃", "thunder": "雷电窗口 h"}
        defaults = warn_rules.default_custom()
        changes = [f"{names[group]} {key if key != 'hours' else ''} {value:g}"
                   for group, rules in custom.items() for key, value in rules.items()
                   if value != defaults[group][key]]
        analysis["notes"].append("本次使用的自定义阈值为 " + "、".join(changes))
    public, agri = generate_advice(analysis["warnings"])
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
    figures, tables, notes = [], [], []
    out = dict(rows=len(df), fields=choices, figures=figures, tables=tables, notes=notes)
    dark = body.get("dark") is True

    def chart(fig):
        if fig is not None and fig.data:
            figures.append(json.loads(apply(fig, dark=dark).to_json()))

    def tab(title, data):
        tables.append(dict(title=title, data=data))

    with chart_theme_context(dark):
        if mode == "dashboard":
            keys = ("temperature", "pressure", "humidity", "wind_speed")
            missing = [LABELS[k] for k in keys if k not in choices]
            if missing:
                notes.append("看板缺少 " + "、".join(missing))
            if len(missing) < len(keys):
                chart(viz.dashboard_view(df))
            out["analysis"] = _analyze(session, filtered)
        elif mode == "wind":
            chart(viz.wind_rose_chart(df))
            if "wind_speed" in choices:
                chart(viz.time_series_chart(df, "wind_speed", "风速时间序列", color_value("wind_color"), "风速", "m/s"))
                mean = df.wind_speed.mean()
                level, name = get_beaufort_level(round(float(mean), 1))
                notes.append(f"平均风速 {mean:.1f} m/s · {name}（{level} 级）")
            if "wind_direction" in df and df.wind_direction.between(0, 360).any():
                wd = df.wind_direction[df.wind_direction.between(0, 360)]
                direction, freq, count = get_dominant_wind_direction(wd)
                notes.append(f"主导风向 {direction} · {count}/{len(wd)}（{freq:.1%}），玫瑰图半径为样本频次。")
        elif mode == "relation":
            chart(viz.scatter_matrix(df))
            field = body.get("field") or next(iter(choices), None)
            if field:
                require(isinstance(field, str) and field in choices)
                chart(viz.time_series_chart(df, field, choices[field], color_value("primary"), choices[field]))
            chart(viz.correlation_heatmap(df))
            corr = viz._get_corr_matrix(df)
            if corr is not None:
                notes.extend(viz.correlation_notes(corr))
        elif mode == "stats":
            if choices:
                summary = df[list(choices)].describe().round(2)
                summary.index = ["总数", "均值", "标准差", "最小值", "25%分位", "中位数", "75%分位", "最大值"]
                tab("要素统计", summary.rename(columns=choices).rename_axis("统计量").reset_index())
            if "station_id" in df and df.station_id.nunique() > 1 and choices:
                stations = sorted(df.station_id.dropna().unique().tolist())
                out["stations"] = stations
                selected = body.get("stations", stations[:12])
                require(isinstance(selected, list) and len(selected) <= len(stations)
                        and all(isinstance(x, str) and x in stations for x in selected))
                out["selected"] = list(dict.fromkeys(selected))
                require(len(out["selected"]) <= 500, "单图最多对比 500 个站点，请减少选择。")
                field = body.get("field") or next(iter(choices))
                require(isinstance(field, str) and field in choices)
                if len(out["selected"]) >= 2:
                    fig, rows = viz.station_summary(df, out["selected"], field)
                    chart(fig)
                    tab("站点统计 · " + choices[field], rows)
                else:
                    notes.append("选择至少两个站点可以比较同一要素。")
        elif mode == "hist":
            selected = body.get("fields", list(choices)[:1])
            require(isinstance(selected, list) and len(selected) <= len(choices)
                    and all(isinstance(key, str) and key in choices for key in selected))
            chart(viz.distribution_histogram(df, list(dict.fromkeys(selected))))
        elif mode == "air":
            fig, rows = viz.pollution_summary(df)
            chart(fig)
            if rows:
                tab("污染物统计", rows)
                notes.append(f"虚线沿用原平台的 {LIMIT_STANDARD_LABEL} 浓度参考值，逐条对比不能替代规定时长的达标评价。")
            if "no2" in choices:
                chart(viz.time_series_chart(df, "no2", "NO₂ 浓度", color_value("nox_color"), "NO₂", "μg/m³"))
                notes.append("NO₂ 与 NOx 分开显示。")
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
                    station = body.get("station", stations[0])
                    require(station in stations)
                    df = df.loc[df.station_id == station]
                    notes.append(f"按站点 {station} 聚合，避免不同站点的降水量相加。")
                if agg:
                    require(df.timestamp.notna().any() and (df.timestamp.max() - df.timestamp.min()).days <= 36525,
                            "聚合需要有效且跨度不超过 100 年的时间轴。")
                chart(viz.precipitation_timeline(df, (left, right, agg)))
            else:
                notes.append("双轴图需要时间列和至少一个有效数值要素。")
        else:
            raise HTTPException(400, "未知的图表类型。")
    return json_response(out)


async def charts(request):
    return await run_in_threadpool(_charts, request.state.session, await payload(request))


def _export(session, body):
    from modules.report.base import export_data_csv
    from modules.report.preview import preview_html
    from modules.reporter import export_report_word
    from modules.nwp.calc import _analyze_forecast

    action = body.get("action")
    frame = _filtered(session, body)
    forecast = session.state.get("fc_df")
    has_obs = frame is not None and not frame.empty
    has_fc = forecast is not None and not forecast.empty
    if action == "observations":
        require(has_obs, "请先导入观测数据。")
        return download(export_data_csv(frame), "筛选观测数据.csv", "text/csv")
    if action == "forecast":
        require(has_fc, "请先生成预报。")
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
    assessment = _analyze(session, frame)
    with warn_rules.threshold_context(session.state.get("_custom_thresholds")):
        fc = _analyze_forecast(forecast) if has_fc else None
    source = session.source
    if body.get("focus"):
        source += " · 站点 " + files._safe_source_name(body["focus"])
    doc = export_report_word(_numeric(frame), assessment["warnings"], assessment["score"], source,
                             forecast_df=forecast, forecast_analysis=fc, plain_language=style == "plain",
                             life_indices=session.state.get("life_indices"), analysis_notes=assessment["notes"])
    if not doc:
        raise HTTPException(500, "生成 Word 报告失败。")
    token = secrets.token_urlsafe(24)
    html = preview_html(doc)
    session.state["obs_preview"] = dict(doc=doc, token=token)
    return json_response(dict(token=token, preview=html, obsRows=len(frame) if has_obs else 0,
                              fcRows=len(forecast) if has_fc else 0, notes=assessment["notes"]))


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
