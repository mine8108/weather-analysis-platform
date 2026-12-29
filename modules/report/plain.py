"""通俗版 Word 报告，分别描述观测期和预报期。"""

from datetime import datetime, timedelta, timezone
from math import isfinite

import pandas as pd

from config import LIFE_INDEX_META, WARN_LEVEL_ORDER
from modules.dataset import time_note
from modules.observation_validity import pressure_level_mask
from modules.report.base import (
    Pt, WD_ALIGN_PARAGRAPH, _build_cover_table, _compute_report_title, _resolve_field,
)


def _build_plain_report(doc, df, fc_df, fc_analysis, life_indices,
                        warnings_list, source):
    has_obs = df is not None and not df.empty
    has_fc = (fc_df is not None and not fc_df.empty) or bool(fc_analysis)
    forecast = fc_analysis or {}
    forecast_events = forecast.get("warnings") or []

    title = doc.add_heading(_compute_report_title(has_obs, has_fc) + "（通俗版）", level=0)
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    generated_at = datetime.now(timezone(timedelta(hours=8)))
    cover_rows = [("生成时间（北京时间）", generated_at.strftime("%Y-%m-%d %H:%M:%S"))]
    if source:
        cover_rows.append(("数据来源", source))
    if has_obs:
        ts_col = _resolve_field(df, "timestamp")
        if time_note(df):
            cover_rows.append(("时间说明", time_note(df) + "，未用于时段事件检测"))
        elif ts_col:
            times = pd.to_datetime(df[ts_col], errors="coerce", format="mixed").dropna()
            if not times.empty:
                cover_rows.append(("观测时段", f"{times.min()} 至 {times.max()}"))
        cover_rows.append(("观测记录", f"{len(df):,} 条"))
    if has_fc and fc_df is not None and "forecast_source" in fc_df:
        sources = [item for item in fc_df["forecast_source"].dropna().unique() if str(item).strip()]
        if len(sources):
            cover_rows.append(("预报来源", "、".join(map(str, sources))))
        if fc_df.attrs.get("instant_range"):
            start, end = fc_df.attrs["instant_range"]
            cover_rows.append(("预报瞬时量时段", f"{start} 至 {end}"))
        if fc_df.attrs.get("requested_at") is not None:
            cover_rows.append(("预报查询时间", str(fc_df.attrs["requested_at"])))
    _build_cover_table(doc, cover_rows)

    doc.add_heading("这份资料说明了什么？", level=1)
    run = doc.add_paragraph().add_run(_build_one_liner(df, fc_df, forecast))
    run.bold = True
    run.font.size = Pt(13)

    section_numbers = iter("一二三四五六七")

    def add_section(title):
        doc.add_heading(f"{next(section_numbers)}、{title}", level=1)

    if has_obs and warnings_list:
        add_section("观测时段发生了什么？")
        doc.add_paragraph("以下为各站所选资料中的历史事件。颜色表示达到的阈值等级，不能据此判断当前天气或未来风险。")
        _render_plain_warnings(doc, warnings_list, observation=True)

    if has_fc:
        add_section("所选日期的模式预报")
        _render_plain_forecast(doc, fc_df, forecast)
        if forecast_events:
            add_section("预报时段有哪些风险？")
            _render_plain_warnings(doc, forecast_events)
        guidance = forecast.get("recommendations") or {}
        if life_indices or guidance.get("travel"):
            add_section("预报时段如何安排出行？")
            for tip in guidance.get("travel") or []:
                doc.add_paragraph(tip, style="List Bullet")
            if life_indices:
                _render_plain_life_indices(doc, life_indices)
        if guidance.get("agri"):
            add_section("预报时段的农事建议")
            for tip in guidance["agri"]:
                doc.add_paragraph(tip, style="List Bullet")

    add_section("如何核对这些结果？")
    doc.add_paragraph("专业版列出了统计表和技术说明。出行与生产安排请参考当地气象部门最新发布的预报和预警。")


def _build_one_liner(df, fc_df, fc_analysis):
    """只给地面记录作气温描述，避免把全天极值当作查询后的天气。"""
    parts = []
    if df is not None and not df.empty:
        ground = df.loc[~pressure_level_mask(df)]
        temp_col = _resolve_field(ground, "temperature")
        if ground.empty:
            parts.append("本次观测均为气压层资料，不能据此判断地面气温。")
        elif temp_col:
            values = pd.to_numeric(ground[temp_col], errors="coerce")
            if values.notna().any():
                if "station_id" in ground and ground["station_id"].nunique(dropna=False) > 1:
                    means = values.groupby(ground["station_id"]).mean().dropna()
                    if not means.empty:
                        parts.append(f"所选观测期内，有效地面站点的平均气温范围为 {means.min():.1f}℃ 至 {means.max():.1f}℃。")
                else:
                    parts.append(f"所选观测期内，地面气温平均为 {values.mean():.1f}℃。")
        if not parts:
            parts.append("所选观测期内没有可用于计算地面平均气温的记录。")
    if fc_analysis:
        types = list(dict.fromkeys(w["type"] for w in fc_analysis.get("warnings", [])))
        if types:
            parts.append(f"模式预报提示关注{'、'.join(types)}风险。")
        elif not parts:
            parts.append(fc_analysis.get("summary") or "请结合下方的模式预报数据判断天气变化。")
    return " ".join(parts) if parts else "暂无足够数据生成总览。"


def _render_plain_forecast(doc, fc_df, fc_analysis):
    """全天极值可在查询时刻之前，出行和农事提示只读独立的预报建议。"""
    if not fc_analysis:
        doc.add_paragraph("暂无预报分析数据。")
        return
    if fc_analysis.get("summary"):
        doc.add_paragraph(fc_analysis["summary"])

    ex = fc_analysis.get("extremes") or {}
    # The rain export can carry a trailing midnight with no instantaneous values.
    # Use the same precomputed reporting period as the forecast cards.
    for key, label, unit in (("max_temp", "最高气温", "℃"), ("min_temp", "最低气温", "℃"),
                             ("max_wind", "最大风速", " m/s")):
        value, when = ex.get(key, (None, ""))
        if value is not None and isfinite(value):
            doc.add_paragraph(f"所选日期内的{label}为 {value:.1f}{unit}，出现在 {when}。")
    total = ex.get("total_precip")
    if total is not None and isfinite(total) and ex.get("rain_hours", 1):
        complete = ex.get("precipitation_complete", True)
        label = "所选日期累计降水" if complete else "有效时次降水小计"
        note = "" if complete else "，缺测时次未按零降水计入"
        doc.add_paragraph(f"{label} {total:.1f} mm{note}。")
    elif "total_precip" in ex:
        doc.add_paragraph("有效降水资料不足，无法判断所选日期的累计降水。")
    for item in fc_analysis.get("coupling") or []:
        doc.add_paragraph(f"{item['type']}（{item['severity']}）　{item['detail']}", style="List Bullet")


def _render_plain_warnings(doc, warnings, *, observation=False):
    """观测直接展示对应站点与时段，预报保留模式给出的风险依据。"""
    for warn in sorted(warnings, key=lambda w: WARN_LEVEL_ORDER.get(w["level"], 4)):
        label = "观测事件" if observation else "模式风险"
        doc.add_paragraph().add_run(f"{warn['type']} · {warn['level']} · {label}").bold = True
        if warn.get("detail"):
            doc.add_paragraph(warn["detail"])


def _render_plain_life_indices(doc, life_indices):
    guides = {
        "clothing": "出门穿什么？",
        "umbrella": "要不要带伞？",
        "comfort": "体感舒服吗？",
        "exercise": "能不能户外运动？",
        "uv": "紫外线强不强？",
        "carwash": "适合洗车吗？",
        "drying": "适合晾晒衣物吗？",
    }
    for key, question in guides.items():
        if key in life_indices:
            info = life_indices[key]
            icon, name = LIFE_INDEX_META.get(key, ("", key))
            doc.add_paragraph().add_run(question).bold = True
            doc.add_paragraph(f"{icon} {name} · {info.get('level', '')}　{info.get('advice', '')}")
