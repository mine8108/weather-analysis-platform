"""ERA5 产品目录、CDS 请求构建和旧版 Streamlit 引导页。网站不读取用户凭证。"""
import calendar
from datetime import datetime, timedelta, timezone

from modules.era5_variables import GROUPS, NETCDF_NAMES, SINGLE_STARTS_AT_07

SCALES = {
    "K2C": "K → ℃（减 273.15）",
    "M2MM": "m → mm（乘 1000）",
    "PA2HPA": "Pa → hPa（除 100）",
    "FRAC2TENTHS": "0–1 → 十分量（乘 10）",
    "FRAC2PCT": "0–1 → %（乘 100）",
    "GEOPOT2HEIGHT": "位势 → 位势高度（除 9.80665）",
    "UV2SPEEDDIR": "成对选择 u、v 可计算风速和风向",
}

GROUP_ORDER = (*GROUPS, "固定场")
LAND = "ERA5-Land (地表小时, 0.1°)"
SINGLE = "ERA5 再分析单层 (0.25°)"
PRESSURE = "ERA5 气压层 (0.25°)"
MONTHLY = "ERA5-Land 月均值 (0.1°)"
MONTH_MEAN = "monthly_averaged_reanalysis"
MONTH_BY_HOUR = "monthly_averaged_reanalysis_by_hour_of_day"

# 按 ECMWF 的参数表记录累计量。同为 m 的积雪厚度、湖深等不能按降水换算。
LAND_ACCUM = frozenset(
    "sro ssro es smlt sf sshf slhf ssrd strd ssr str e ro tp evatc evabs evaow evavt pev".split())
# ERA5-Land 文档表 2、3 的 fc 场。分时月均中 fc 的 00 UTC 是第 24 小时预报，
# 与 an 的 00 UTC 在 NetCDF 中相差一天。混合请求时 CDS 可能只返回 fc 场。
LAND_FORECAST = LAND_ACCUM | frozenset("snowc sde lai_lv lai_hv sp u10 v10 t2m d2m fal".split())
# ECMWF 参数表标注的 GRIB2 时变场。混合存档编码转 NetCDF 时可能只返回 GRIB1 部分。
GRIB2_FIELDS = frozenset("snowc sde evatc evabs evaow evavt ptype kx totalx".split())
NOTES = {
    "2m_temperature": "距地面 2 m 的空气温度",
    "2m_dewpoint_temperature": "可与 2 m 气温换算近地面相对湿度",
    "skin_temperature": "地表最外层的辐射温度",
    "relative_humidity": "所选等压面相对湿度，原单位已是百分数",
    "geopotential": "除以标准重力加速度 9.80665 得位势高度（m）",
    "vertical_velocity": "气压坐标系垂直速度，负值表示上升",
    "surface_pressure": "地面实际气压",
    "mean_sea_level_pressure": "折算到平均海平面的气压",
    "snow_depth_water_equivalent": "雪层完全融化后的等效水深",
    "potential_evaporation": "向上为负，保留原有符号",
    "total_evaporation": "向上为负，保留原有符号",
    "evaporation": "向上为负，保留原有符号",
    "total_precipitation": "包含降雨和降雪的水当量",
    "surface_sensible_heat_flux": "感热通量时间积分，向下为正",
    "surface_latent_heat_flux": "潜热通量时间积分，向下为正",
    "precipitation_type": "WMO 表 4.201 分类代码，不宜对代码求均值",
    "land_sea_mask": "0 表示海洋，1 表示陆地，中间值表示陆地面积占比",
}


def _variables(source):
    result = {}
    for group, rows in GROUPS.items():
        for name, label, unit, short, param_id, products in rows:
            if not set(products).intersection(source):
                continue
            fixed = "I" in products and "I" in source
            accumulated = "L" in source and short in LAND_ACCUM
            note = NOTES.get(name, "")
            if name == "snow_depth":
                note = "实际积雪厚度" if "L" in source else "雪层完全融化后的等效水深"
            if short in {"evabs", "evaow", "evavt"}:
                note = "ECMWF 记录了三个蒸散分量的数值错配，使用前请核对产品文档"
            scale = None
            if not fixed:
                if unit == "K" and "temperature" in name:
                    scale = "K2C"
                elif unit == "Pa":
                    scale = "PA2HPA"
                elif name == "geopotential":
                    scale = "GEOPOT2HEIGHT"
                elif short in {"tp", "cp", "lsp", "e", "pev", "ro", "sro", "ssro",
                               "evabs", "evaow", "evatc", "evavt", "sf", "smlt", "es", "lsf", "csf"}:
                    scale = "M2MM"
                elif short in {"tcc", "hcc", "mcc", "lcc", "cc"}:
                    scale = "FRAC2TENTHS" if short == "tcc" else "FRAC2PCT"
                elif short in {"u", "v", "u10", "v10", "u100", "v100"}:
                    scale = "UV2SPEEDDIR"
            field_type = ""
            if "L" in source and not fixed:
                field_type = "预报场（fc）" if short in LAND_FORECAST else "分析场（an）"
            result[name] = dict(label=label, unit=unit, short=short, param_id=param_id, field_type=field_type,
                                nc_name=NETCDF_NAMES.get(short, short),
                                group="固定场" if fixed else group, scale=scale,
                                note=note or SCALES.get(scale, ""), invariant=fixed,
                                wave="W" in products, accumulated=accumulated,
                                grib2=short in GRIB2_FIELDS)
    return result


def _product(dataset, kind, source, resolution, limit, notes):
    start = 1950 if "L" in source else 1940
    monthly = kind == "monthly"
    unsupported = {}
    if kind == "pressure":
        unsupported["geopotential_height"] = dict(
            label="位势高度", reason="选择位势，再除以 9.80665 得位势高度。", switch_to=None)
    else:
        unsupported["relative_humidity"] = dict(
            label="相对湿度", reason="2 m 相对湿度可用气温与露点换算。等压面相对湿度见气压层产品。",
            switch_to=PRESSURE)
        if "L" in source:
            unsupported["total_cloud_cover"] = dict(
                label="总云量", reason="ERA5-Land 不提供云量，可切换到单层产品。", switch_to=SINGLE)
    prefix = "" if kind == "pressure" else "10m_"
    return dict(
        dataset=dataset, url="https://cds.climate.copernicus.eu/datasets/" + dataset,
        type=kind, product_type=[MONTH_MEAN] if monthly else (None if "L" in source else ["reanalysis"]),
        allow_day=not monthly, time_values=["00:00"] if monthly else None,
        resolution=resolution, start_year=start, coverage=f"{start} 年至今", field_limit=limit,
        notes=notes, variables=_variables(source), unsupported=unsupported,
        derivations=[dict(kind="uv_to_speed_dir", u=prefix + "u_component_of_wind",
                          v=prefix + "v_component_of_wind", output=["wind_speed", "wind_direction"])])


ERA5_PRODUCTS = {
    LAND: _product("reanalysis-era5-land", "hourly", "LI", "0.1° × 0.1°", 12000,
                   "陆面高分辨率资料，海洋格点通常缺测。降水等累计量从 00 UTC 起算，次日 00 UTC 为全天累计。"),
    SINGLE: _product("reanalysis-era5-single-levels", "hourly", "SW", "大气 0.25° · 海浪 0.5°", 120000,
                     "全球单层再分析。大气与海浪的网格分辨率不同，脚本会分开下载。"),
    PRESSURE: _product("reanalysis-era5-pressure-levels", "pressure", "P", "0.25° × 0.25°", 120000,
                       "提供 1–1000 hPa 共 37 个等压面。CSV 按层保留各变量，原始网格见 NetCDF。"),
    MONTHLY: _product("reanalysis-era5-land-monthly-means", "monthly", "LI", "0.1° × 0.1°", 100000,
                      "整月平均的降水等累计量按日计。分时月均可指定 UTC 整点，累计量对应各自预报步长。"),
}

# 常用组合预设：选中即填充「产品 + 变量」
PRESETS = {
    "站点气象常用（ERA5-Land）": {
        "product": "ERA5-Land (地表小时, 0.1°)",
        "variables": ["2m_temperature", "2m_dewpoint_temperature", "surface_pressure",
                      "10m_u_component_of_wind", "10m_v_component_of_wind"],
    },
    "降水与蒸发（ERA5-Land）": {
        "product": "ERA5-Land (地表小时, 0.1°)",
        "variables": ["total_precipitation", "potential_evaporation"],
    },
    "土壤与陆面（ERA5-Land）": {
        "product": "ERA5-Land (地表小时, 0.1°)",
        "variables": ["soil_temperature_level_1", "volumetric_soil_water_layer_1",
                      "snow_depth"],
    },
    "四层土壤温湿度（ERA5-Land）": {
        "product": LAND,
        "variables": [f"{base}_{level}" for base in ("soil_temperature_level", "volumetric_soil_water_layer")
                      for level in range(1, 5)],
    },
    "地表能量收支（ERA5-Land）": {
        "product": LAND,
        "variables": ["surface_net_solar_radiation", "surface_net_thermal_radiation",
                      "surface_sensible_heat_flux", "surface_latent_heat_flux"],
    },
    "高空环流（气压层）": {
        "product": "ERA5 气压层 (0.25°)",
        "variables": ["geopotential", "temperature", "u_component_of_wind",
                      "v_component_of_wind", "specific_humidity"],
    },
    "海表与海浪（单层）": {
        "product": SINGLE,
        "variables": ["sea_surface_temperature", "significant_height_of_combined_wind_waves_and_swell",
                      "mean_wave_period", "mean_wave_direction"],
    },
    "气温与降水（月均）": {
        "product": MONTHLY, "variables": ["2m_temperature", "total_precipitation"],
    },
    "云与辐射（单层）": {
        "product": "ERA5 再分析单层 (0.25°)",
        "variables": ["total_cloud_cover", "surface_solar_radiation_downwards",
                      "boundary_layer_height"],
    },
}


def validate_catalogue():
    """校验 catalogue 自身一致性，返回缺陷描述列表；空列表表示合法。"""
    problems = []
    for product, meta in ERA5_PRODUCTS.items():
        for field in ("dataset", "url", "type", "allow_day", "resolution",
                      "coverage", "field_limit", "variables"):
            if field not in meta:
                problems.append("%s: 缺少字段 %s" % (product, field))
        if meta["type"] not in ("hourly", "pressure", "monthly"):
            problems.append("%s: type 非法 %r" % (product, meta["type"]))
        if meta["type"] == "monthly" and meta["allow_day"]:
            problems.append("%s: 月均值产品不得允许 day" % product)
        if meta["type"] == "pressure" and not meta.get("derivations"):
            problems.append("%s: 气压层产品缺少 u/v 派生说明" % product)
        if not meta["variables"]:
            problems.append("%s: 变量表为空" % product)
        for name, info in meta["variables"].items():
            for field in ("label", "unit", "group", "scale", "note", "short", "nc_name", "param_id"):
                if field not in info:
                    problems.append("%s / %s: 缺少 %s" % (product, name, field))
            if info.get("group") not in GROUP_ORDER:
                problems.append("%s / %s: 分组 %r 不在 GROUP_ORDER 内"
                                % (product, name, info.get("group")))
            scale = info.get("scale")
            if scale is not None and scale not in SCALES:
                problems.append("%s / %s: 未知换算 %r" % (product, name, scale))
    for preset, spec in PRESETS.items():
        if spec["product"] not in ERA5_PRODUCTS:
            problems.append("预设 %s: 产品不存在" % preset)
            continue
        available = ERA5_PRODUCTS[spec["product"]]["variables"]
        for name in spec["variables"]:
            if name not in available:
                problems.append("预设 %s: 变量 %s 不在该产品中" % (preset, name))
    return problems


# 各数据集允许的键集（对 CDS process 定义实测所得，
# 见 research/era5_variable_enums_2026-09-13.json 的 allowed_keys）。
#
# 注意：必须按【数据集】而非产品类型分键。ERA5-Land 与 ERA5 单层同属小时数据，
# 但前者不接受 product_type、后者必须带，按类型分键会把两者混为一谈。
KEYS_ALLOWED_BY_DATASET = {
    "reanalysis-era5-land": (
        "area", "data_format", "day", "download_format", "month",
        "time", "variable", "year"),
    "reanalysis-era5-single-levels": (
        "area", "data_format", "day", "download_format", "month",
        "product_type", "time", "variable", "year"),
    "reanalysis-era5-pressure-levels": (
        "area", "data_format", "day", "download_format", "month",
        "pressure_level", "product_type", "time", "variable", "year"),
    "reanalysis-era5-land-monthly-means": (
        "area", "data_format", "download_format", "month",
        "product_type", "time", "variable", "year"),
}

# 当前有效的 37 个气压层（hPa），与快照一致
PRESSURE_LEVELS = ("1", "2", "3", "5", "7", "10", "20", "30", "50", "70", "100",
                   "125", "150", "175", "200", "225", "250", "300", "350", "400",
                   "450", "500", "550", "600", "650", "700", "750", "775", "800",
                   "825", "850", "875", "900", "925", "950", "975", "1000")

_ALL_DAYS = ["%02d" % d for d in range(1, 32)]
_ALL_HOURS = ["%02d:00" % h for h in range(24)]


def available_years(product=LAND):
    """ERA5 自 1940 年，ERA5-Land 自 1950 年。近实时资料可能被修订。"""
    return list(range(ERA5_PRODUCTS[product]["start_year"], datetime.now(timezone.utc).year + 1))


def latest_date(product):
    """离线估计完整资料日期，供展示与月末裁剪。最终可用时间由 CDS 决定。"""
    latest = datetime.now(timezone.utc).date() - timedelta(days=6)
    if ERA5_PRODUCTS[product]["type"] == "monthly":
        latest = latest.replace(day=1) - timedelta(days=1)
    return latest


def build_payload(product, years, months, variables, pressure_levels=None, area=None,
                  *, days=None, times=None, by_hour=False):
    """规范化页面选择。实际提交使用 request_batches 返回的各批参数。"""
    meta = ERA5_PRODUCTS[product]
    payload = dict(variable=list(dict.fromkeys(variables)),
                   data_format="netcdf", download_format="unarchived")
    if variables and all(meta["variables"].get(v, {}).get("invariant") for v in variables):
        return payload
    payload["year"] = [str(y) for y in sorted(set(map(int, years)))]
    payload["month"] = [f"{m:02d}" for m in sorted(set(map(int, months)))]
    if meta["product_type"]:
        payload["product_type"] = [MONTH_BY_HOUR] if by_hour and product == MONTHLY else meta["product_type"][:]
    if meta["allow_day"]:
        payload["day"] = _ALL_DAYS[:] if days is None else [f"{d:02d}" for d in sorted(set(map(int, days)))]
    if product == MONTHLY and not by_hour:
        payload["time"] = ["00:00"]
    else:
        payload["time"] = _ALL_HOURS[:] if times is None else sorted(set(times))
    if meta["type"] == "pressure":
        payload["pressure_level"] = list(dict.fromkeys(str(x) for x in (pressure_levels or [])))
    if area:
        payload["area"] = [float(x) for x in area]
    return payload


def validate_payload(product, payload):
    """校验页面选择。固定场不需要年、月、时次或区域。"""
    meta = ERA5_PRODUCTS[product]
    allowed = KEYS_ALLOWED_BY_DATASET[meta["dataset"]]
    problems = [f"该产品不接受 {key}" for key in payload if key not in allowed]
    names = payload.get("variable", [])
    if not names:
        problems.append("请至少选择一个变量")
    problems.extend(f"无效的变量 {name}" for name in names if name not in meta["variables"])
    if payload.get("data_format") != "netcdf" or payload.get("download_format") != "unarchived":
        problems.append("请使用 NetCDF 和 unarchived")
    if names and all(meta["variables"].get(n, {}).get("invariant") for n in names):
        if set(payload) - {"variable", "data_format", "download_format"}:
            problems.append("固定场不接受时间、区域或产品类型参数")
        return problems
    filters = {"year": list(map(str, available_years(product))),
               "month": [f"{m:02d}" for m in range(1, 13)], "time": _ALL_HOURS}
    if meta["allow_day"]:
        filters["day"] = _ALL_DAYS
    if meta["type"] == "pressure":
        filters["pressure_level"] = PRESSURE_LEVELS
    for key, values in filters.items():
        if not payload.get(key) or any(x not in values for x in payload[key]):
            problems.append(f"请检查 {key} 选择")
    mode = payload.get("product_type")
    if mode != meta["product_type"] and not (product == MONTHLY and mode == [MONTH_BY_HOUR]):
        problems.append("无效的 product_type")
    elif mode == [MONTH_MEAN] and payload.get("time") != ["00:00"]:
        problems.append("整月平均的时次固定为 00:00")
    if "area" in payload:
        box = payload["area"]
        if len(box) != 4 or not (-90 <= box[2] <= box[0] <= 90 and -180 <= box[1] <= box[3] <= 180):
            problems.append("请核对北、西、南、东边界顺序")
    return problems


def field_count(request):
    """兼容年、月为标量的 ERA5-Land 小时请求。"""
    result = 1
    for key in ("variable", "year", "month", "day", "time", "pressure_level"):
        value = request.get(key)
        if isinstance(value, list):
            result *= len(value)
    return result


def _monthly_batches(payload, names):
    """按产出时间和 ECMWF 公布的历史累计量问题拆分月均资料。"""
    variables = ERA5_PRODUCTS[MONTHLY]["variables"]
    if payload["product_type"] == [MONTH_BY_HOUR]:
        for forecast in (True, False):
            subset = [n for n in names if (variables[n]["short"] in LAND_FORECAST) == forecast]
            if subset:
                yield dict(payload, variable=subset)
        return

    # ECMWF ERA5-Land data documentation, Known issues 7。受影响的 19 个
    # 累计场改用每月 00 UTC（24 小时步长）均值，其他变量始终按整月取值。
    accum = [n for n in names if variables[n]["accumulated"]]
    affected = {year: [m for m in payload["month"] if "2022-09" <= f"{year}-{m}" <= "2024-02"]
                for year in payload["year"]}
    if not accum or not any(affected.values()):
        yield dict(payload, variable=names)
        return
    normal = [n for n in names if n not in accum]
    if normal:
        yield dict(payload, variable=normal)
    # 仅合并月份集合一致的年份，防止跨年时多请求或漏掉月份。
    periods = {}
    for year, bad in affected.items():
        good = [m for m in payload["month"] if m not in bad]
        for mode, months in ((MONTH_MEAN, good), (MONTH_BY_HOUR, bad)):
            if months:
                periods.setdefault((mode, tuple(months)), []).append(year)
    for (mode, months), years in periods.items():
        yield dict(payload, variable=accum, year=years, month=list(months), product_type=[mode])


def _first_day_gap(product, payload):
    """仅筛掉 CDS 约束明确列出的资料起始空档。"""
    if product not in (LAND, SINGLE) or "day" not in payload:
        return None
    meta = ERA5_PRODUCTS[product]
    year = str(meta["start_year"])
    hour, shorts = ("01:00", LAND_FORECAST) if product == LAND else ("07:00", SINGLE_STARTS_AT_07)
    if (year not in payload["year"] or "01" not in payload["month"] or "01" not in payload["day"]
            or min(payload["time"]) >= hour):
        return None
    delayed = [n for n in payload["variable"] if meta["variables"][n]["short"] in shorts]
    return (year, hour, delayed) if delayed else None


def request_batches(product, payload):
    """按 CDS 表单分别处理固定场、海浪和逐月请求，按实际日历和单批字段上限切分。"""
    meta = ERA5_PRODUCTS[product]
    variables = meta["variables"]
    fixed, dynamic, waves = [], [], []
    for name in payload["variable"]:
        info = variables[name]
        target = fixed if info["invariant"] else waves if info["wave"] else dynamic
        target.append(name)
    batches = []
    if fixed:
        batches.append(dict(variable=fixed, data_format="netcdf", download_format="unarchived"))
    if not dynamic and not waves:
        return batches
    latest = latest_date(product)
    if any((int(y), int(m)) > (latest.year, latest.month)
           for y in payload["year"] for m in payload["month"]):
        raise ValueError(f"存在尚未发布的月份。当前估计可选至 {latest:%Y-%m}，请调整年月。")
    gap = _first_day_gap(product, payload)
    if product == MONTHLY:
        batches.extend(_monthly_batches(payload, dynamic))
    else:
        for year in payload["year"]:
            for month in payload["month"]:
                y, m = int(year), int(month)
                end = latest.day if (y, m) == (latest.year, latest.month) else calendar.monthrange(y, m)[1]
                days = [d for d in payload["day"] if int(d) <= end]
                if not days:
                    continue
                # ERA5-Land 年、月为单值字段，ERA5 大气再分析为数组。
                part = dict(payload, year=year if product == LAND else [year],
                            month=month if product == LAND else [month], day=days)
                regular = dynamic
                if gap and year == gap[0] and month == "01":
                    _, hour, delayed = gap
                    regular = [n for n in dynamic if n not in delayed]
                    times = [t for t in payload["time"] if t >= hour]
                    later_days = [d for d in days if d != "01"]
                    if times:
                        batches.append(dict(part, variable=delayed, day=["01"], time=times))
                    if later_days:
                        batches.append(dict(part, variable=delayed, day=later_days))
                    if not times and not later_days and len(payload["year"]) == len(payload["month"]) == 1:
                        raise ValueError(f"部分变量从 {year}-01-01 {hour} UTC 起才可用，请调整时次或日期。")
                for names in (regular, waves):
                    if names:
                        batches.append(dict(part, variable=names))
    if len(batches) == int(bool(fixed)):
        raise ValueError("所选年月没有可用日期，请检查月末天数、闰年和近期资料的发布时间。")

    result = []
    for batch in batches:
        per_variable = field_count(batch) // len(batch["variable"])
        chunk = max(1, meta["field_limit"] // per_variable)
        encodings = {}
        for name in batch["variable"]:
            encodings.setdefault(variables[name]["grib2"], []).append(name)
        for names in encodings.values():
            for start in range(0, len(names), chunk):
                result.append(dict(batch, variable=names[start:start + chunk]))
    return result


def estimate_field_count(product, years, months, variables, pressure_levels=None, **filters):
    payload = build_payload(product, years, months, variables, pressure_levels, **filters)
    return sum(field_count(x) for x in request_batches(product, payload))


def fields_over_limit(product, count):
    """单批字段数上限，不能用总字段数限制已自动拆分的计划。"""
    return count > ERA5_PRODUCTS[product]["field_limit"]


def build_script_pack(product, payload, batches):
    from modules.era5_script_pack import build_era5_zip
    meta = ERA5_PRODUCTS[product]
    chosen = {name: meta["variables"][name] for name in payload["variable"]}
    return build_era5_zip(payload, meta["dataset"], product, batches=batches, variables=chosen)


def plan_warnings(product, payload, batches):
    messages = []
    info = [ERA5_PRODUCTS[product]["variables"][name] for name in payload["variable"]]
    if any(v["invariant"] for v in info):
        messages.append("固定场单独下载全球 NetCDF，不受日期和区域限制，不写入时间序列 CSV。每项可能达数十 MB。")
    if any(v["wave"] for v in info):
        messages.append("海浪使用 0.5° 网格，陆地可能缺测。海浪与大气分开请求。")
    if len({v["grib2"] for v in info if not v["invariant"]}) > 1:
        messages.append("为避免格式转换时漏掉变量，GRIB1 和 GRIB2 存档分开请求，均下载为 NetCDF。")
    if product == MONTHLY and not all(v["invariant"] for v in info):
        if payload.get("product_type") == [MONTH_BY_HOUR]:
            messages.append("分时月均的预报场和分析场分开请求。CSV 按月份和 UTC 整点对齐，日期统一标为当月 1 日。")
        elif any(part.get("product_type") == [MONTH_BY_HOUR] for part in batches):
            messages.append("ECMWF 标注 2022 年 9 月至 2024 年 2 月的整月累计场存在错误。"
                            "受影响的累计量改取分时月均 00 UTC（24 小时步长），其余仍取整月平均。")
    if "day" in payload:
        latest = latest_date(product)
        if str(latest.year) in payload["year"] and f"{latest.month:02d}" in payload["month"]:
            messages.append(f"近期资料按 UTC 估计截取到 {latest:%Y-%m-%d}，实际可用时间以 CDS 为准。")
        gap = _first_day_gap(product, payload)
        if gap:
            year, hour, delayed = gap
            messages.append(f"其中 {len(delayed)} 项变量从 {year}-01-01 {hour} UTC 起提供，已跳过起始日缺少的时次。")
        if product == SINGLE and any(n.startswith("vertical_integral_") for n in payload["variable"]):
            for y, m, d in (("2023", "09", "10"), ("2025", "01", "05")):
                if y in payload["year"] and m in payload["month"] and d in payload["day"]:
                    messages.append(f"CDS 目录显示 {y}-{m}-{d} 的整层积分场可能缺测，请核对返回的时间坐标。")
    if product in (LAND, MONTHLY) and any(v["short"] in {"evabs", "evaow", "evavt"} for v in info):
        messages.append("ECMWF 已记录三个蒸散分量的数值错配，请查阅 ERA5-Land 文档。脚本保留原字段。")
    if len(batches) > 1:
        messages.append(f"脚本将依次发起 {len(batches)} 次下载，CDS 仍会独立核算每批成本。")
    return messages


# ============================================================
# 三、UI 渲染
# ============================================================

_HELP_GET_DATA = """
### 获取 ERA5 数据的完整流程

1. 访问 [Copernicus CDS](https://cds.climate.copernicus.eu/) 注册免费账号并登录。
2. **在目标数据集的下载页手工接受数据集许可**（页面底部 Terms of use 区块）。
   这一步无法用 API 代办，也是下载失败最常见的原因：未接受时请求会在提交阶段
   被拒，报 `Client has not agreed to the required terms and conditions`。
   已接受的许可列表可在个人资料页底部查看。
3. 在个人资料页生成 API Key，本地安装客户端：`pip install "cdsapi>=0.7.7"`。
4. 创建 `~/.cdsapirc`（内容见下载包中的 `.cdsapirc.example`）：

   ```
   url: https://cds.climate.copernicus.eu/api
   key: 你的API-Key
   ```

   **没有 UID 字段**。旧式 `uid:key` 凭证会让客户端走到已废弃的 LegacyClient
   分支而失败；地址也不要再用 `/api/v2` 或 `cds-beta`（均已停用）。
5. 在本页选好参数，下载 ZIP 脚本包，解压后**手动打开终端**执行脚本。
6. 脚本会等待 CDS 处理，下载并保留原始 NetCDF。时变数据另导出区域格点平均 CSV。

### 需要预知的限制

- **队列**：请求提交后进入 CDS 队列，状态从 queued 变为 running 可能需要数十分钟到数小时。
- **单批字段数上限**：ERA5-Land 小时 12000、
  ERA5-Land 月均值 100000、ERA5 单层与气压层各 120000。脚本按月和变量分批。
- **成本限额**：2025 年 4 月起 netCDF 请求另有成本限额，超限直接返回 403
  `cost limits exceeded`。
- **返回格式**：多变量或多文件请求**仍可能返回 ZIP**，脚本会自动解包。
- **时间维名**：新版 netCDF 的时间维可能是 `valid_time` 而非 `time`，脚本已兼容两者。
- **数据格式关键字**：`format` 已废弃，须用 `data_format` + `download_format`；
  缺省 `data_format` 会静默返回 GRIB 而不是 netCDF。
- **时效**：小时资料按 UTC 估计至约 6 天前。近实时资料可能在 2–3 个月后修订。
"""


def label_for(product, name, by_hour=False):
    """变量选择器显示文案：中文名（api_name，单位）。"""
    info = ERA5_PRODUCTS[product]["variables"][name]
    scale = SCALES.get(info.get("scale") or "", "")
    tail = "，%s" % scale if scale else ""
    daily = "/日" if product == MONTHLY and not by_hour and info["accumulated"] else ""
    short = " / ".join(dict.fromkeys((info["short"], info["nc_name"])))
    return f'{info["label"]}（{name} · {short}，{info["unit"]}{daily}{tail}）'


def _payload_preview(payload):
    """把请求体渲染为可照抄到 CDS 官网表单的纯文本。"""
    lines = []
    for key in ("variable", "product_type", "year", "month", "day", "time",
                "pressure_level", "area", "data_format", "download_format"):
        if key in payload:
            value = payload[key]
            shown = ", ".join(str(v) for v in value) if isinstance(value, list) else str(value)
            lines.append("%-16s %s" % (key, shown))
    return "\n".join(lines)


def _reset_preset_marker():
    """预设切换时清掉「已应用」标记，避免与手动改动互相覆盖。"""
    import streamlit as st
    st.session_state["_era5_preset_applied"] = None


def _apply_preset():
    """预设下拉的 on_change 回调：在本次 rerun 之前写入产品与各分组变量。"""
    import streamlit as st
    name = st.session_state.get("era5_preset_pick")
    spec = PRESETS.get(name)
    if not spec:
        return
    product = spec["product"]
    st.session_state["era5_product"] = product
    wanted = set(spec["variables"])
    meta = ERA5_PRODUCTS[product]
    for group in GROUP_ORDER:
        names = [n for n, info in meta["variables"].items() if info["group"] == group]
        if not names:
            continue
        st.session_state["era5_pick_%s_%s" % (product, group)] = \
            [n for n in names if n in wanted]
    st.session_state["_era5_preset_applied"] = name


def _switch_product(target):
    """「切换到支持该变量的产品」按钮的回调。"""
    import streamlit as st
    st.session_state["era5_product"] = target
    st.session_state["_era5_preset_applied"] = None


def render_era5_guide():
    """ERA5 CDS 数据获取引导（变量 catalogue + 参数配置 + 脚本包下载）。"""
    import streamlit as st
    from modules.ui.downloads import download_button

    st.caption("ERA5 数据由 Copernicus Climate Data Store (CDS) 提供。"
               "推荐在本页选好参数后下载脚本包，在自己电脑上运行（平台不接触你的 CDS 凭证）。")

    with st.expander("[说明] 如何获取 ERA5 数据", expanded=False):
        st.markdown(_HELP_GET_DATA)

    # ---- 常用组合预设 ----
    preset_names = ["不使用预设"] + list(PRESETS)
    st.selectbox("常用组合预设", preset_names, key="era5_preset_pick",
                 on_change=_apply_preset,
                 help="选择后自动切换产品并勾选该组合包含的变量；仍可手动增减")

    product = st.selectbox("数据产品", list(ERA5_PRODUCTS), key="era5_product",
                           on_change=_reset_preset_marker)
    meta = ERA5_PRODUCTS[product]

    # ---- 产品说明卡 ----
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("分辨率", meta["resolution"])
    c2.metric("字段数上限", "{:,}".format(meta["field_limit"]))
    c3.metric("时间范围", meta["coverage"])
    c4.metric("可选变量", len(meta["variables"]))
    st.caption(meta["notes"])
    st.link_button("[打开] 该数据集 CDS 页面", meta["url"])

    # ---- 时间范围 ----
    c5, c6 = st.columns(2)
    with c5:
        years = st.multiselect("年份", available_years(product), default=[2024],
                               key="era5_years",
                               help="可选择当年已发布的资料，实际更新时间以 CDS 为准")
    with c6:
        months = st.multiselect("月份", list(range(1, 13)), default=[1],
                                format_func=lambda m: "%d 月" % m,
                                key="era5_months")

    by_hour = product == MONTHLY and st.checkbox("按 UTC 小时分别求月均", key="era5_by_hour")
    days, times = None, None
    if meta["allow_day"]:
        days = st.multiselect("日期（月内）", _ALL_DAYS, default=_ALL_DAYS, key="era5_days")
    if meta["allow_day"] or by_hour:
        times = st.multiselect("UTC 时次", _ALL_HOURS, default=_ALL_HOURS, key="era5_times")
    # ---- 气压层（仅气压层产品）----
    pressure_levels = []
    if meta["type"] == "pressure":
        pressure_levels = st.multiselect(
            "气压层 (hPa)", list(PRESSURE_LEVELS), default=["500", "850"],
            key="era5_pressure_levels",
            help="共 37 个有效层次；位势高度需用位势换算（÷9.80665）")

    # ---- 变量选择（按分组）----
    # 分组多选是变量的唯一真相源：预设直接写入各分组键，用户取消勾选即刻生效。
    # 不设产品级汇总键，避免「汇总只增不减」导致取消勾选无效。
    st.write("**变量选择**")
    group_cols = st.columns(2)
    variables = []
    for idx, group in enumerate(GROUP_ORDER):
        names = [n for n, info in meta["variables"].items() if info["group"] == group]
        if not names:
            continue
        gkey = "era5_pick_%s_%s" % (product, group)
        if gkey not in st.session_state:
            defaults = {"2m_temperature", "2m_dewpoint_temperature", "surface_pressure",
                        "10m_u_component_of_wind", "10m_v_component_of_wind", "temperature", "geopotential"}
            st.session_state[gkey] = [n for n in names if n in defaults and group != "固定场"]
        else:
            # 防御：产品/预设变更后旧值可能不属于当前分组
            st.session_state[gkey] = [v for v in st.session_state[gkey] if v in names]
        with group_cols[idx % 2]:
            picked = st.multiselect(
                group, names, key=gkey,
                format_func=lambda n, p=product: label_for(p, n, by_hour),
                help="显示格式：中文名（API 变量名，单位，换算）")
        variables.extend(picked)
    variables = list(dict.fromkeys(variables))

    # ---- 不支持变量（可见但不可选，并给出替代路径）----
    unsupported = meta.get("unsupported") or {}
    if unsupported:
        st.write("**本产品不提供的变量**")
        for name, info in unsupported.items():
            cols = st.columns([4, 1])
            with cols[0]:
                st.caption("`%s`（%s）：%s" % (name, info["label"], info["reason"]))
            with cols[1]:
                target = info.get("switch_to")
                if target and target in ERA5_PRODUCTS:
                    st.button("切换到该产品", key="era5_switch_%s_%s" % (product, name),
                              on_click=_switch_product, args=(target,))

    # ---- 区域 ----
    st.write("**区域范围**")
    a1, a2, a3, a4 = st.columns(4)
    with a1:
        north = st.number_input("北界 (N)", value=41.0, min_value=-90.0,
                                max_value=90.0, step=0.1, key="era5_n")
    with a2:
        west = st.number_input("西界 (W)", value=115.0, min_value=-180.0,
                               max_value=180.0, step=0.1, key="era5_w")
    with a3:
        south = st.number_input("南界 (S)", value=39.0, min_value=-90.0,
                                max_value=90.0, step=0.1, key="era5_s")
    with a4:
        east = st.number_input("东界 (E)", value=118.0, min_value=-180.0,
                               max_value=180.0, step=0.1, key="era5_e")

    # ---- 组包与规模预警 ----
    if not variables or (not (years and months) and not all(meta["variables"][v]["invariant"] for v in variables)):
        st.info("请选择变量，时变资料还需要年份和月份。")
        return
    if meta["type"] == "pressure" and not pressure_levels:
        st.warning("气压层产品需要至少选择一个气压层。")
        return

    payload = build_payload(product, years, months, variables, pressure_levels,
                            [north, west, south, east], days=days, times=times, by_hour=by_hour)
    problems = validate_payload(product, payload)
    if problems:
        st.error("参数校验未通过：" + "；".join(problems))
        return

    try:
        batches = request_batches(product, payload)
    except ValueError as err:
        st.error(str(err))
        return
    count = sum(map(field_count, batches))
    st.caption(f"共 {count:,} 个字段 · {len(batches):,} 批 · 预计可用至 {latest_date(product)}")
    for message in plan_warnings(product, payload, batches):
        st.info(message)
    download_button(
        "[下载] ERA5 下载脚本包 (.zip)", data=build_script_pack(product, payload, batches),
        file_name="era5_download_pack.zip", mime="application/zip", use_container_width=True,
    )
    with st.expander("CDS 请求参数（第一批）", expanded=False):
        st.code(_payload_preview(batches[0]), language="text")
