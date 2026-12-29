"""
数据质量控制模块：范围校验、时间一致性检测、完整性检查、质量评分
"""

import pandas as pd
from config import FIELD_RANGES
from modules.observation_validity import analysis_frame, level_columns, numeric_fields, pressure_level_mask


def range_check(df, *, prepared=None):
    """范围校验：检测各字段是否在合理范围内。

    修复 R-16：百分比统一以总行数为分母，与 compute_quality_score 的扣分
    口径一致（原实现以非空样本为分母，两处口径不同）。
    """
    issues = []
    total = max(len(df), 1)
    prepared = analysis_frame(df) if prepared is None else prepared
    upper = pressure_level_mask(df)
    for field in numeric_fields(df):
        col = prepared[field]
        invalid = df[field].notna() & col.isna()
        if invalid.any():
            count = int(invalid.sum())
            issues.append({"type": "非法数值", "field": field, "count": count,
                           "detail": f"{count} 条 ({count / total:.1%}) 不符合有限数值或字段单位要求，"
                                     "已在分析中置空，原值保留在观测 CSV。请核对缺测码、单位和格式。",
                           "severity": "error", "excluded": True})
        if field not in FIELD_RANGES:
            continue
        lo, hi = FIELD_RANGES[field]
        out_of_range = (col < lo) | (col > hi)
        if field in ("temperature", "pressure", "wind_speed"):
            # 地面的常规范围不适用于等压面上的温度、气压和风速。
            out_of_range &= ~upper
        if out_of_range.any():
            count = int(out_of_range.sum())
            pct = count / total * 100
            issues.append({
                "type": "范围异常",
                "field": field,
                "detail": f"{count} 条 ({pct:.1f}%) 超出常规范围 [{lo}, {hi}]，仍参与分析，请复核极值和单位。",
                "count": count,
                "severity": "warning",
                "excluded": False,
            })
    return issues


def temporal_consistency_check(df, *, prepared=None):
    """时间一致性检测：按站点分组，检测真实 1 小时步长上的相邻时次突跳。

    修复 R-16：
    - 原实现不按 station_id 分组，多站点数据会把不同站点的相邻行当成同一序列；
    - 原实现不校验时间步长，规则文案却写「1h 变化」，非逐时数据会产生假阳性；
    - 原实现对 object 列调用 .diff() 会抛 TypeError，现先数值化。
    """
    issues = []
    if "timestamp" not in df.columns:
        return issues

    prepared = analysis_frame(df) if prepared is None else prepared
    if not prepared["timestamp"].dropna().is_monotonic_increasing:
        issues.append({
            "type": "时间乱序",
            "field": "timestamp",
            "detail": "数据未按时间升序排列，已自动排序",
            "count": 1,
            "severity": "warning",
        })

    groups = (["station_id"] if "station_id" in df else []) + level_columns(df)
    keys = [*groups, "timestamp"]
    # 同一站点的不同气压层是不同序列，均应保留。缺测时间不用于推断重复。
    duplicate = prepared.timestamp.notna() & prepared.duplicated(keys, keep=False)
    if duplicate.any():
        count = int(duplicate.sum())
        issues.append({
            "type": "重复时刻",
            "field": "timestamp",
            "detail": f"同一站点和层次有 {count} 条记录的时刻重复。保留原始行，请核对后再做时段分析。",
            "count": count,
            "severity": "error",
        })

    # 检测突跳（温度1h变化≥8℃）
    check_rules = {
        "temperature": (8.0, "1h 温度变化≥8℃"),
        "pressure": (10.0, "1h 气压变化≥10 hPa"),
        "humidity": (30.0, "1h 湿度变化≥30%"),
    }

    # Sort once. The same station boundary and elapsed-time mask applies to all three fields.
    present = [field for field in check_rules if field in df]
    if not present:
        return issues
    ordered = prepared[keys + present].sort_values(keys, kind="stable")
    hourly = ordered["timestamp"].diff().eq(pd.Timedelta(hours=1))
    for key in groups:
        current = ordered[key]
        preceding = current.shift()
        same_group = current.eq(preceding) | (current.isna() & preceding.isna())
        hourly &= same_group.fillna(False)
    for field in present:
        threshold, desc = check_rules[field]
        total_spikes = int(((ordered[field].diff().abs() >= threshold) & hourly).sum())
        if total_spikes:
            issues.append({
                "type": "数据突跳",
                "field": field,
                "detail": f"{total_spikes} 处 {desc}",
                "count": total_spikes,
                "severity": "warning",
            })
    return issues


def completeness_check(df):
    """完整性检查：缺失率统计"""
    issues = []
    total = len(df)

    identifiers = {"station_id", *level_columns(df)}
    for col in df.columns:
        if col in identifiers:
            continue
        missing = df[col].isna().sum() if col in df.columns else total
        if missing > 0:
            pct = missing / total * 100
            severity = "error" if pct > 30 else ("warning" if pct > 10 else "info")
            issues.append({
                "type": "数据缺失",
                "field": col,
                "detail": f"{missing}/{total} 条缺失 ({pct:.1f}%)",
                "count": missing,
                "severity": severity,
            })
    return issues


def compute_quality_score(df, issues):
    """计算数据质量评分（百分制）"""
    total = len(df)
    if total == 0:
        return 0.0

    # 基础分100
    score = 100.0

    # 每种问题扣分
    penalty_map = {
        "error": 5.0,
        "warning": 2.0,
        "info": 1.0,
    }

    for issue in issues:
        penalty = penalty_map.get(issue["severity"], 1.0) * min(issue["count"] / max(total, 1) * 10, 5)
        score -= penalty

    # 少量硬错误不能因样本数大而四舍五入至满分，或落入「优秀」（≥90）档。
    excluded = sum(i["count"] for i in issues if i.get("excluded"))
    if excluded or any(i.get("type") == "重复时刻" for i in issues):
        score = min(score, 89.0)
    if excluded:
        # 单列全是占位码时，原先每类最多扣 25 分仍会给 75 分。分数不超过
        # 已填写的数值单元格中可供分析的比例，空白项继续由完整性检查处理。
        filled = sum(int(df[field].count()) for field in numeric_fields(df))
        score = min(score, 100 * (1 - excluded / max(1, filled)))

    return max(0.0, round(score, 1))


def collect_issues(df, *, prepared=None):
    prepared = analysis_frame(df) if prepared is None else prepared
    return (range_check(df, prepared=prepared) + temporal_consistency_check(df, prepared=prepared)
            + completeness_check(df))


def render_quality_report(df, compact=False, *, issues=None):
    """渲染数据质量报告"""
    import streamlit as st
    st.markdown("#### 检查结果") if compact else st.subheader("[质控] 数据质量控制")

    if df is None or df.empty:
        st.info("请先导入数据")
        return

    if issues is None:
        issues = collect_issues(df)

    score = compute_quality_score(df, issues)

    if compact:
        st.caption(f"质量评分 {score}/100 · 评分依据现有范围、完整性和时间一致性规则。")
    else:
        # 质量评分
        col1, col2, col3 = st.columns([1, 1, 2])

        with col1:
            if score >= 90:
                st.success(f"### [统计] {score}/100 分")
                st.caption("数据质量：优秀")
            elif score >= 70:
                st.warning(f"### [统计] {score}/100 分")
                st.caption("数据质量：一般")
            else:
                st.error(f"### [统计] {score}/100 分")
                st.caption("数据质量：较差，建议检查")

        with col2:
            st.metric("总记录数", len(df))
        with col3:
            st.metric("有效字段数", len([c for c in df.columns if c != "station_id"]))

    # 详细问题列表
    if issues:
        st.write("---")
        for issue in issues:
            sev_icon = {"error": "[红]", "warning": "[黄]", "info": "[蓝]"}.get(issue["severity"], "[正常]")
            col = issue["field"]
            if col == "timestamp":
                col = "时间"
            message = f"{col} · {issue['type']}：{issue['detail']}"
            (st.warning if issue["severity"] in ("error", "warning") else st.info)(message)
    else:
        st.success("[OK] 未检测到数据质量问题")

    return score, issues
