"""城市目录、坐标解析及安全规范化，供两个界面共用。"""
import math
import re

MAX_CITIES = 6


def _clean_text(value, limit=40):
    """去掉控制字符并截断；用于城市名/英文名/分组名等展示字段。"""
    s = "".join(ch for ch in str(value or "") if ch.isprintable()).strip()
    return s[:limit]


def _normalize_city(city):
    """把任意来源的城市 dict 归一化为安全结构；非法条目返回 None。"""
    if (not isinstance(city, dict) or not isinstance(city.get("zh"), str)
            or isinstance(city.get("lat"), bool) or isinstance(city.get("lon"), bool)):
        return None
    try:
        lat, lon = float(city["lat"]), float(city["lon"])
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    if not (math.isfinite(lat) and math.isfinite(lon)
            and -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return None
    zh = _clean_text(city.get("zh"))
    if not zh:
        return None
    return {
        "zh": zh,
        "en": _clean_text(city.get("en")),
        "lat": lat,
        "lon": lon,
        "region": _clean_text(city.get("region") or "自定义", 20) or "自定义",
        "capital": bool(city.get("capital", False)),
    }


# ============================================================
# 一、城市库
# ============================================================
# capital=True 的 34 城为默认展示；region 用于封面分组标题。
CITY_LIBRARY = [
    # ---- 华北 ----
    {"zh": "北京", "en": "Beijing", "lat": 39.90, "lon": 116.41, "region": "华北", "capital": True},
    {"zh": "天津", "en": "Tianjin", "lat": 39.13, "lon": 117.20, "region": "华北", "capital": True},
    {"zh": "石家庄", "en": "Shijiazhuang", "lat": 38.04, "lon": 114.51, "region": "华北", "capital": True},
    {"zh": "太原", "en": "Taiyuan", "lat": 37.87, "lon": 112.55, "region": "华北", "capital": True},
    {"zh": "呼和浩特", "en": "Hohhot", "lat": 40.84, "lon": 111.75, "region": "华北", "capital": True},
    {"zh": "张家口", "en": "Zhangjiakou", "lat": 40.77, "lon": 114.89, "region": "华北", "capital": False},
    {"zh": "秦皇岛", "en": "Qinhuangdao", "lat": 39.94, "lon": 119.60, "region": "华北", "capital": False},
    # ---- 东北 ----
    {"zh": "沈阳", "en": "Shenyang", "lat": 41.80, "lon": 123.43, "region": "东北", "capital": True},
    {"zh": "长春", "en": "Changchun", "lat": 43.88, "lon": 125.32, "region": "东北", "capital": True},
    {"zh": "哈尔滨", "en": "Harbin", "lat": 45.80, "lon": 126.53, "region": "东北", "capital": True},
    {"zh": "大连", "en": "Dalian", "lat": 38.91, "lon": 121.61, "region": "东北", "capital": False},
    {"zh": "延吉", "en": "Yanji", "lat": 42.91, "lon": 129.51, "region": "东北", "capital": False},
    # ---- 华东 ----
    {"zh": "上海", "en": "Shanghai", "lat": 31.23, "lon": 121.47, "region": "华东", "capital": True},
    {"zh": "南京", "en": "Nanjing", "lat": 32.06, "lon": 118.80, "region": "华东", "capital": True},
    {"zh": "杭州", "en": "Hangzhou", "lat": 30.27, "lon": 120.16, "region": "华东", "capital": True},
    {"zh": "合肥", "en": "Hefei", "lat": 31.86, "lon": 117.28, "region": "华东", "capital": True},
    {"zh": "福州", "en": "Fuzhou", "lat": 26.08, "lon": 119.30, "region": "华东", "capital": True},
    {"zh": "南昌", "en": "Nanchang", "lat": 28.68, "lon": 115.86, "region": "华东", "capital": True},
    {"zh": "济南", "en": "Jinan", "lat": 36.65, "lon": 117.12, "region": "华东", "capital": True},
    {"zh": "台北", "en": "Taipei, Taiwan, China", "lat": 25.03, "lon": 121.57, "region": "华东", "capital": True},
    {"zh": "苏州", "en": "Suzhou", "lat": 31.30, "lon": 120.62, "region": "华东", "capital": False},
    {"zh": "无锡", "en": "Wuxi", "lat": 31.49, "lon": 120.31, "region": "华东", "capital": False},
    {"zh": "宁波", "en": "Ningbo", "lat": 29.87, "lon": 121.55, "region": "华东", "capital": False},
    {"zh": "温州", "en": "Wenzhou", "lat": 27.99, "lon": 120.70, "region": "华东", "capital": False},
    {"zh": "青岛", "en": "Qingdao", "lat": 36.07, "lon": 120.38, "region": "华东", "capital": False},
    {"zh": "烟台", "en": "Yantai", "lat": 37.46, "lon": 121.45, "region": "华东", "capital": False},
    {"zh": "厦门", "en": "Xiamen", "lat": 24.48, "lon": 118.09, "region": "华东", "capital": False},
    {"zh": "泉州", "en": "Quanzhou", "lat": 24.87, "lon": 118.68, "region": "华东", "capital": False},
    # ---- 华中 ----
    {"zh": "郑州", "en": "Zhengzhou", "lat": 34.75, "lon": 113.63, "region": "华中", "capital": True},
    {"zh": "武汉", "en": "Wuhan", "lat": 30.59, "lon": 114.31, "region": "华中", "capital": True},
    {"zh": "长沙", "en": "Changsha", "lat": 28.23, "lon": 112.94, "region": "华中", "capital": True},
    {"zh": "洛阳", "en": "Luoyang", "lat": 34.62, "lon": 112.45, "region": "华中", "capital": False},
    # ---- 华南 ----
    {"zh": "广州", "en": "Guangzhou", "lat": 23.13, "lon": 113.26, "region": "华南", "capital": True},
    {"zh": "南宁", "en": "Nanning", "lat": 22.82, "lon": 108.37, "region": "华南", "capital": True},
    {"zh": "海口", "en": "Haikou", "lat": 20.04, "lon": 110.20, "region": "华南", "capital": True},
    {"zh": "中国香港", "en": "Hong Kong, China", "lat": 22.32, "lon": 114.17, "region": "华南", "capital": True},
    {"zh": "中国澳门", "en": "Macao, China", "lat": 22.20, "lon": 113.55, "region": "华南", "capital": True},
    {"zh": "深圳", "en": "Shenzhen", "lat": 22.54, "lon": 114.06, "region": "华南", "capital": False},
    {"zh": "珠海", "en": "Zhuhai", "lat": 22.27, "lon": 113.58, "region": "华南", "capital": False},
    {"zh": "汕头", "en": "Shantou", "lat": 23.35, "lon": 116.68, "region": "华南", "capital": False},
    {"zh": "湛江", "en": "Zhanjiang", "lat": 21.27, "lon": 110.36, "region": "华南", "capital": False},
    {"zh": "三亚", "en": "Sanya", "lat": 18.25, "lon": 109.51, "region": "华南", "capital": False},
    {"zh": "桂林", "en": "Guilin", "lat": 25.27, "lon": 110.29, "region": "华南", "capital": False},
    # ---- 西南 ----
    {"zh": "重庆", "en": "Chongqing", "lat": 29.56, "lon": 106.55, "region": "西南", "capital": True},
    {"zh": "成都", "en": "Chengdu", "lat": 30.57, "lon": 104.07, "region": "西南", "capital": True},
    {"zh": "贵阳", "en": "Guiyang", "lat": 26.65, "lon": 106.63, "region": "西南", "capital": True},
    {"zh": "昆明", "en": "Kunming", "lat": 24.88, "lon": 102.83, "region": "西南", "capital": True},
    {"zh": "拉萨", "en": "Lhasa", "lat": 29.65, "lon": 91.14, "region": "西南", "capital": True},
    {"zh": "丽江", "en": "Lijiang", "lat": 26.86, "lon": 100.23, "region": "西南", "capital": False},
    {"zh": "大理", "en": "Dali", "lat": 25.61, "lon": 100.27, "region": "西南", "capital": False},
    # ---- 西北 ----
    {"zh": "西安", "en": "Xi'an", "lat": 34.34, "lon": 108.94, "region": "西北", "capital": True},
    {"zh": "兰州", "en": "Lanzhou", "lat": 36.06, "lon": 103.83, "region": "西北", "capital": True},
    {"zh": "西宁", "en": "Xining", "lat": 36.62, "lon": 101.78, "region": "西北", "capital": True},
    {"zh": "银川", "en": "Yinchuan", "lat": 38.49, "lon": 106.23, "region": "西北", "capital": True},
    {"zh": "乌鲁木齐", "en": "Urumqi", "lat": 43.83, "lon": 87.62, "region": "西北", "capital": True},
    {"zh": "喀什", "en": "Kashgar", "lat": 39.47, "lon": 75.99, "region": "西北", "capital": False},
    {"zh": "敦煌", "en": "Dunhuang", "lat": 40.14, "lon": 94.66, "region": "西北", "capital": False},
]

REGION_ORDER = ["华北", "东北", "华东", "华中", "华南", "西南", "西北"]

_BY_ZH = {c["zh"]: c for c in CITY_LIBRARY}


def capital_cities() -> list[dict]:
    """默认展示的 34 个省会级城市（按 CITY_LIBRARY 定义顺序）。"""
    return [c for c in CITY_LIBRARY if c["capital"]]


def city_by_zh(zh: str) -> dict | None:
    return _BY_ZH.get(zh)


def _clean_city_name(raw: str | None) -> str:
    """清洗城市名：去"市/区"等行政后缀，避免卡片上出现「北京市」这种冗余。"""
    if not raw:
        return ""
    s = str(raw).strip()
    for suf in ("市", "区", "县", "盟", "旗"):
        if s.endswith(suf) and len(s) > len(suf):
            return s[: -len(suf)]
    return s


def parse_lat_lon(text: str):
    """解析 '39.9,116.4' 或 '39.9，116.4' 格式的经纬度输入。

    返回 (lat, lon) 或 None（不匹配）。匹配规则：两个数字，逗号/空格分隔，
    纬度范围 [-90, 90]，经度范围 [-180, 180]。
    """
    text = (text or "").strip().replace("，", ",").replace(" ", ",")
    parts = [p for p in re.split(r"[,\s]+", text) if p]
    if len(parts) != 2:
        return None
    try:
        lat, lon = float(parts[0]), float(parts[1])
    except ValueError:
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    return lat, lon
