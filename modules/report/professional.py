"""专业版 Word 报告：封面、目录、表格化章节。

从 reporter.py 拆出（批次 4）。
"""

from math import isfinite
from numbers import Real

import pandas as pd

from config import FIELD_LABELS, LIFE_INDEX_META, WARN_LEVEL_ORDER, get_beaufort_level
from modules.dataset import time_note
from modules.report.base import (
    RGBColor, WD_ALIGN_PARAGRAPH,
    _add_table, _build_cover_meta, _build_cover_table, _build_toc,
    _compute_report_title, _number, _render_defense_advice, _resolve_field,
    _resolve_stats,
)


def _build_professional_report(doc, df, fc_df, fc_analysis, life_indices,
                               warnings_list, score, source):
    """将观测复盘、预报分析与预报期建议分别组织。"""
    has_obs = df is not None and not df.empty
    has_fc = (fc_df is not None and not fc_df.empty) or bool(fc_analysis)
    forecast_events = (fc_analysis or {}).get("warnings") or []

    title = doc.add_heading(_compute_report_title(has_obs, has_fc), level=0)
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    _build_cover_table(doc, _build_cover_meta(
        df, fc_df, fc_analysis, warnings_list, score, source))

    sections = ["报告说明"]
    if has_obs:
        sections.append("观测数据统计摘要")
        if warnings_list:
            sections.append("观测时段事件回顾")
    if has_fc:
        sections.append("数值预报概况")
    if life_indices:
        sections.append("生活出行指南")
    sections.append("技术说明")
    if forecast_events:
        sections.append("预报时段防御建议")
    titles = {name: f"{_number(i)}、{name}" for i, name in enumerate(sections, start=1)}
    _build_toc(doc, [(text, "") for text in titles.values()])

    doc.add_heading(titles["报告说明"], level=1)
    doc.add_paragraph("本报告汇总所选资料。交互图表可在工作台查看和导出。")
    if has_obs:
        doc.add_paragraph("观测统计按站点和层次分别计算。已判定无效的单元格不参与统计，原值可在观测 CSV 中核对。")
        doc.add_heading(titles["观测数据统计摘要"], level=1)
        _render_obs_data_tables(doc, df)
        if warnings_list:
            doc.add_heading(titles["观测时段事件回顾"], level=1)
            doc.add_paragraph("下列事件按所选观测时段内各站的截止时刻回溯。等级表示观测值达到的阈值，不能据此判断当前天气或未来风险。")
            _render_warnings_table_pro(doc, warnings_list)

    if has_fc:
        doc.add_heading(titles["数值预报概况"], level=1)
        doc.add_paragraph("极值与降水统计覆盖所选自然日。风险提示和行动建议依据查询时刻之后的模式结果。")
        if fc_analysis:
            _render_forecast_section(doc, fc_analysis)
        if fc_df is not None and not fc_df.empty:
            _render_fc_data_tables(doc, fc_df, (fc_analysis or {}).get("extremes") or {})

    if life_indices:
        doc.add_heading(titles["生活出行指南"], level=1)
        doc.add_paragraph("以下指数来自预报资料。户外活动请优先参考相关时段的强天气风险和当地气象部门发布的信息。")
        _render_life_indices_table(doc, life_indices)

    doc.add_heading(titles["技术说明"], level=1)
    doc.add_heading("数据来源", level=2)
    if has_obs:
        doc.add_paragraph("观测资料来自 " + (source or "当前数据集") + "。")
    if has_fc:
        sources = []
        if fc_df is not None and "forecast_source" in fc_df:
            sources = [str(x).strip() for x in fc_df.forecast_source.dropna().unique() if str(x).strip()]
        doc.add_paragraph("预报资料来自 " + ("、".join(sources) or "所选预报数据集") + "。")
        doc.add_paragraph("时间按北京时间展示。区间降水以结束时刻记账，次日零点结束的降水计入前一日。"
                          "原生三小时量独立列示，若跨越两个日期，则只计入覆盖该完整区间的总量。")
    if warnings_list or forecast_events:
        doc.add_heading("事件等级", level=2)
        doc.add_paragraph("蓝、黄、橙、红依次对应Ⅳ、Ⅲ、Ⅱ、Ⅰ级。工作台采用当前会话的分析阈值，结果只供复盘和学习。")
    if life_indices:
        doc.add_heading("生活指数计算方法", level=2)
        doc.add_paragraph(
            "穿衣按气温和体感分档。舒适度反映温度、湿度和风速的组合影响。"
            "紫外线由天气码粗估，夜间不估算。带伞、运动、洗车和晾晒参考未来 72 小时的有关要素。"
            "出现雷暴、强降水或大风等风险时，相关活动建议优先采用风险提示。"
        )
    if forecast_events:
        doc.add_heading(titles["预报时段防御建议"], level=1)
        _render_defense_advice(doc, forecast_events)
    if not has_obs and not has_fc:
        doc.add_paragraph("当前没有可供分析的资料。请先导入观测数据或生成预报。")


def _render_warnings_table_pro(doc, warnings_list):
    """专业版预警表格"""
    sorted_w = sorted(warnings_list,
                      key=lambda w: WARN_LEVEL_ORDER.get(w["level"], 4))
    color_map = {
        "蓝色": RGBColor(0, 71, 145),
        "黄色": RGBColor(112, 83, 0),
        "橙色": RGBColor(144, 55, 0),
        "红色": RGBColor(158, 10, 30),
    }
    rows = []
    for w in sorted_w:
        rows.append([
            f"[{w['level']}] {w['level_num']}",
            w["type"],
            w["detail"],
        ])
    table = _add_table(doc, headers=["等级", "类型", "详情"], rows=rows, col_widths=[3.5, 2.5, 9])
    # 同一事件只写一次。以文字和颜色同时标出等级，完整保留站号和观测时段。
    for row, w in zip(table.rows[1:], sorted_w):
        if w["level"] in color_map:
            for run in row.cells[0].paragraphs[0].runs:
                run.font.color.rgb = color_map[w["level"]]


def _finite(value):
    return isinstance(value, Real) and isfinite(value)


def _render_forecast_section(doc, fc_analysis):
    """渲染数值预报概况（不含图表）"""
    summary = fc_analysis.get("summary", "")
    if summary:
        doc.add_paragraph(summary)

    ex = fc_analysis.get("extremes", {})
    if ex:
        doc.add_heading("所选日期极值与降水", level=2)
        rows = []
        for key, title, unit in (("max_temp", "最高气温", "℃"), ("min_temp", "最低气温", "℃"),
                                 ("max_wind", "最大风速", "m/s"), ("max_daily_precip", "最大日降水", "mm")):
            pair = ex.get(key)
            if pair and _finite(pair[0]):
                rows.append([title, f"{pair[0]:.1f} {unit}", str(pair[1])])
        covered, expected = ex.get("rain_hours"), ex.get("rain_expected_hours")
        coverage = f"覆盖 {covered}/{expected} 小时" if expected is not None and covered is not None else "—"
        if "total_precip" in ex:
            amount = ex["total_precip"]
            if _finite(amount) and covered != 0:
                label = "累计降水" if ex.get("precipitation_complete", True) else "有效时次降水小计"
                rows.append([label, f"{amount:.1f} mm", coverage])
            else:
                rows.append(["降水资料不足", "—", coverage])
        if rows:
            _add_table(doc, headers=["指标", "数值", "日期或覆盖情况"], rows=rows, col_widths=[4, 4, 7])

    # 趋势与精度
    prec = fc_analysis.get("precision", {})
    if prec:
        doc.add_heading("趋势与数据范围", level=2)
        rows = []
        tt = prec.get("temp_trend", {})
        if tt:
            rows.append([
                "趋势变化",
                f"{tt['diff_mean']:+.1f} ℃" if pd.notna(tt.get("diff_mean")) else "—",
                f"±{tt['diff_std']:.1f} ℃" if pd.notna(tt.get("diff_std")) else "—",
            ])
            rows.append([
                "波动程度",
                tt.get("volatility", ""),
                f"标准差 {tt['overall_std']:.1f} ℃" if pd.notna(tt.get("overall_std")) else "—",
            ])
        rows.append([
            "查询后连续高温",
            f"{prec.get('consecutive_hot', 0)} 天",
            f"最长 {prec.get('consecutive_hot', 0)} 天"
            if prec.get('consecutive_hot', 0) > 0 else "未出现",
        ])
        if "consecutive_rain" in prec and ex.get("precipitation_complete", True):
            rows.append([
                "连续降水",
                f"{prec['consecutive_rain']} 天",
                "最长连续降水日数",
            ])
        diurnal = prec.get("diurnal", {})
        if diurnal and _finite(diurnal.get("max_range", (None, ""))[0]) and _finite(diurnal.get("mean_range")):
            rows.append([
                "日较差",
                f"最大 {diurnal['max_range'][0]:.1f} ℃",
                f"平均 {diurnal['mean_range']:.1f} ℃",
            ])
        if rows:
            _add_table(doc,
                       headers=["指标", "数值", "说明"],
                       rows=rows,
                       col_widths=[4, 4, 7])

    # 预警
    fw = fc_analysis.get("warnings", [])
    if fw:
        doc.add_heading("预报时段风险提示", level=2)
        for w in fw:
            doc.add_paragraph(
                f"[{w['level']}] {w['type']}　{w['detail']}",
                style="List Bullet")

    # 出行/农业建议
    recs = fc_analysis.get("recommendations", {})
    if recs:
        travel = recs.get("travel", [])
        agri = recs.get("agri", [])
        if travel or agri:
            doc.add_heading("建议", level=2)
        if travel:
            doc.add_paragraph("出行建议")
            for r in travel[:6]:
                doc.add_paragraph(r, style="List Bullet")
        if agri:
            doc.add_paragraph("农业建议")
            for r in agri[:6]:
                doc.add_paragraph(r, style="List Bullet")

    # 耦合风险
    coupling = fc_analysis.get("coupling", [])
    if coupling:
        doc.add_heading("多要素耦合风险", level=2)
        for c in coupling:
            doc.add_paragraph(
                f"{c['icon']} {c['type']}（{c['severity']}）　{c['detail']}",
                style="List Bullet")


def _render_fc_data_tables(doc, fc_df, extremes=None):
    """瞬时量与区间降水分开制表，末日之后的降水边界不扩展预报日期。"""
    ts = _resolve_field(fc_df, "timestamp")
    if not ts or fc_df.empty:
        return
    from modules.nwp.time_window import beijing_time, beijing_times
    times = beijing_times(fc_df[ts])
    ordered = fc_df.assign(_time=times).dropna(subset=["_time"]).sort_values("_time", kind="stable")
    if ordered.empty:
        return
    instant = ordered
    if fc_df.attrs.get("instant_range"):
        start, end = map(beijing_time, fc_df.attrs["instant_range"])
        instant = ordered.loc[ordered["_time"].between(start, end)]

    temp = _resolve_field(fc_df, "temperature")
    apparent = _resolve_field(fc_df, "apparent_temperature")
    humidity = _resolve_field(fc_df, "humidity")
    if temp and not instant.empty:
        first = instant["_time"].iloc[0].date()
        today = instant.loc[instant["_time"].dt.date == first]
        rows = []
        for _, row in today.iterrows():
            t, app, rh = row[temp], row.get(apparent), row.get(humidity)
            rows.append([row["_time"].strftime("%H:%M"),
                         f"{t:.1f}" if _finite(t) else "—",
                         f"{app:.1f}" if _finite(app) else "—",
                         f"{rh:.0f}%" if _finite(rh) else "—"])
        doc.add_heading(f"逐时气温详情（{first}）", level=2)
        _add_table(doc, headers=["时间", "气温(℃)", "体感(℃)", "湿度"],
                   rows=rows, col_widths=[2.2, 2.2, 2.2, 2.2])

    hourly = _resolve_field(fc_df, "precipitation")
    prob = _resolve_field(fc_df, "precipitation_probability")
    native = "precipitation_3h" if "precipitation_3h" in ordered else None
    if hourly or native:
        rain_rows = []
        has_intervals = "precipitation_interval_start" in ordered or bool(native)
        for _, row in ordered.iterrows():
            for field, hours in ((hourly, 1), (native, 3)):
                if not field or not _finite(row.get(field)) or row[field] <= 0:
                    continue
                begin = row.get("precipitation_interval_start")
                if pd.isna(begin):
                    begin = row["_time"] - pd.Timedelta(hours=hours)
                interval = row["_time"].strftime("%m-%d %H:%M")
                if has_intervals:
                    interval = pd.Timestamp(begin).strftime("%m-%d %H:%M") + " 至 " + interval
                p, chance = row[field], row.get(prob) if hours == 1 else None
                rain_rows.append([interval, f"{p:.1f}" if p >= .1 else "<0.1",
                                  f"{chance:.0f}%" if _finite(chance) else "—"])
        if rain_rows:
            doc.add_heading("降水时段分布", level=2)
            if len(rain_rows) > 20:
                doc.add_paragraph(f"共 {len(rain_rows)} 个有降水的时段，列出最早的 20 个。完整记录见逐时预报 CSV。")
            title = "降水时段（北京时间）" if has_intervals else "时间"
            _add_table(doc, headers=[title, "降水量(mm)", "概率"],
                       rows=rain_rows[:20], col_widths=[8, 3, 3])
        elif (extremes or {}).get("precipitation_complete") and _finite(extremes.get("total_precip")):
            doc.add_paragraph("所选日期记录的累计降水为 0.0 mm。")
        else:
            doc.add_paragraph("有效记录未显示降水，覆盖不足时无法判断整个时段是否有雨。")

    wind = _resolve_field(fc_df, "wind_speed")
    if wind:
        top = instant.loc[instant[wind].gt(1.5)].nlargest(8, wind)
        if not top.empty:
            doc.add_heading("主要风力时段", level=2)
            rows = [[row["_time"].strftime("%m-%d %H:%M"), f"{row[wind]:.1f}",
                     get_beaufort_level(round(float(row[wind]), 1))[1]] for _, row in top.iterrows()]
            _add_table(doc, headers=["时间", "风速(m/s)", "风力等级"],
                       rows=rows, col_widths=[3.5, 3, 3])


def _render_obs_data_tables(doc, df):
    """整体统计与逐日小计均保留站点和垂直层次，避免跨站累计。"""
    from modules.visualizer import observation_groups

    groups = observation_groups(df, limit=60)
    if not groups:
        doc.add_paragraph("站点与层次组合超过 60 组，请缩小筛选范围后生成分组统计表。")
        return
    multi = len(groups) > 1 or "station_id" in df or groups[0][0] != "单站"
    fields = ["temperature", "pressure", "sea_level_pressure", "humidity", "wind_speed",
              "visibility", "precipitation", "cloud_cover", "pm25", "pm10", "so2", "no2", "nox", "tsp"]
    stats = []
    for name, group in groups:
        for field, series in _resolve_stats(group, fields).items():
            series = pd.to_numeric(series, errors="coerce").dropna()
            if series.empty:
                continue
            stats.append(([name] if multi else []) + [
                FIELD_LABELS.get(field, field), f"{series.mean():.2f}", f"{series.min():.2f}",
                f"{series.max():.2f}", f"{series.std():.2f}" if len(series) >= 2 else "—", str(len(series)),
            ])
    group_header = ["站点与层次"] if multi else []
    if stats:
        _add_table(doc, headers=group_header + ["字段", "均值", "最小", "最大", "标准差", "记录数"],
                   rows=stats, col_widths=([2.7] if multi else []) + [3.2, 1.9, 1.9, 1.9, 2, 1.7])

    ts = _resolve_field(df, "timestamp")
    if not ts or time_note(df):
        return
    temp = _resolve_field(df, "temperature")
    rain = _resolve_field(df, "precipitation")
    wind = _resolve_field(df, "wind_speed")
    humidity = _resolve_field(df, "humidity")
    if not any([temp, rain, wind, humidity]):
        return
    rows = []
    skipped = 0
    for name, group in groups:
        if "station_id" in group and group.station_id.isna().any():
            skipped += len(group)
            continue
        times = pd.to_datetime(group[ts], errors="coerce", format="mixed")
        valid = times.notna() & ~times.duplicated(keep=False)
        skipped += int((~valid).sum())
        if not valid.any():
            continue
        daily = group.loc[valid].groupby(times[valid].dt.date)
        if len(rows) + daily.ngroups > 500:
            doc.add_paragraph("逐日观测摘要超过 500 行。请按站点或日期缩小范围，完整观测可导出为 CSV。")
            return
        for day, part in daily:
            values = part[temp].dropna() if temp else pd.Series(dtype=float)
            p = part[rain].sum(min_count=1) if rain else None
            w = part[wind].max() if wind else None
            h = part[humidity].mean() if humidity else None
            rows.append(([name] if multi else []) + [
                str(day), f"{values.mean():.1f}/{values.max():.1f}/{values.min():.1f}" if len(values) else "—",
                f"{p:.1f}" if _finite(p) else "—", f"{w:.1f}" if _finite(w) else "—",
                f"{h:.0f}%" if _finite(h) else "—", str(len(part)),
            ])
    if skipped:
        doc.add_paragraph(f"有 {skipped} 条记录因站号或时间缺失、同站同层时刻重复而未计入逐日摘要。")
    if rows:
        doc.add_heading("逐日观测摘要", level=2)
        if rain:
            doc.add_paragraph("降水小计按该站该层当日的有效观测记录求和。缺测未补零，时次不全时不能视为全天累计。")
        _add_table(doc, headers=group_header + [
            "日期", "气温(均/高/低℃)", "降水小计(mm)", "最大风速(m/s)", "平均湿度%", "记录数",
        ], rows=rows, col_widths=([2.6] if multi else []) + [2.4, 3.4, 1.9, 2, 1.8, 1.5])


def _render_life_indices_table(doc, life_indices):
    """生活出行指南 - 表格化"""
    order = ["clothing", "umbrella", "comfort", "exercise",
             "uv", "carwash", "drying"]
    rows = []
    for key in order:
        if key in life_indices:
            info = life_indices[key]
            icon, name = LIFE_INDEX_META.get(key, ("", key))
            score = info.get("score", "")
            score_text = ("—" if score is None or (isinstance(score, Real) and not _finite(score))
                          else f"{score:.1f}" if isinstance(score, float) else str(score))
            rows.append([
                f"{icon} {name}",
                info.get("level", ""),
                score_text,
                info.get("advice", ""),
            ])
    _add_table(doc,
               headers=["指标", "等级", "评分", "建议"],
               rows=rows,
               col_widths=[3.5, 2.5, 1.5, 7.5])
