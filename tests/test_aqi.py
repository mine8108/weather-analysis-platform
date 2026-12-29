"""AQI 统一计算回归测试。

覆盖：
- 断点表结构校验能检出间隙、IAQI 不衔接、缺失污染物、非法末档节点；
- IAQI 在各档边界取值正确，超末档钳制到本污染物上限而非返回 0；
- 综合 AQI 取最大值、首要污染物判定与并列处理；
- nwp_forecast 的四元组包装与统一实现同源，且两张等级表不漂移。

无 pytest 时可直接运行（`python -B tests/test_aqi.py`）。
"""
import os
import sys

_APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _APP_DIR not in sys.path:
    sys.path.insert(0, _APP_DIR)

from config import AQI_BREAKPOINTS, AQI_LEVELS, AQI_STANDARD_LABEL  # noqa: E402
from modules import aqi  # noqa: E402


def test_standard_label_is_honest():
    """当前实时报口径与工作台一致。"""
    from api.forecast_air import STANDARD
    assert AQI_STANDARD_LABEL == STANDARD == "HJ 633—2026"


def test_config_table_passes_validation():
    """config 内置断点表必须无结构缺陷。"""
    problems = aqi.validate_breakpoints(AQI_BREAKPOINTS)
    assert problems == [], "断点表存在结构缺陷：%s" % problems


def test_config_table_covers_six_pollutants():
    """六项污染物缺一不可（原表缺 co 与 o3）。"""
    assert set(aqi.REQUIRED_POLLUTANTS) <= set(AQI_BREAKPOINTS), sorted(AQI_BREAKPOINTS)


def test_validation_detects_nox_gap():
    """重现原表的 NOx 61~80 空洞，校验必须报出。"""
    broken = dict(AQI_BREAKPOINTS)
    broken["nox"] = [(0, 40, 0, 50), (41, 60, 51, 100), (81, 120, 101, 150),
                     (121, 200, 151, 200), (201, 400, 201, 300),
                     (401, 800, 301, 500)]
    problems = aqi.validate_breakpoints(broken)
    assert any("nox" in p and "不连续" in p for p in problems), problems


def test_validation_detects_missing_pollutant():
    """缺项必须被检出。"""
    incomplete = {k: v for k, v in AQI_BREAKPOINTS.items() if k != "o3"}
    problems = aqi.validate_breakpoints(incomplete)
    assert any("o3" in p and "缺少" in p for p in problems), problems


def test_validation_detects_iaqi_node_mismatch():
    """相邻档 IAQI 不衔接必须被检出。"""
    broken = dict(AQI_BREAKPOINTS)
    broken["o3"] = [(0, 160, 0, 50), (161, 200, 60, 100),
                    (201, 300, 101, 150), (301, 400, 151, 200)]
    problems = aqi.validate_breakpoints(broken)
    assert any("o3" in p and "不衔接" in p for p in problems), problems


def test_validation_detects_illegal_cap():
    """末档 IAQI 上限只能是 200 或 500。"""
    broken = dict(AQI_BREAKPOINTS)
    broken["o3"] = [(0, 160, 0, 50), (161, 200, 51, 100),
                    (201, 300, 101, 150), (301, 400, 151, 400)]
    problems = aqi.validate_breakpoints(broken)
    assert any("o3" in p and "末档" in p for p in problems), problems


# ============================================================
# 二、单污染物分指数 iaqi
# ============================================================

def test_iaqi_band_edges_pm25():
    """PM2.5 各档浓度上限必须精确落在标准 IAQI 节点上。"""
    assert aqi.iaqi(0, "pm25") == 0.0
    assert aqi.iaqi(35, "pm25") == 50.0
    assert aqi.iaqi(60, "pm25") == 100.0
    assert aqi.iaqi(75, "pm25") == 114.0
    assert aqi.iaqi(120, "pm10") == 100.0
    assert aqi.iaqi(115, "pm25") == 150.0
    assert aqi.iaqi(250, "pm25") == 300.0
    assert aqi.iaqi(500, "pm25") == 500.0


def test_iaqi_linear_interpolation_pm25():
    """相邻区间共用 350 节点，插值分指数向上取整。"""
    assert aqi.iaqi(425, "pm25") == 450
    assert aqi.iaqi(426, "pm25") == 451


def test_iaqi_out_of_range_clamps_not_zero():
    """超末档必须钳制到本污染物上限，不得返回 0（原实现返回 0 会显示「优」）。"""
    assert aqi.iaqi(5000, "pm25") == 500.0
    assert aqi.iaqi(9999, "o3") == 500.0


def test_iaqi_gas_cap_is_200():
    """SO₂ 1h 表止于 IAQI 200，其余污染物还可继续上升。"""
    assert aqi.iaqi(800, "so2") == 200.0
    assert aqi.iaqi(1200, "no2") == 200.0
    assert aqi.iaqi(400, "o3") == 200.0


def test_iaqi_co_uses_mg():
    """CO 单位为 mg/m³：5 对应 IAQI 50，150 对应 IAQI 500。"""
    assert aqi.iaqi(5, "co") == 50.0
    assert aqi.iaqi(150, "co") == 500.0


def test_iaqi_accepts_aliases():
    """数值预报侧使用的 pm2_5 / no2 别名必须可解析。"""
    assert aqi.iaqi(35, "pm2_5") == aqi.iaqi(35, "pm25")
    assert aqi.iaqi(100, "no2") == aqi.iaqi(100, "NO₂") == aqi.iaqi(100, "NO2") == 50
    assert aqi.iaqi(100, "nox") is None


def test_iaqi_invalid_input_returns_none():
    """非数值、缺失、未知污染物一律返回 None。"""
    assert aqi.iaqi(None, "pm25") is None
    assert aqi.iaqi(float("nan"), "pm25") is None
    assert aqi.iaqi(float("inf"), "pm25") is None
    assert aqi.iaqi("abc", "pm25") is None
    assert aqi.iaqi(10, "unknown") is None


def test_iaqi_negative_and_string_numeric():
    """负值没有物理意义，数字字符串可解析。"""
    assert aqi.iaqi(-5, "pm25") is None
    assert aqi.iaqi("35", "pm25") == 50.0


# ============================================================
# 三、综合 AQI
# ============================================================

def test_comprehensive_takes_max_iaqi():
    """综合 AQI 取各分指数最大值。"""
    result = aqi.comprehensive_aqi(dict(pm25=35, pm10=50, so2=150, no2=20, co=.5, o3=10))
    assert result["aqi"] == 50, result


def test_comprehensive_primary_is_max_pollutant():
    """首要污染物为分指数最大者。"""
    result = aqi.comprehensive_aqi({"pm25": 115, "pm10": 50})
    assert result["aqi"] == 150
    assert result["primary"] == "PM2.5"
    assert result["primary_all"] == ["PM2.5"]
    assert result["level"] == "轻度污染"


def test_comprehensive_primary_all_on_tie():
    """并列最大且 AQI > 50 时全部列为首要污染物。"""
    result = aqi.comprehensive_aqi(dict(pm25=60, pm10=120, so2=0, no2=0, co=0, o3=0))
    assert result["aqi"] == 100
    assert set(result["primary_all"]) == {"PM2.5", "PM10"}
    assert result["primary"] in {"PM2.5", "PM10"}


def test_comprehensive_no_primary_at_good_tie():
    """AQI <= 50 时即使并列也不设首要污染物（国标：AQI > 50 才判首要污染物）。"""
    result = aqi.comprehensive_aqi(dict(pm25=35, pm10=50, so2=0, no2=0, co=0, o3=0))
    assert result["aqi"] == 50
    assert result["primary"] is None
    assert result["primary_all"] == []


def test_comprehensive_primary_none_when_good():
    """AQI <= 50 时无首要污染物。"""
    result = aqi.comprehensive_aqi(dict(pm25=10, pm10=0, so2=0, no2=0, co=0, o3=0))
    assert result["aqi"] == 15
    assert result["level"] == "优"
    assert result["primary"] is None
    assert result["primary_all"] == []


def test_comprehensive_accepts_aliases():
    """别名与规范名混用结果一致。"""
    a = aqi.comprehensive_aqi({"pm2_5": 75, "no2": 100})
    b = aqi.comprehensive_aqi({"pm25": 75, "NO₂": 100})
    assert a["aqi"] == b["aqi"] == 114
    assert a["primary"] == b["primary"] == "PM2.5"


def test_incomplete_low_index_is_withheld():
    """把 NOx 当 NO₂ 或重复别名凑满六项，都不能发布低指数。"""
    data = dict(pm25=60, pm2_5=60, pm10=120, so2=150, nox=100, co=0, o3=0)
    result = aqi.comprehensive_aqi(data)
    assert result["aqi"] is None and result["incomplete"] and len(result["details"]) == 5
    assert aqi.comprehensive_aqi(dict(data, no2=100))["aqi"] == 100
    assert aqi.comprehensive_aqi(dict(data, pm25=61))["aqi"] == 101


def test_comprehensive_details_shape():
    """明细包含键、标签、浓度、分指数与等级。"""
    result = aqi.comprehensive_aqi({"pm25": 115, "o3": 200})
    assert {d["key"] for d in result["details"]} == {"pm25", "o3"}
    pm25_detail = [d for d in result["details"] if d["key"] == "pm25"][0]
    assert pm25_detail["label"] == "PM2.5"
    assert pm25_detail["iaqi"] == 150
    assert pm25_detail["level"] == "轻度污染"
    assert pm25_detail["conc"] == 115.0


def test_comprehensive_skips_unusable_values():
    """缺失/非数值项被跳过，不参与综合。"""
    result = aqi.comprehensive_aqi({"pm25": None, "pm10": float("nan"), "o3": 400})
    assert result["aqi"] == 200
    assert [d["key"] for d in result["details"]] == ["o3"]


def test_comprehensive_no_data():
    """无任何可用浓度时 aqi 为 None。"""
    result = aqi.comprehensive_aqi({})
    assert result["aqi"] is None
    assert result["level"] == "无数据"
    assert result["primary"] is None
    assert result["details"] == []


def test_level_of_boundaries():
    """等级区间边界：50 优 / 51 良 / 101 轻度污染 / 500 严重污染。"""
    assert aqi.level_of(0) == "优"
    assert aqi.level_of(50) == "优"
    assert aqi.level_of(51) == "良"
    assert aqi.level_of(100) == "良"
    assert aqi.level_of(101) == "轻度污染"
    assert aqi.level_of(500) == "严重污染"


def test_level_tables_do_not_drift():
    """nwp_forecast 的展示用等级表必须与 config.AQI_LEVELS 一致（截到 500）。"""
    from modules.nwp_forecast import _AQ_LEVELS

    config_pairs = []
    for _lv, info in sorted(AQI_LEVELS.items()):
        lo, hi = info["range"]
        config_pairs.append((lo, hi, info["label"]))

    nwp_pairs = [(lo, hi, name) for lo, hi, name, _tok in _AQ_LEVELS[:5]]
    nwp_pairs.append((_AQ_LEVELS[5][0], 500, _AQ_LEVELS[5][2]))

    assert config_pairs == nwp_pairs, (config_pairs, nwp_pairs)


# ============================================================
# 四、nwp_forecast 收敛
# ============================================================

def test_nwp_wrapper_matches_unified_implementation():
    """nwp 四元组包装必须与统一实现同源。"""
    from modules.nwp_forecast import _compute_cn_aqi

    conc = {"pm2_5": 115, "pm10": 60, "so2": 200, "no2": 300,
            "co": 12.0, "o3": 250}
    number, level, primary, color = _compute_cn_aqi(conc)
    unified = aqi.comprehensive_aqi(conc)
    assert number == unified["aqi"] == 150
    assert level == unified["level"] == "轻度污染"
    assert primary == unified["primary"] == "PM2.5"
    assert isinstance(color, str) and color.startswith("#")


def test_nwp_wrapper_no_data():
    """全空输入返回无数据四元组且不抛异常。"""
    from modules.nwp_forecast import _compute_cn_aqi

    number, level, primary, color = _compute_cn_aqi({})
    assert number is None
    assert level == "无数据"
    assert primary == "—"
    assert isinstance(color, str)


def test_nwp_private_breakpoint_tables_are_gone():
    """私有断点表必须已删除，避免与 config 双份维护。"""
    from modules import nwp_forecast

    for name in ("_PM25_BP", "_PM25_I", "_PM10_BP", "_PM10_I", "_SO2_BP",
                 "_SO2_I", "_NO2_BP", "_NO2_I", "_CO_BP", "_CO_I",
                 "_O3_BP", "_O3_I", "_AQ_POLLUTANTS", "_iaqi"):
        assert not hasattr(nwp_forecast, name), name


def test_nwp_level_table_kept_for_charts():
    """_AQ_LEVELS 是图表色带的数据源，必须保留。"""
    from modules import nwp_forecast

    assert hasattr(nwp_forecast, "_AQ_LEVELS")
    assert len(nwp_forecast._AQ_LEVELS) == 6


# ============================================================
# 五、analyzer 收敛与标准版本接线
#
# 注：读图解析改造已删除 analyzer 的空气质量评估（连带 check_air_quality）。
# 相关等价性由 modules.aqi 自身的用例覆盖（见本文件第二、三节），此处不再断言。
# ============================================================

def test_analyzer_no_longer_computes_aqi():
    """analyzer 不得再持有任何 AQI 计算或渲染入口，避免与 modules/aqi 双份维护。"""
    from modules import analyzer

    for name in ("_calc_single_aqi", "check_air_quality", "_aqi_level_name",
                 "_render_air_quality_section"):
        assert not hasattr(analyzer, name), name


def test_analyzer_keeps_detection_and_advice_logic():
    """纯逻辑必须保留：8 类检测 + 耦合 + 建议生成。"""
    from modules import analyzer

    for name in ("check_high_temperature", "check_cold_wave", "check_gale",
                 "check_fog", "check_rainstorm", "check_frost",
                 "check_thunderstorm", "check_haze", "multi_factor_coupling",
                 "generate_advice", "heat_index_celsius",
                 "set_custom_thresholds"):
        assert hasattr(analyzer, name), name


def test_generate_advice_maps_events_to_both_audiences():
    """建议生成按事件与等级分别产出公众与农业建议（原先无测试覆盖）。"""
    from modules import analyzer

    warnings = [{"type": "高温", "level": "橙色", "level_num": "Ⅱ级",
                 "detail": "d", "icon": "x"}]
    public, agri = analyzer.generate_advice(warnings)
    assert public and agri
    assert all("高温" in item for item in public)
    assert all("高温" in item for item in agri)


def test_generate_advice_ignores_unknown_type():
    from modules import analyzer

    public, agri = analyzer.generate_advice(
        [{"type": "不存在的类别", "level": "红色", "level_num": "", "detail": "",
          "icon": ""}])
    assert public == []
    assert agri == []


def test_standard_label_is_wired_into_ui_sources():
    """仍渲染 AQI 的模块必须引用 AQI_STANDARD_LABEL，而不是硬编码版本号。

    AQI 渲染已迁出 analyzer（读图解析改造），现由数值预报侧承担。
    """
    import io

    for path in ("modules/nwp_forecast.py",):
        full = os.path.join(_APP_DIR, path)
        with io.open(full, encoding="utf-8") as handle:
            source = handle.read()
        assert "AQI_STANDARD_LABEL" in source, "%s 未引用 AQI_STANDARD_LABEL" % path


if __name__ == "__main__":
    import traceback

    failed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
            except Exception:
                failed += 1
                print(f"[FAIL] {name}")
                traceback.print_exc()
            else:
                print(f"[PASS] {name}")
    print(f"\n{'FAILED' if failed else 'ALL PASSED'} ({failed} failures)")
    sys.exit(1 if failed else 0)
