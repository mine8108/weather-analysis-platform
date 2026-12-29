"""
气象数据交互分析平台 - 配置模块
包含：国家预警标准阈值、字段映射、风力等级表、防御指南文本、配色方案
"""

import re

# ============================================================
# 一、字段映射：常见气象数据列名 → 标准字段名
# ============================================================
FIELD_ALIASES = {
    # ---- 时间戳 (扩展) ----
    "时间": "timestamp",
    "日期": "timestamp",
    "时刻": "timestamp",
    "datetime": "timestamp",
    "date": "timestamp",
    "time": "timestamp",
    "valid_time": "timestamp",
    "观测时间": "timestamp",
    "观测时次": "timestamp",
    "记录时间": "timestamp",
    "采集时间": "timestamp",
    "数据时间": "timestamp",
    "资料时间": "timestamp",
    "年月日": "timestamp",
    "TIMESTAMP": "timestamp",
    "obs_time": "timestamp",
    "record_time": "timestamp",
    "温度": "temperature",
    "气温": "temperature",
    "temp": "temperature",
    "温度(℃)": "temperature",
    "temperature": "temperature",
    "t2m": "temperature",
    "2m_temperature": "temperature",
    "气压": "pressure",
    "本站气压": "pressure",
    "海平面气压": "sea_level_pressure",
    "海平面气压(hPa)": "sea_level_pressure",
    "海平面气压（hPa）": "sea_level_pressure",
    "pressure": "pressure",
    "pres": "pressure",
    "sp": "pressure",
    "surface_pressure": "pressure",
    "msl": "sea_level_pressure",
    "mslp": "sea_level_pressure",
    "pressure_msl": "sea_level_pressure",
    "mean_sea_level_pressure": "sea_level_pressure",
    "sea_level_pressure": "sea_level_pressure",
    "pressure_level_hpa": "pressure_level_hpa",
    "气压层(hPa)": "pressure_level_hpa",
    "气压层（hPa）": "pressure_level_hpa",
    "湿度": "humidity",
    "相对湿度": "humidity",
    "rh": "humidity",
    "humidity": "humidity",
    "r": "humidity",
    "relative_humidity": "humidity",
    "比湿": "specific_humidity",
    "specific_humidity": "specific_humidity",
    "q": "specific_humidity",
    "露点温度": "dewpoint",
    "露点": "dewpoint",
    "dewpoint_temperature": "dewpoint",
    "dewpoint": "dewpoint",
    "d2m": "dewpoint",
    "2m_dewpoint_temperature": "dewpoint",
    "风速": "wind_speed",
    "wind_speed": "wind_speed",
    "ws": "wind_speed",
    "10m_wind_speed": "wind_speed",
    "si10": "wind_speed",
    "风向": "wind_direction",
    "wind_direction": "wind_direction",
    "wd": "wind_direction",
    "10m_wind_direction": "wind_direction",
    "纬向风": "wind_u",
    "u_component_of_wind": "wind_u",
    "u10": "wind_u",
    "10m_u_component_of_wind": "wind_u",
    "u": "wind_u",
    "经向风": "wind_v",
    "v_component_of_wind": "wind_v",
    "v10": "wind_v",
    "10m_v_component_of_wind": "wind_v",
    "v": "wind_v",
    "云量": "cloud_cover",
    "总云量": "cloud_cover",
    "cloud": "cloud_cover",
    "cloud_cover": "cloud_cover",
    "tcc": "cloud_cover",
    "total_cloud_cover": "cloud_cover",
    "能见度": "visibility",
    "visibility": "visibility",
    "vis": "visibility",
    "天气现象": "weather_code",
    "天气码": "weather_code",
    "weather": "weather_code",
    "weather_code": "weather_code",
    "降水量": "precipitation",
    "降雨量": "precipitation",
    "雨量": "precipitation",
    "precipitation": "precipitation",
    "precip": "precipitation",
    "tp": "precipitation",
    "total_precipitation": "precipitation",
    "位势高度": "geopotential",
    "位势": "geopotential",
    "geopotential": "geopotential",
    "z": "geopotential",
    "地表温度": "skin_temperature",
    "skin_temperature": "skin_temperature",
    "skt": "skin_temperature",
    "垂直速度": "vertical_velocity",
    "vertical_velocity": "vertical_velocity",
    "w": "vertical_velocity",
    "雪深": "snow_depth",
    "snow_depth": "snow_depth",
    "sd": "snow_depth",
    "站点": "station_id",
    "站号": "station_id",
    "station": "station_id",
    "station_id": "station_id",
    "经度": "longitude",
    "纬度": "latitude",
    "lon": "longitude",
    "lat": "latitude",
    "longitude": "longitude",
    "latitude": "latitude",
    # ---- 英文列名（Excel/METAR 常用） ----
    "windSpeed": "wind_speed",
    "wind_speed": "wind_speed",
    "windDirection": "wind_direction",
    "wind_direction": "wind_direction",
    "meanWindSpeed": "mean_wind_speed",
    "mean_wind_speed": "mean_wind_speed",
    "temperature": "temperature",
    "humidity": "humidity",
    "pressure": "pressure",
    "precipitation": "precipitation",
    "cloud_cover": "cloud_cover",
    "visibility": "visibility",
    "weather_code": "weather_code",
    "station_id": "station_id",
    "Unnamed: 0": "timestamp",  # pandas 读取无标题列时的默认名
    "unnamed": "timestamp",
    "timestamp": "timestamp",
    "time": "timestamp",
    "date": "timestamp",
    "datetime": "timestamp",
    "obs_time": "timestamp",
    "record_time": "timestamp",
    "t": "timestamp",
    "TIMESTAMP": "timestamp",
    # 补充时间相关列
    "观测时间": "timestamp",
    "观测时次": "timestamp",
    "记录时间": "timestamp",
    "采集时间": "timestamp",
    "数据时间": "timestamp",
    "资料时间": "timestamp",
    "年月日": "timestamp",
    "时刻": "timestamp",
    "时间": "timestamp",
    "日期": "timestamp",

    # ---- 大气污染物 ----
    "二氧化硫": "so2",
    "so2": "so2",
    "SO2": "so2",
    "SO₂": "so2",
    "硫氧化物": "so2",
    "氮氧化物": "nox",
    "nox": "nox",
    "NOx": "nox",
    "NOX": "nox",
    "二氧化氮": "no2",
    "NO₂": "no2",
    "NO2": "no2",
    "no2": "no2",
    "总悬浮颗粒物": "tsp",
    "tsp": "tsp",
    "TSP": "tsp",
    "pm2.5": "pm25",
    "PM2.5": "pm25",
    "pm2_5": "pm25",
    "PM2_5": "pm25",
    "细颗粒物": "pm25",
    "pm10": "pm10",
    "PM10": "pm10",
    "pm_10": "pm10",
    "PM_10": "pm10",
    "可吸入颗粒物": "pm10",
}

STANDARD_FIELDS = [
    "timestamp", "temperature", "pressure", "sea_level_pressure", "pressure_level_hpa", "humidity",
    "wind_speed", "wind_direction", "cloud_cover", "visibility",
    "weather_code", "precipitation", "station_id", "longitude", "latitude",
    "so2", "nox", "no2", "tsp", "pm25", "pm10",
]

# 各字段的有效范围
FIELD_RANGES = {
    "temperature": (-50, 55),
    "pressure": (500, 1100),
    "sea_level_pressure": (850, 1100),
    "humidity": (0, 100),
    "wind_speed": (0, 75),
    "wind_direction": (0, 360),
    "cloud_cover": (0, 10),
    "visibility": (0, 100),
    "precipitation": (0, 500),
    # 大气污染物
    "so2": (0, 500),       # SO₂ μg/m³
    "nox": (0, 500),       # NOx μg/m³
    "no2": (0, 500),       # NO₂ μg/m³
    "tsp": (0, 1000),      # TSP μg/m³
    "pm25": (0, 500),      # PM2.5 μg/m³
    "pm10": (0, 1000),     # PM10 μg/m³
}

# ============================================================
# 二、国家预警标准阈值（气象灾害预警信号发布与传播办法·第16号令）
# ============================================================

# --- 高温预警 ---
HIGH_TEMP_WARNING = {
    "黄色": {"condition": "连续3天日最高气温≥35℃", "temp": 35, "days": 3, "icon": "[晴]"},
    "橙色": {"condition": "24h内最高气温≥37℃", "temp": 37, "hours": 24, "icon": "[火]"},
    "红色": {"condition": "24h内最高气温≥40℃", "temp": 40, "hours": 24, "icon": "[红]"},
}

# --- 寒潮预警 ---
COLD_WAVE_WARNING = {
    "蓝色": {
        "icon": "[蓝]",
        "temp_drop": 8, "min_temp": 4, "hours": 48, "wind_level": 5,
        "condition": "48h降温≥8℃且最低气温≤4℃"
    },
    "黄色": {
        "icon": "[黄]",
        "temp_drop": 10, "min_temp": 4, "hours": 24, "wind_level": 6,
        "condition": "24h降温≥10℃且最低气温≤4℃"
    },
    "橙色": {
        "icon": "[橙]",
        "temp_drop": 12, "min_temp": 0, "hours": 24, "wind_level": 6,
        "condition": "24h降温≥12℃且最低气温≤0℃"
    },
    "红色": {
        "icon": "[红]",
        "temp_drop": 16, "min_temp": 0, "hours": 24, "wind_level": 6,
        "condition": "24h降温≥16℃且最低气温≤0℃"
    },
}

# --- 大风预警 ---
GALE_WARNING = {
    "蓝色": {
        "icon": "[蓝]",
        "avg_wind": 10.8, "gust": None, "hours": 24,
        "condition": "24h内平均风力≥6级(10.8m/s)或阵风≥7级"
    },
    "黄色": {
        "icon": "[黄]",
        "avg_wind": 17.2, "gust": None, "hours": 12,
        "condition": "12h内平均风力≥8级(17.2m/s)或阵风≥9级"
    },
    "橙色": {
        "icon": "[橙]",
        "avg_wind": 24.5, "gust": None, "hours": 6,
        "condition": "6h内平均风力≥10级(24.5m/s)或阵风≥11级"
    },
    "红色": {
        "icon": "[红]",
        "avg_wind": 32.7, "gust": None, "hours": 6,
        "condition": "6h内平均风力≥12级(32.7m/s)或阵风≥13级"
    },
}

# --- 大雾预警 ---
FOG_WARNING = {
    "黄色": {"icon": "[黄]", "visibility": 500, "hours": 12,
              "condition": "能见度<500m"},
    "橙色": {"icon": "[橙]", "visibility": 200, "hours": 6,
              "condition": "能见度<200m"},
    "红色": {"icon": "[红]", "visibility": 50, "hours": 2,
              "condition": "能见度<50m"},
}

# --- 暴雨预警 ---
RAINSTORM_WARNING = {
    "蓝色": {"icon": "[蓝]", "rain": 50, "hours": 12,
              "condition": "12h降雨量≥50mm"},
    "黄色": {"icon": "[黄]", "rain": 50, "hours": 6,
              "condition": "6h降雨量≥50mm"},
    "橙色": {"icon": "[橙]", "rain": 50, "hours": 3,
              "condition": "3h降雨量≥50mm"},
    "红色": {"icon": "[红]", "rain": 100, "hours": 3,
              "condition": "3h降雨量≥100mm"},
}

# --- 霜冻预警 ---
FROST_WARNING = {
    "蓝色": {"icon": "[蓝]", "ground_temp": 0, "hours": 48,
              "condition": "48h内地面最低温度≤0℃"},
    "黄色": {"icon": "[黄]", "ground_temp": -3, "hours": 24,
              "condition": "24h内地面最低温度≤-3℃"},
    "橙色": {"icon": "[橙]", "ground_temp": -5, "hours": 24,
              "condition": "24h内地面最低温度≤-5℃"},
}

# --- 雷电预警 ---
THUNDER_WARNING = {
    "黄色": {"icon": "[雷电]", "condition": "6h内可能发生雷电活动"},
    "橙色": {"icon": "[雷电]", "condition": "2h内发生雷电可能性很大"},
    "红色": {"icon": "[雷电]", "condition": "2h内发生雷电可能性非常大"},
}

# --- 霾预警 ---
HAZE_WARNING = {
    "黄色": {"icon": "[黄]", "visibility": 3000, "hours": 12,
              "condition": "能见度<3000m（霾）"},
    "橙色": {"icon": "[橙]", "visibility": 2000, "hours": 6,
              "condition": "能见度<2000m（霾）"},
}

# 预警颜色 → 等级串，全项目唯一生成方式。
# 八个预警表里的 "level" 字段不再手写，由下面的循环从本表注入，
# 避免 Ⅰ/Ⅱ/Ⅲ 与 I/II/III 两套写法同时进报告。
LEVEL_LABELS = {"红色": "Ⅰ级", "橙色": "Ⅱ级", "黄色": "Ⅲ级", "蓝色": "Ⅳ级"}

_WARNING_TABLES = (
    HIGH_TEMP_WARNING, COLD_WAVE_WARNING, GALE_WARNING, FOG_WARNING,
    RAINSTORM_WARNING, FROST_WARNING, THUNDER_WARNING, HAZE_WARNING,
)


def level_label(level):
    """预警颜色 → 等级串；未知颜色原样返回。"""
    return LEVEL_LABELS.get(level, str(level))


for _table in _WARNING_TABLES:
    for _color, _rule in _table.items():
        _rule["level"] = level_label(_color)

# ============================================================
# 三、蒲福风力等级表
# ============================================================
BEAUFORT_SCALE = {
    0: {"name": "无风", "speed_range": (0, 0.2)},
    1: {"name": "软风", "speed_range": (0.3, 1.5)},
    2: {"name": "轻风", "speed_range": (1.6, 3.3)},
    3: {"name": "微风", "speed_range": (3.4, 5.4)},
    4: {"name": "和风", "speed_range": (5.5, 7.9)},
    5: {"name": "清风", "speed_range": (8.0, 10.7)},
    6: {"name": "强风", "speed_range": (10.8, 13.8)},
    7: {"name": "劲风", "speed_range": (13.9, 17.1)},
    8: {"name": "大风", "speed_range": (17.2, 20.7)},
    9: {"name": "烈风", "speed_range": (20.8, 24.4)},
    10: {"name": "狂风", "speed_range": (24.5, 28.4)},
    11: {"name": "暴风", "speed_range": (28.5, 32.6)},
    12: {"name": "台风/飓风", "speed_range": (32.7, 999)},
}

WIND_DIRECTIONS = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE",
                   "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"]

# ============================================================
# 共享工具：字段标签、预警等级、暗色模式
# ============================================================
FIELD_LABELS = {
    "timestamp": "时间", "temperature": "气温 (℃)", "pressure": "气压 (hPa)",
    "sea_level_pressure": "海平面气压 (hPa)", "pressure_level_hpa": "气压层 (hPa)",
    "humidity": "湿度 (%)", "wind_speed": "风速 (m/s)",
    "wind_direction": "风向", "precipitation": "降水 (mm)",
    "visibility": "能见度 (km)", "cloud_cover": "云量",
    "so2": "SO₂ (μg/m³)", "nox": "NOx (μg/m³)", "no2": "NO₂ (μg/m³)",
    "pm25": "PM2.5 (μg/m³)", "pm10": "PM10 (μg/m³)", "tsp": "TSP (μg/m³)",
    "apparent_temperature": "体感温度 (℃)",
}

WARN_LEVEL_ORDER = {"红色": 0, "橙色": 1, "黄色": 2, "蓝色": 3}


def _is_dark():
    """判断当前是否为暗色模式"""
    import streamlit as st
    return st.session_state.get("dark_mode", False)


def get_beaufort_level(speed_ms):
    """根据风速(m/s)返回蒲福风级"""
    for level, info in sorted(BEAUFORT_SCALE.items()):
        lo, hi = info["speed_range"]
        if lo <= speed_ms <= hi:
            return level, info["name"]
    return 12, "台风/飓风"


def get_wind_direction_name(deg):
    """将风向角度转为16方位名"""
    idx = int((deg + 11.25) / 22.5) % 16
    return WIND_DIRECTIONS[idx]


def get_dominant_wind_direction(deg_series):
    """计算频率主导风向（与 get_wind_direction_name 同分区，与玫瑰图一致）。
    返回 (主导方向名, 频率, 次数)。"""
    if deg_series is None or len(deg_series) == 0:
        return None, 0, 0
    counts = {}
    for d in deg_series:
        d_name = get_wind_direction_name(d)
        counts[d_name] = counts.get(d_name, 0) + 1
    n = len(deg_series)
    dominant = max(counts, key=counts.get)
    freq = counts[dominant] / n
    return dominant, freq, counts[dominant]


# ============================================================
# 四、防御指南文本库（公众出行 + 农业生产）
# ============================================================

# 公众出行建议
PUBLIC_ADVICE = {
    "高温": {
        "黄色": "午后尽量减少户外活动；对老弱病幼人群提供防暑降温指导；高温作业人员需采取防护措施。",
        "橙色": "尽量避免高温时段户外活动；缩短高温作业连续工作时间；注意用电安全，防范电力负载过大引发火灾。",
        "红色": "停止户外露天作业（特殊行业除外）；对老弱病幼人群采取保护措施；特别注意防火。",
    },
    "寒潮": {
        "蓝色": "注意添衣保暖；对热带作物采取防护措施；做好防风准备。",
        "黄色": "注意添衣保暖，照顾好老弱病人；牲畜家禽及农作物采取防寒措施；做好防风工作。",
        "橙色": "注意防寒保暖；农业、水产业、畜牧业采取防霜冻冰冻等防寒措施；做好防风工作。",
        "红色": "注意防寒保暖；农业水产业畜牧业积极采取防霜冻冰冻措施；做好防风工作。",
    },
    "大风": {
        "蓝色": "关好门窗，加固搭建物；行人少骑自行车，勿在广告牌等下方逗留；注意森林防火。",
        "黄色": "停止户外高空危险作业；危房人员转移至避风场所；加固港口设施。",
        "橙色": "中小学校及单位停课停业；人员减少外出；切断危险电源；机场铁路高速公路采取措施保障安全。",
        "红色": "人员尽可能留在室内；不要随意外出；机场铁路高速公路采取交通安全管制措施。",
    },
    "大雾": {
        "黄色": "机场、高速公路加强交通管理；驾驶人员注意雾的变化，小心驾驶；户外活动注意安全。",
        "橙色": "驾驶人员严格控制车速；机场高速公路轮渡加强调度指挥；减少户外活动。",
        "红色": "适时采取交通安全管制（机场停飞、高速封闭、轮渡停航）；不要进行户外活动。",
    },
    "暴雨": {
        "蓝色": "检查城市农田排水系统；驾驶人员注意道路积水；学校幼儿园保证学生安全。",
        "黄色": "交通管制强降雨路段；切断低洼地带危险电源；转移危房居民。",
        "橙色": "切断有危险的室外电源，暂停户外作业；处于危险地带的单位停课停业；防范山洪滑坡泥石流。",
        "红色": "停止集会、停课、停业（特殊行业除外）；做好山洪滑坡泥石流等灾害防御和抢险。",
    },
    "雷电": {
        "黄色": "密切关注天气，尽量避免户外活动。",
        "橙色": "留在室内并关好门窗；户外人员躲入有防雷设施的建筑物或汽车内；勿在树下塔吊下避雨。",
        "红色": "躲入有防雷设施的建筑物内；切勿接触天线水管金属门窗等；密切注意预警发布。",
    },
    "霜冻": {
        "蓝色": "对农作物蔬菜花卉采取防护措施；关注霜冻预警信息。",
        "黄色": "对农作物采取田间灌溉等防霜冻措施；对蔬菜花卉采取覆盖喷洒防冻液等措施。",
        "橙色": "对农作物蔬菜花卉瓜果林业育种采取积极应对措施，尽量减少损失。",
    },
}

# 农业生产建议
AGRI_ADVICE = {
    "高温": {
        "黄色": "及时灌溉降温，保持土壤湿度；设施农业注意通风降温；禽畜舍加强通风和遮阳。",
        "橙色": "增加灌溉频次；大棚覆盖遮阳网；禽畜采取喷淋降温措施；暂停白天施药和施肥。",
        "红色": "全面启动抗旱灌溉设备；设施农业强制通风降温；禽畜舍喷淋+风扇降温；停止一切田间作业。",
    },
    "寒潮": {
        "蓝色": "设施农业检查棚膜完整性；果园采取熏烟防霜；禽畜舍关闭门窗。",
        "黄色": "大棚加盖保温被；果园树干涂白；禽畜舍增加保温层；热带作物覆盖防寒。",
        "橙色": "设施农业启动加温设备；果园全面熏烟防霜；水产养殖加深水位；不耐寒畜禽转入暖棚。",
        "红色": "设施农业全力保温增温；全面防护农林作物；水产养殖应急增温；暂停一切室外农事活动。",
    },
    "大风": {
        "蓝色": "加固大棚压膜线；收起晾晒物；检查禽畜舍牢固性。",
        "黄色": "停止喷药和灌溉作业；加固设施农业骨架；收起室外农具。",
        "橙色": "全面检查加固农业设施；大棚采取防风加固措施；暂停一切高空农事作业。",
        "红色": "设施农业全面加固；人员撤离农业设施；暂停所有户外农事活动。",
    },
    "大雾": {
        "黄色": "推迟露天施药作业；设施农业注意调控温湿度；注意运输安全。",
        "橙色": "停止露天施药；设施农业减少通风；推迟采收和运输。",
        "红色": "暂停一切田间作业；设施农业密闭管理；停止农产品运输。",
    },
    "暴雨": {
        "蓝色": "清沟排水；检查农田排水系统；设施农业检查排水沟。",
        "黄色": "疏通田间排水沟渠；加固大棚基础；鱼塘检查防逃设施。",
        "橙色": "全力疏通排水系统；设施农业加固防涝；鱼塘设置防逃网；暂停施肥和施药。",
        "红色": "紧急排水排涝；设施农业全力防护；水产养殖应急防逃；暂停一切农事活动。",
    },
    "霜冻": {
        "蓝色": "对蔬菜花卉覆盖薄膜或无纺布；果园准备熏烟材料；冬小麦镇压保墒。",
        "黄色": "蔬菜大棚加盖草帘；果园夜间熏烟防霜；喜温作物提前收获；灌溉提高地温。",
        "橙色": "全面覆盖保护蔬菜花卉；果园集中熏烟；大棚加温；已成熟作物紧急抢收。",
    },
}


# ============================================================
# 四-2、生活出行指南指标元数据
# ============================================================
# key -> (图标, 中文名)，供 nwp_forecast 与 reporter 共享
LIFE_INDEX_META = {
    "clothing":  ("[衣]", "穿衣指数"),
    "umbrella":  ("[伞]", "带伞建议"),
    "comfort":   ("[感]", "体感舒适度"),
    "exercise":  ("[动]", "运动指数"),
    "uv":        ("[紫]", "紫外线"),
    "carwash":   ("[洗]", "洗车指数"),
    "drying":    ("[晒]", "晾晒指数"),
}


# ============================================================
# 五、配色方案
# ============================================================
# 配色已全部迁到 modules/design_tokens.py（唯一真相源）。config 不再保留
# hex 颜色表：同色两处定义必然漂移，且旧表会诱使新代码继续引用它。
# 模块内联样式用 design_tokens.color_var(key) → var(--token)，随主题切换；
# 图表参数用 design_tokens.color_value(key) → 当前主题的具体色值。

# ============================================================
# 七、大气环境质量标准 (GB 3095 达标限值 + HJ 633 AQI 分指数)
# ============================================================
# HJ 633—2026 第 4 章和 5.3.1。实时报以逐时浓度计算，颗粒物取 24 h 对应的分指数断点。
# https://www.mee.gov.cn/ywgz/fgbz/bz/bzwb/jcffbz/202602/W020260225366493492011.pdf
AQI_STANDARD_LABEL = "HJ 633—2026"

# (浓度下限, 浓度上限, IAQI 下限, IAQI 上限)。相邻线段共用端点。
# CO 以 mg/m³ 输入，其他污染物以 μg/m³ 输入。SO₂ 1 h 表到 200。
AQI_BREAKPOINTS = {
    "pm25": [(0, 35, 0, 50), (35, 60, 50, 100), (60, 115, 100, 150),
             (115, 150, 150, 200), (150, 250, 200, 300), (250, 350, 300, 400),
             (350, 500, 400, 500)],
    "pm10": [(0, 50, 0, 50), (50, 120, 50, 100), (120, 250, 100, 150),
             (250, 350, 150, 200), (350, 420, 200, 300), (420, 500, 300, 400),
             (500, 600, 400, 500)],
    "so2": [(0, 150, 0, 50), (150, 500, 50, 100), (500, 650, 100, 150),
            (650, 800, 150, 200)],
    "no2": [(0, 100, 0, 50), (100, 200, 50, 100), (200, 700, 100, 150),
            (700, 1200, 150, 200), (1200, 2340, 200, 300),
            (2340, 3090, 300, 400), (3090, 3840, 400, 500)],
    "co": [(0, 5, 0, 50), (5, 10, 50, 100), (10, 35, 100, 150), (35, 60, 150, 200),
           (60, 90, 200, 300), (90, 120, 300, 400), (120, 150, 400, 500)],
    "o3": [(0, 160, 0, 50), (160, 200, 50, 100), (200, 300, 100, 150),
           (300, 400, 150, 200), (400, 800, 200, 300),
           (800, 1000, 300, 400), (1000, 1200, 400, 500)],
}

AQI_LEVELS = {
    1:  {"range": (0, 50),     "label": "优",     "en": "Excellent",           "color": "#2f7d4f"},
    2:  {"range": (51, 100),   "label": "良",     "en": "Good",                "color": "#7d6210"},
    3:  {"range": (101, 150),  "label": "轻度污染", "en": "Lightly Polluted",    "color": "#a85f1e"},
    4:  {"range": (151, 200),  "label": "中度污染", "en": "Moderately Polluted",  "color": "#a8443f"},
    5:  {"range": (201, 300),  "label": "重度污染", "en": "Heavily Polluted",     "color": "#7d3d60"},
    6:  {"range": (301, 500),  "label": "严重污染", "en": "Severely Polluted",    "color": "#8a3040"},
}

# 健康建议（按 AQI 等级，分指数口径见 AQI_STANDARD_LABEL）
AQI_ADVICE = {
    "优":     "空气质量令人满意，基本无空气污染，各类人群可正常活动。",
    "良":     "空气质量可接受，某些污染物可能对极少数异常敏感人群健康有较弱影响。",
    "轻度污染": "易感人群症状有轻度加剧，健康人群出现刺激症状。儿童、老年人及心脏病、呼吸系统疾病患者应减少长时间、高强度的户外锻炼。",
    "中度污染": "进一步加剧易感人群症状，可能对健康人群心脏、呼吸系统有影响。儿童、老年人及心脏病、呼吸系统疾病患者避免长时间、高强度的户外锻炼，一般人群适量减少户外运动。",
    "重度污染": "心脏病和肺病患者症状显著加剧，运动耐受力降低，健康人群普遍出现症状。儿童、老年人和心脏病、肺病患者应停留在室内，停止户外运动，一般人群减少户外运动。",
    "严重污染": "健康人群运动耐受力降低，有明显强烈症状，提前出现某些疾病。儿童、老年人和病人应停留在室内，避免体力消耗，一般人群避免户外活动。",
}

# GB 3095—2026 表 1、表 2 与表 4。二级日均浓度对照，μg/m³。
# https://www.mee.gov.cn/xxgk2018/xxgk/xxgk01/202602/W020260224700452407278.pdf
LIMIT_STANDARD_LABEL = "GB 3095—2026 二级日均限值"
AIR_DAILY_LIMITS = (
    ("2026-03-01", {"pm25": 60, "pm10": 120, "so2": 150, "no2": 80, "nox": 100}),
    ("2031-01-01", {"pm25": 50, "pm10": 100, "so2": 50, "no2": 50, "nox": 100}),
)
AIR_DAILY_MIN_HOURS = 20

# 预警级别样式（与 design_tokens 的 warn-4/3/2/1 同源）
WARN_STYLES = {
    "蓝色": {"color": "#1f5c9e", "bg": "#e6f0ff", "text_color": "white"},
    "黄色": {"color": "#8a6410", "bg": "#fff8e6", "text_color": "#333"},
    "橙色": {"color": "#a8561f", "bg": "#fff0e6", "text_color": "white"},
    "红色": {"color": "#a82c22", "bg": "#ffe6e6", "text_color": "white"},
}

# ============================================================
# 六、Streamlit 页面配置
# ============================================================
# 应用版本号：每次发布时 bump，页面脚注展示，用于线上版本快速辨识
# 2.3.0：主题系统重构（token 单一真相源 + 统一暗色覆盖层 + 会话级明暗切换）
# 2.3.1：AQI 口径统一（modules/aqi + 如实标注 HJ 633-2012）、ERA5 变量 catalogue
#        与脚本包交付、侧边栏 14 章用户手册、智能分析 Tab 转型为 AI 读图解析
# 2.3.2：读图图片编码改为「能不改就不改」——未缩放且为 PNG/JPEG 时原样提交，
#        需要重编码时在 JPEG 与 PNG 中取更小者（真实天气图实测：PNG 64 KB 原被
#        转成 JPEG 85 KB，GIF 35 KB 更会变 181 KB）
# 2.3.3：读图调用失败时给出可诊断现场（finish_reason / 模型名 / 原始响应片段），
#        并兼容 content 为分片列表的正常响应（线上实测曾误报「返回了空内容」）
# 2.3.4：输出预算 1600 → 4096，并支持 LLM_VISION_MAX_TOKENS 覆盖。线上实测
#        所配模型先用 2784 字 reasoning_content 吃光预算，正文未开始即结束
# 2.3.5：本地真机实测把预算定到 16000——双图 reasoning 用掉 10437 tokens，
#        4096 仍不够；确认所配模型确实能读图，六段正文约 1100 tokens
# 2.3.6：读图用量记账与配额——单次输出上限 2 万 token、每会话 5 次尝试
#        （失败同样计费故按尝试计数），并显示本会话累计真实消耗
# 2.3.7：读图配额升级为服务端每用户每日配额（次数 + token 双维度，刷新不可
#        绕过），管理员可在面板按用户调配额。新增 sql/schema.sql 第 9 节，
#        升级后需重跑一次 schema.sql
# 2.3.8：修复报告导出静默丢图——报告与图片的对应关系在生成那刻固化，导出不再
#        读当前上传区（上传区会被任意一次重跑清空，导致 docx 没有内嵌原图）
# 2.3.9：读图配额调整为每人每日 10 次 / 80,000 token；单次最多上传 5 张、
#        单图 1.5 MB、合计 7.5 MB；移除单次 token 上限，token 只受每日配额约束。
#        sql/schema.sql 第 9 节新增一次性迁移，升级后重跑脚本可把仍为旧默认
#        配额的用户迁到新默认。
# 2.4.0：六模块工作台、全站天气带、城市预报联动与 41 城地标彩蛋。
APP_VERSION = "2.4.0"

PAGE_CONFIG = {
    "page_title": "气象数据交互分析平台",
    "page_icon": "W",
    "layout": "wide",
    "initial_sidebar_state": "expanded",
}

# ============================================================
# 七、新手引导内容
# ============================================================
ONBOARDING_STEPS = [
    {
        "icon": "📂",
        "title": "步骤一：导入数据",
        "desc": "上传 CSV / Excel 文件，或通过 API 获取 Open-Meteo 在线数据",
        "action": "前往导入",
        "tab_idx": 0,
    },
    {
        "icon": "📊",
        "title": "步骤二：可视化分析",
        "desc": "查看时间序列图、风向玫瑰图、散点矩阵等 7 类图表",
        "action": "前往图表",
        "tab_idx": 1,  # 与 Tab 顺序一致：可视化已互换至数值预报之前
    },
    {
        "icon": "📤",
        "title": "步骤三：导出报告",
        "desc": "生成含图表嵌入的 Word 专业分析报告或通俗版摘要",
        "action": "前往导出",
        "tab_idx": 4,
    },
]

# ============================================================
# 七、天气现象编码表（WMO 部分常见码）
# ============================================================
WMO_WEATHER_CODES = {
    0: "晴/无重要天气",
    1: "云量减少",
    2: "云量无变化",
    3: "云量增加",
    4: "烟/霾",
    5: "霾",
    10: "轻雾",
    11: "浅雾/碎雾",
    12: "连续薄雾",
    20: "毛毛雨（间歇/轻微）",
    21: "毛毛雨（连续/轻微）",
    50: "间歇性小雨",
    51: "连续性小雨",
    60: "间歇性中雨",
    61: "连续性中雨",
    70: "间歇性小雪",
    71: "连续性小雪",
    80: "阵雨",
    81: "中阵雨",
    82: "强阵雨",
    85: "小阵雪",
    86: "中或强阵雪",
    95: "雷暴（小或中）",
    96: "雷暴伴有冰雹（小或中）",
    97: "强雷暴",
    99: "强雷暴伴有冰雹",
}


# ============================================================
# 八、全局调试模式与单图崩溃防护
# ============================================================
def get_debug_mode():
    """返回当前调试模式。

    安全修复（SEC-12）：调试输出必须由部署方显式开启（Secrets 里
    ``DEBUG_MODE = true``）且本会话勾选调试开关，二者同时成立才生效。
    仅靠侧边栏 checkbox 的话，任何登录用户都能让完整堆栈显示在自己页面上。
    """
    try:
        import streamlit as st

        enabled = st.secrets.get("DEBUG_MODE", False)
        if isinstance(enabled, str):
            enabled = enabled.strip().lower() in ("1", "true", "yes", "on")
        return bool(enabled) and bool(st.session_state.get("debug_mode", False))
    except Exception:
        return False


_SAFE_FILENAME_RE = re.compile(r"[^\w\u4e00-\u9fff\- ]+", re.UNICODE)


def safe_download_name(label, ext=".html"):
    """下载文件名白名单（SEC-40）。

    只保留字母/数字/下划线/中文/连字符/空格，其余替换为下划线并截断。
    当前调用点都是常量，这里是接口层兜底，防止未来把用户数据传进 file_name。
    """
    stem = _SAFE_FILENAME_RE.sub("_", str(label or "")).strip(" ._")[:80]
    return (stem or "chart") + ext


def safe_chart(fig, section_label, *, use_container_width=True, key=None):
    """受保护的图表渲染：正常模式显式错误报告，异常时捕获并显示分层次、通俗化的错误摘要。

    参数：
      fig: plotly Figure 对象
      section_label: 图表区块名称（如 "温度时序图"），用于错误报告中定位

    主题：这是全应用唯一的图表渲染出口，因此在这里统一套用图表模板，
    并显式传 ``theme=None`` 关闭 Streamlit 的前端主题覆盖——否则
    Streamlit 会用它自己的（config.toml 里钉死的亮色）主题盖掉
    figure 的 layout，图表在暗色模式下就会露白底、黑字看不见。
    """
    import streamlit as st
    import traceback

    try:
        from modules import chart_theme

        chart_theme.register()
        chart_theme.apply(fig)

        kwargs = {"use_container_width": use_container_width, "theme": None}
        if key:
            kwargs["key"] = key
        st.plotly_chart(fig, **kwargs)
        # 导出按钮
        export_key = f"export_{key}" if key else None
        if export_key:
            html_bytes = fig.to_html(include_plotlyjs="cdn", full_html=False).encode("utf-8")
            from modules.ui.downloads import download_button
            download_button(
                label="📥 导出 HTML",
                data=html_bytes,
                file_name=safe_download_name(section_label),
                mime="text/html",
                key=export_key,
            )
    except Exception as e:
        debug = get_debug_mode()
        err_type = type(e).__name__

        # 通俗化错误摘要：从 Python 异常类型映射到中文描述
        _FRIENDLY_MAP = {
            "ValueError": "参数值越界",
            "TypeError": "类型不匹配",
            "KeyError": "缺少必要字段",
            "IndexError": "数组下标越界",
            "AttributeError": "对象属性缺失",
            "RuntimeError": "运行时异常",
        }
        cause = _FRIENDLY_MAP.get(err_type, f"未知错误 ({err_type})")

        if debug:
            # 调试模式：折叠显示完整 traceback 供排查
            st.warning(f"[图表 {cause}] 「{section_label}」渲染失败，详细信息如下。")
            st.code(traceback.format_exc(), language="python")
        else:
            # 普通模式：一行可读摘要
            st.error(
                f"[图表 {cause}] 「{section_label}」渲染失败，"
                f"可在侧边栏开启「调试模式」查看详情。"
            )


# ============================================================
# 九、常见错误中文翻译表（供 safe_chart 之外独立使用）
# ============================================================
ERROR_TRANSLATIONS = {
    "ValueError": "参数值越界",
    "TypeError": "类型不匹配",
    "KeyError": "缺少必要字段",
    "IndexError": "数组下标越界",
    "AttributeError": "对象属性缺失",
    "RuntimeError": "运行时异常",
    "ConnectionError": "网络连接失败",
    "TimeoutError": "请求超时",
    "OSError": "文件系统错误",
    "FileNotFoundError": "文件未找到",
    "PermissionError": "无权限访问",
    "MemoryError": "内存不足",
}
