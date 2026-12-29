"""逐时 AQI 模式估算。空气预报、天气墙和兼容界面共用一套分指数算法。"""

from decimal import Decimal, ROUND_HALF_EVEN
from math import isfinite

from config import AQI_BREAKPOINTS, AQI_LEVELS

IAQI_NODES = (0, 50, 100, 150, 200, 300, 400, 500)
ALLOWED_IAQI_CAPS = (200, 500)
REQUIRED_POLLUTANTS = ("pm25", "pm10", "so2", "no2", "co", "o3")
POLLUTANT_LABELS = {
    "pm25": "PM2.5", "pm10": "PM10", "so2": "SO₂",
    "no2": "NO₂", "co": "CO", "o3": "O₃",
}


def validate_breakpoints(table=None):
    """校验断点表结构，返回缺陷描述列表；空列表表示合法。

    不抛异常：缺陷以返回值交给调用方决定如何处理。
    """
    table = AQI_BREAKPOINTS if table is None else table
    problems = []

    for key in REQUIRED_POLLUTANTS:
        if key not in table:
            problems.append("%s: 缺少该污染物的断点表" % key)

    for key, bands in table.items():
        if not bands:
            problems.append("%s: 断点表为空" % key)
            continue
        prev_hi = None
        prev_iaqi_hi = None
        malformed = False
        for idx, band in enumerate(bands):
            if len(band) != 4:
                problems.append("%s: 第 %d 档不是四元组 %r" % (key, idx, band))
                malformed = True
                break
            lo, hi, i_lo, i_hi = band
            if lo >= hi:
                problems.append("%s: 第 %d 档浓度区间倒置 %r" % (key, idx, band))
            if i_lo >= i_hi:
                problems.append("%s: 第 %d 档 IAQI 区间非递增 %r" % (key, idx, band))
            if i_lo not in IAQI_NODES or i_hi not in IAQI_NODES:
                problems.append("%s: 第 %d 档 IAQI 节点不在 %r 内 %r"
                                % (key, idx, IAQI_NODES, band))
            if idx == 0:
                if lo != 0:
                    problems.append("%s: 首档浓度下限必须为 0，实际 %r" % (key, lo))
                if i_lo != 0:
                    problems.append("%s: 首档 IAQI 下限必须为 0，实际 %r" % (key, i_lo))
            else:
                if lo != prev_hi:
                    problems.append("%s: 第 %d 档与上一档不连续（上一档上限 %r，本档下限 %r）"
                                    % (key, idx, prev_hi, lo))
                if i_lo != prev_iaqi_hi:
                    problems.append("%s: 第 %d 档 IAQI 与上一档不衔接（上一档 %r，本档 %r）"
                                    % (key, idx, prev_iaqi_hi, i_lo))
            prev_hi, prev_iaqi_hi = hi, i_hi
        if malformed:
            continue
        if bands[-1][3] not in ALLOWED_IAQI_CAPS:
            problems.append("%s: 末档 IAQI 上限应为 %r 之一，实际 %r"
                            % (key, ALLOWED_IAQI_CAPS, bands[-1][3]))

    return problems


# 只有 NO₂ 参与 AQI。NOx 是另一项污染物，无法据此推算 NO₂。
POLLUTANT_ALIASES = {**{key: key for key in REQUIRED_POLLUTANTS},
                     "pm2_5": "pm25", "pm2.5": "pm25", "no₂": "no2", "so₂": "so2"}


def normalize_key(raw_key):
    return POLLUTANT_ALIASES.get(str(raw_key).strip().lower())


def iaqi(conc, pollutant):
    """按 HJ 633 第 4 章、表 3 先修约浓度，再对分指数向上取整。"""
    key = normalize_key(pollutant)
    if key is None or isinstance(conc, bool):
        return None
    try:
        value = float(conc)
    except (TypeError, ValueError, OverflowError):
        return None
    if not isfinite(value) or value < 0:
        return None

    bands = AQI_BREAKPOINTS[key]
    if value >= bands[-1][1]:
        return bands[-1][3]
    # CO 以 0.1 mg/m³ 为单位，其他污染物以 1 μg/m³ 为单位。
    factor = 10 if key == "co" else 1
    x = int((Decimal(str(value)) * factor).to_integral_value(rounding=ROUND_HALF_EVEN))
    for lo, hi, i_lo, i_hi in bands:
        if x <= hi * factor:
            width = (hi - lo) * factor
            delta = (x - lo * factor) * (i_hi - i_lo)
            return i_lo + (delta + width - 1) // width


def level_of(aqi_value):
    """AQI 数值 → 等级标签。区间取自 config.AQI_LEVELS。"""
    for _lv, info in sorted(AQI_LEVELS.items()):
        lo, hi = info["range"]
        if lo <= aqi_value <= hi:
            return info["label"]
    return "严重污染"


def comprehensive_aqi(concentrations):
    """六项浓度的逐时估算。缺项时仅在有效分指数最大值超过 100 时报告。"""
    details = []
    seen = set()
    for raw_key, conc in (concentrations or {}).items():
        key = normalize_key(raw_key)
        if key is None or key in seen:
            continue
        value = iaqi(conc, key)
        if value is None:
            continue
        details.append({"key": key, "label": POLLUTANT_LABELS[key],
                        "conc": float(conc), "iaqi": value, "level": level_of(value)})
        seen.add(key)

    best = max((d["iaqi"] for d in details), default=None)
    incomplete = len(seen) != len(REQUIRED_POLLUTANTS)
    if incomplete and (best is None or best <= 100):
        return {"aqi": None, "level": "数据不足" if details else "无数据", "primary": None,
                "primary_all": [], "details": details, "incomplete": True}
    primary_all = [d["label"] for d in details if d["iaqi"] == best and best > 50]
    return {"aqi": best, "level": level_of(best),
            "primary": primary_all[0] if primary_all else None,
            "primary_all": primary_all, "details": details, "incomplete": incomplete}
