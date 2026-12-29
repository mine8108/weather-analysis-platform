"""
气象数据交互分析平台 - 主入口
基于 Streamlit 的全功能气象数据导入、可视化、事件检测、报告导出平台
"""

import sys
import os
from datetime import datetime

import streamlit as st
import pandas as pd

# 确保模块路径可导入
_APP_DIR = os.path.dirname(os.path.abspath(__file__))
if _APP_DIR not in sys.path:
    sys.path.insert(0, _APP_DIR)

from config import PAGE_CONFIG, FIELD_LABELS, APP_VERSION, get_debug_mode
from modules.data_loader import (
    merge_manual_rows,
    render_file_upload_section,
    render_manual_input_section,
    render_api_section,
    render_template_download,
)
from modules.data_quality import render_quality_report
from modules.visualizer import render_visualization_tab
from modules.chart_reader import render_chart_reader_tab
from modules.codec import render_codec_tab
from modules.reporter import render_export_tab
from modules.nwp_forecast import render_forecast_tab
from utils import (df_fingerprint as _df_fingerprint, go_back as _go_back,
                   _safe_toast, safe_error_text)
from auth import render_auth_page, is_authenticated, sign_out_user, ensure_session
from modules import theme_aether
from modules import warn_rules
from modules.design_tokens import css_var
from modules.weather_wall import render_wall

# 主题初始化：必须在任何读取 dark_mode 的代码（CSS 注入、_is_dark）之前执行。
# 优先级：session_state > 云端(登录时写入) > 本地文件 > 默认浅色。
theme_aether.init_theme()

# 天气墙显示开关初始化：从持久化读回（用户上次选择，刷新/重启保持）
if "_wall_show" not in st.session_state:
    from modules.city_prefs import load_show_wall
    st.session_state["_wall_show"] = load_show_wall()

# ============================================================
# 通用 UI 辅助函数
# ============================================================

# 导航栈初始化
if "_nav_stack" not in st.session_state:
    st.session_state["_nav_stack"] = []


def _tab_error(name, exc):
    """顶层错误边界：单 tab 异常隔离，显示友好提示而非整页白屏。
    安全修复（P-06）：完整堆栈仅「调试模式」开启时展示；
    默认只显示通俗摘要，避免向普通用户泄露内部路径与异常细节。
    """
    st.error("⚠️「%s」页面加载出现异常，已隔离处理，不影响其他功能。" % name)
    if get_debug_mode():
        with st.expander("查看错误详情（可截图反馈开发者）"):
            st.exception(exc)
        st.caption("💡 可点击上方导航切换到其他页面继续操作。")
    if st.button("🔄 重置会话并回到首页", key="reset_%s" % name):
        _safe_reset()


def _safe_render(name, fn, *args, **kwargs):
    """包裹 tab 渲染调用，异常时走 _tab_error 而非抛出白屏。"""
    try:
        return fn(*args, **kwargs)
    except Exception as _exc:
        _tab_error(name, _exc)
        return None


def _safe_reset():
    """错误恢复：清除应用数据，保留导航、登录态与会话客户端，回到导入页。

    修复：旧实现删掉了 _sb_client / _sb_admin_client 却保留 auth_user，
    下一轮 get_supabase() 新建的客户端没有 JWT，RLS 会拒绝一切读写；
    同时删掉 _auto_load_done 会让云端数据被自动载回，重置等于没重置。
    """
    from modules.app_state import reset_session
    reset_session(st.session_state)
    st.session_state["_route_request"] = 0


# Tab 名称映射由注册表派生，避免两处顺序漂移
from modules.app_state import TAB_NAMES as _TAB_NAMES  # noqa: E402

# 每个 Tab 的重置键由 modules/app_state.KEYS 派生，不再手写清单。


def _reset_current_tab():
    """清空当前 Tab 的业务数据，保留登录态、导航栈与偏好设置。

    重置范围来自 modules/app_state 的注册表；新增会话键只需登记一次。
    """
    from modules.app_state import reset_tab
    tab_idx = st.session_state.get("active_tab", 0)
    tab_name = _TAB_NAMES[tab_idx] if 0 <= tab_idx < len(_TAB_NAMES) else "当前模块"
    removed = reset_tab(st.session_state, tab_name)
    if tab_name == "导入":
        st.session_state["import_step"] = 0
        st.session_state["import_method"] = None
    # 天气墙状态被清理时，同步清空持久化文件：否则下次渲染 load_cities()
    # 会把重置前的城市从磁盘读回，"重置彻底清理"不生效
    if any(r.startswith("wall_") for r in removed):
        from modules.city_prefs import save_cities
        save_cities([])
    if removed:
        _safe_toast(f"[OK] {tab_name}已重置（清理 {len(removed)} 项）", icon="🧹")
    else:
        _safe_toast(f"[OK] {tab_name}无需清理", icon="✅")
    st.rerun()


def _navigate_to(tab_idx):
    from modules.ui.navigation import navigate
    navigate(tab_idx)


def _render_data_summary_card():
    """P0: 数据导入完成后显示摘要卡片 + 快捷跳转按钮"""
    df = st.session_state.get("df")
    if df is None or df.empty:
        return

    n = len(df)
    src = st.session_state.get("source", "未知来源")

    # 时间范围
    time_info = ""
    if "timestamp" in df.columns and not df["timestamp"].dropna().empty:
        ts = df["timestamp"].dropna()
        is_synthetic = st.session_state.get("_date_is_synthetic", False)
        if is_synthetic:
            time_info = f"{ts.min().strftime('%H:%M')} ~ {ts.max().strftime('%H:%M')}"
        else:
            time_info = f"{ts.min().strftime('%Y-%m-%d %H:%M')} ~ {ts.max().strftime('%Y-%m-%d %H:%M')}"
    else:
        time_info = f"{n} 条记录"

    # 字段分类
    weather_fields = ["temperature", "pressure", "humidity", "wind_speed",
                       "wind_direction", "precipitation", "visibility", "cloud_cover"]
    pollution_fields = ["so2", "nox", "tsp", "pm25", "pm10"]
    weather_present = [f for f in weather_fields if f in df.columns]
    pollution_present = [f for f in pollution_fields if f in df.columns]

    weather_text = " · ".join([FIELD_LABELS.get(f, f).split(" (")[0] for f in weather_present[:5]])
    if len(weather_present) > 5:
        weather_text += f" 等{len(weather_present)}项"
    if not weather_text:
        weather_text = "—"

    pollution_text = ""
    if pollution_present:
        pollution_text = " · ".join([FIELD_LABELS.get(f, f).split(" (")[0] for f in pollution_present])
        pollution_text = f" | 污染物: {pollution_text}"

    # 日期范围筛选器（始终渲染，避免 widget 消失触发 DOM 不一致）
    if "timestamp" in df.columns:
        ts = df["timestamp"].dropna()
        if len(ts) > 1:
            dmin = ts.min().to_pydatetime() if hasattr(ts.min(), "to_pydatetime") else ts.min()
            dmax = ts.max().to_pydatetime() if hasattr(ts.max(), "to_pydatetime") else ts.max()
            date_range = st.date_input(
                "📅 数据时间范围筛选",
                value=st.session_state.get("_filter_date_range") or (dmin.date(), dmax.date()),
                key="_filter_date_range_input",
            )
            if len(date_range) == 2:
                st.session_state["_filter_date_range"] = date_range
                filtered_n = len(_get_filtered_df())
                if filtered_n != n:
                    st.caption(f"当前筛选：{filtered_n} 条 / 共 {n} 条")
        else:
            # 单条记录：渲染禁用的空白 date_input 保持 key 稳定
            st.date_input(
                "📅 数据时间范围筛选（单条记录，不可用）",
                value=(),
                key="_filter_date_range_input",
                disabled=True,
            )
            st.session_state.pop("_filter_date_range", None)

    # 使用原生 Streamlit 组件确保刷新正确
    with st.container(border=False, key="summary_card"):
        c1, c2 = st.columns([6, 4])
        with c1:
            st.success(f"数据已就绪 — {src}")
            st.caption(f"{time_info} | {n}条 | {weather_text}{pollution_text}")
        with c2:
            st.write("")
            # 按钮组：根据当前 Tab 智能隐藏（不显示当前所在页的跳转按钮）
            cur_tab = st.session_state.get("active_tab", 0)
            b_col1, b_col2, b_col3 = st.columns(3)
            with b_col1:
                # 图表 Tab 已互换至 index 1（数值预报之后是 index 2）
                if cur_tab != 1 and st.button("📊 图表", use_container_width=True, key="jump_viz"):
                    _navigate_to(1)
            with b_col2:
                if cur_tab != 3 and st.button("🖼 读图", use_container_width=True, key="jump_alert"):
                    _navigate_to(3)
            with b_col3:
                if cur_tab != 4 and st.button("📤 导出", use_container_width=True, key="jump_export"):
                    _navigate_to(4)

    # 保存当前数据集到用户私有云端（按 user_id 隔离）
    sc1, sc2 = st.columns([3, 1])
    with sc1:
        st.caption("数据仅保存在你自己的账号下，他人不可见。")
    with sc2:
        if st.button("💾 保存到云端", use_container_width=True, key="save_cloud"):
            from db import save_dataset
            _save_name = f"{src} @ {datetime.now().strftime('%Y-%m-%d %H:%M')}"
            if save_dataset(df, _save_name):
                st.success("已保存到云端 ✓")
                st.rerun()

    # 记录导入历史（首次检测到新数据时）
    fp_key = "_last_df_fp"
    current_fp = _df_fingerprint(df)
    if st.session_state.get(fp_key) != current_fp:
        st.session_state[fp_key] = current_fp
        _record_import(src, df)

def _render_progress_bar():
    """P3: 任务流进度条（面包屑风格）"""
    steps = [
        ("[导入]", "f0"),
        ("[质控]", "f1"),
        ("[图表]", "f2"),
        ("[读图]", "f3"),
        ("[导出]", "f4"),
    ]
    # 根据当前 session 数据状态判断进度
    has_data = st.session_state.get("df") is not None
    has_analysis = bool(st.session_state.get("warnings_list") or False)

    current = 0
    if has_data:
        current = 1
    if has_analysis:
        current = 3

    cols = st.columns(len(steps))
    for i, (label, icon) in enumerate(steps):
        with cols[i]:
            # 进度步骤配色改走 token：这里是纯内联 HTML，硬编码的
            # #1a365d / #e8f0fe 在暗色下会让「已完成」步骤变成刺眼的浅蓝方块
            if i <= current:
                color = css_var("accent")
                bg = css_var("accent-soft")
                mark = "✓"
            else:
                color = css_var("text-muted")
                bg = css_var("surface-2")
                mark = "·"
            st.markdown(f"""
            <div style="
                background: {bg};
                border-radius: 8px;
                padding: 6px 10px;
                text-align: center;
                font-size: 0.78rem;
                font-weight: {600 if i <= current else 400};
                color: {color};
            ">
                {mark} {label}
            </div>
            """, unsafe_allow_html=True)
    st.write("")


def _render_next_step_hint():
    """P2: 根据当前阶段显示下一步推荐"""
    df = st.session_state.get("df")
    has_data = df is not None and not df.empty
    has_forecast = st.session_state.get("fc_df") is not None

    hints = []

    if not has_data:
        hints.append(("&#x1F4C2;", "请先导入数据：上传 CSV/Excel 文件，或使用 API 获取在线数据"))
    elif has_forecast and "fc_analysis" in st.session_state:
        hints.append(("&#x26A1;", "数值预报已生成，可前往 [读图] 上传气象图做 AI 读图解析"))

    # 只在有数据时显示
    if has_data and not has_forecast:
        hints.append(("&#x1F4CA;", "下一步推荐：进入 [图表] 查看数据可视化"))
    if has_data and has_forecast:
        hints.append(("&#x1F4CB;", "下一步推荐：进入 [导出] 生成分析报告"))

    for icon, text in hints:
        st.markdown(f"""
        <div style="
            background: var(--warning-bg);
            border-left: 3px solid var(--warning-ink);
            padding: 8px 14px;
            border-radius: 0 8px 8px 0;
            margin-bottom: 6px;
            font-size: 0.85rem;
            color: var(--text-secondary);
        ">
            <span style="margin-right: 6px;">{icon}</span> {text}
        </div>
        """, unsafe_allow_html=True)


def _render_onboarding_page():
    """封面页：Aether 天气墙（未导入数据时展示，替换原三步引导页）。

    需求要点：默认预置 34 个省会级城市实时天气；导入数据后本封面随
    df is None 判定自动切换回数据摘要卡（见主渲染区分支）。
    """
    # ---- 老用户回封面后的返回入口：数据未丢，随时切回摘要卡视图 ----
    if st.session_state.get("df") is not None:
        _rc1, _rc2, _rc3 = st.columns([1, 2, 1])
        with _rc2:
            if st.button("📊 返回数据视图", key="wall_back_to_data",
                         use_container_width=True):
                st.session_state["_wall_cover"] = False
                st.rerun()

    # ---- 天气墙主体（搜索 / 分组卡片 / 增删 / toast） ----
    # 错误边界：天气服务或渲染异常时降级为文字提示，不影响下方快速开始入口
    try:
        if st.session_state.get("_wall_show", True):
            render_wall()
        else:
            # 用户通过侧边栏开关隐藏了天气墙：显示占位说明避免空白
            st.info("☁️ 天气墙已隐藏。可在侧边栏勾选「[显示] 天气墙」重新开启。")
    except Exception as _wall_exc:
        st.warning("⚠️ 天气墙加载异常，已降级显示。点击下方按钮可正常使用平台功能。")
        # 安全修复（SEC-12）：完整堆栈只在调试模式展示，且不写入默认路径
        if get_debug_mode():
            with st.expander("查看错误详情"):
                st.exception(_wall_exc)

    # ---- 快速开始入口（保留原跳转逻辑） ----
    st.write("")
    c1, c2, c3 = st.columns([1, 2, 1])
    with c2:
        if st.button("⚡ 快速开始 — 导入数据", use_container_width=True, type="primary",
                     key="onboard_quick"):
            # 进入导入流程后关闭封面标志：导入完成即回到数据摘要卡视图
            st.session_state["_wall_cover"] = False
            _navigate_to(0)
    st.caption("天气数据来自 Open-Meteo · 每 10 分钟自动更新 · 仅供学习参考")
    st.divider()


def _apply_filter(df):
    """对 DataFrame 应用 session_state 中的筛选条件"""
    if df is None or df.empty:
        return df
    date_range = st.session_state.get("_filter_date_range", None)
    if date_range and len(date_range) == 2 and "timestamp" in df.columns:
        start, end = date_range
        # 右开区间保留最后一秒内的亚秒级记录。
        end = pd.Timestamp(end) + pd.Timedelta(days=1)
        df = df[(df["timestamp"] >= pd.Timestamp(start)) &
                (df["timestamp"] < end)]
    return df


def _get_filtered_df():
    """获取当前筛选后的 DataFrame"""
    return _apply_filter(st.session_state.get("df"))


def _record_import(source, df):
    """记录导入历史到 session_state"""
    record = {
        "source": source,
        "time": datetime.now().strftime("%H:%M:%S"),
        "n_rows": len(df),
    }
    history = st.session_state.get("_import_history", [])
    history.append(record)
    st.session_state["_import_history"] = history[-5:]


def _adopt_dataset(df, *, source=None, quality_score=None):
    """导入或载入数据的唯一入口：归一化并记录数据集元信息。

    批次 2 的核心接线。所有写入 st.session_state["df"] 的路径都必须经过
    这里，否则列名归一与 schema 版本会分叉。
    """
    from modules.dataset import prepare_import
    from modules.analysis_service import invalidate_analysis
    invalidate_analysis(st.session_state)
    ds = prepare_import(
        df,
        source=(st.session_state.get("source", "") if source is None else source),
        quality_score=(st.session_state.get("quality_score", 0.0)
                       if quality_score is None else quality_score),
        warnings=[],
    )
    st.session_state.pop("_filter_date_range", None)
    st.session_state.pop("_filter_date_range_input", None)
    st.session_state["df"] = ds.df
    st.session_state["source"] = ds.source
    st.session_state["_dataset_schema_version"] = ds.schema_version
    st.session_state["_dataset_created_at"] = ds.created_at
    return ds


# 页面配置
st.set_page_config(**{**PAGE_CONFIG, "initial_sidebar_state": "collapsed"})

# ============================================================
# 视觉系统 — 单次注入，覆盖亮/暗两套 token + Streamlit 原生组件覆盖层
# ============================================================
# 改造前这里是「一大段亮色 :root 变量块」，再由 theme_aether 注入第二套变量
# 靠「后定义者胜出」压掉它，两套配色同时在跑且权重相同；同时它位于登录门禁
# 之后，登录页完全没有主题样式。现在：
#   · token 统一来自 modules/design_tokens.py（唯一真相源）
#   · 样式必须在登录门禁【之前】注入，否则未登录状态不跟随用户主题偏好
# set_page_config 必须是第一个 st 调用，因此注入紧跟其后。
theme_aether.inject_theme()

# ============================================================
# 登录门禁：未登录只渲染登录页，已登录才进入主程序
# ============================================================
if not is_authenticated():
    render_auth_page()
    st.stop()

# 已登录页面的 rerun 入口：会话过期或刷新失败时回到登录页。
ensure_session()

# 用户使用手册：独立页面，不占用 Tab 编号（唯一真相源为 docs/用户使用手册.md）。
# 拦截必须放在 Tab 导航之前并 st.stop()，否则手册页会与 Tab 内容叠加。
if st.session_state.get("_manual_open"):
    from modules.manual import render_manual_page
    render_manual_page()
    st.stop()


# 初始化 session_state
def init_session():
    defaults = {
        "df": None,
        "source": "",
        "quality_score": 0.0,
        "warnings_list": [],
        "manual_data": [],
    }
    for k, v in defaults.items():
        if k not in st.session_state:
            st.session_state[k] = v
    if "_import_history" not in st.session_state:
        st.session_state["_import_history"] = []


init_session()

# 登录后自动载入当前用户最近一次保存的数据集（仅当本次会话尚无数据，且每会话只尝试一次）
if st.session_state.get("df") is None and not st.session_state.get("_auto_load_done"):
    st.session_state["_auto_load_done"] = True
    from db import load_latest_dataset
    _auto_df, _auto_name = load_latest_dataset()
    if _auto_df is not None:
        _adopt_dataset(_auto_df, source=_auto_name or "云端数据")

# ============================================================
# 侧边栏：自定义检测阈值
# ============================================================
with st.sidebar:
    # ---- 用户面板（登录态） ----
    _auth_user = st.session_state.get("auth_user")
    if _auth_user:
        st.caption(f"👤 已登录：{_auth_user.get('email', '')}")
        if st.button("退出登录", key="logout_btn", use_container_width=True):
            sign_out_user()
            st.rerun()

        # 云存储用量（30 秒缓存，按 uid 隔离）
        from db import get_storage_usage_bytes, get_storage_quota_bytes
        _uid = _auth_user.get("id")
        _used = get_storage_usage_bytes(_uid)
        _quota = get_storage_quota_bytes(_uid)
        _ratio = (_used / _quota) if _quota else 0.0
        st.progress(min(1.0, _ratio),
                    text=f"☁️ 云存储 {_used / 1048576:.1f} / {_quota / 1048576:.0f} MB")

        with st.expander("📂 我的数据集", expanded=False):
            from db import list_datasets, load_dataset, delete_dataset
            _my_ds = list_datasets(_uid)
            if not _my_ds:
                st.caption("暂无保存的数据，导入后可点「保存到云端」。")
            for _d in _my_ds:
                _dc1, _dc2 = st.columns([4, 1])
                with _dc1:
                    if st.button(_d["name"], key=f"load_{_d['id']}",
                                 use_container_width=True):
                        _ldf, _lname = load_dataset(_d["id"])
                        if _ldf is not None:
                            _adopt_dataset(_ldf, source=_lname)
                            st.rerun()
                with _dc2:
                    if st.button("🗑", key=f"del_{_d['id']}_{_d['revision']}"):
                        if delete_dataset(_d["id"], expected_revision=_d["revision"]):
                            st.rerun()
                        st.warning("未删除。请刷新并核对最新版本后重试。")
        st.divider()

    # 用户使用手册入口（手册页在登录门禁之后、Tab 导航之前拦截渲染）
    from modules.manual import render_sidebar_entry
    render_sidebar_entry()
    st.divider()

    st.header("[设置] 自定义检测阈值")

    with st.expander("[工具] 调整阈值（覆盖国家标准）", expanded=False):
        st.caption("默认值即国家标准值，修改后点底部按钮生效（仅影响当前会话）")

        custom = {}
        _d = warn_rules.default_custom()

        st.write("**高温检测阈值 (℃)**")
        col_a, col_b = st.columns(2)
        with col_a:
            ht_y = st.number_input("黄色 ≥", value=_d["high_temp"]["黄色"], step=0.5, key="ht_y")
        with col_b:
            ht_o = st.number_input("橙色 ≥", value=_d["high_temp"]["橙色"], step=0.5, key="ht_o")
        ht_r = st.number_input("红色 ≥", value=_d["high_temp"]["红色"], step=0.5, key="ht_r")
        custom["high_temp"] = {"黄色": ht_y, "橙色": ht_o, "红色": ht_r}

        st.write("**大风检测阈值 (m/s)**")
        col_c, col_d = st.columns(2)
        with col_c:
            gw_b = st.number_input("蓝色 ≥", value=_d["gale"]["蓝色"], step=0.5, key="gw_b")
        with col_d:
            gw_y = st.number_input("黄色 ≥", value=_d["gale"]["黄色"], step=0.5, key="gw_y")
        col_e, col_f = st.columns(2)
        with col_e:
            gw_o = st.number_input("橙色 ≥", value=_d["gale"]["橙色"], step=0.5, key="gw_o")
        with col_f:
            gw_r = st.number_input("红色 ≥", value=_d["gale"]["红色"], step=0.5, key="gw_r")
        custom["gale"] = {"蓝色": gw_b, "黄色": gw_y, "橙色": gw_o, "红色": gw_r}

        st.write("**大雾检测阈值 (m)**")
        fg_y = st.number_input("黄色 <", value=_d["fog"]["黄色"], step=50, key="fg_y")
        fg_o = st.number_input("橙色 <", value=_d["fog"]["橙色"], step=50, key="fg_o")
        fg_r = st.number_input("红色 <", value=_d["fog"]["红色"], step=10, key="fg_r")
        custom["fog"] = {"黄色": fg_y, "橙色": fg_o, "红色": fg_r}

        # R-14 补齐：暴雨 / 霜冻 / 霾 / 雷电 四类此前只能改 config.py 才生效
        st.write("**暴雨检测阈值 (mm)**")
        col_r1, col_r2 = st.columns(2)
        with col_r1:
            rs_b = st.number_input("蓝色 ≥（12h）", value=_d["rainstorm"]["蓝色"], step=5.0, key="rs_b")
            rs_o = st.number_input("橙色 ≥（3h）", value=_d["rainstorm"]["橙色"], step=5.0, key="rs_o")
        with col_r2:
            rs_y = st.number_input("黄色 ≥（6h）", value=_d["rainstorm"]["黄色"], step=5.0, key="rs_y")
            rs_r = st.number_input("红色 ≥（3h）", value=_d["rainstorm"]["红色"], step=5.0, key="rs_r")
        custom["rainstorm"] = {"蓝色": rs_b, "黄色": rs_y, "橙色": rs_o, "红色": rs_r}

        st.write("**霜冻检测阈值 (℃)**")
        col_fr1, col_fr2 = st.columns(2)
        with col_fr1:
            fr_b = st.number_input("蓝色 ≤", value=_d["frost"]["蓝色"], step=0.5, key="fr_b")
            fr_o = st.number_input("橙色 ≤", value=_d["frost"]["橙色"], step=0.5, key="fr_o")
        with col_fr2:
            fr_y = st.number_input("黄色 ≤", value=_d["frost"]["黄色"], step=0.5, key="fr_y")
        custom["frost"] = {"蓝色": fr_b, "黄色": fr_y, "橙色": fr_o}

        st.write("**霾检测阈值 (m)**")
        col_hz1, col_hz2 = st.columns(2)
        with col_hz1:
            hz_y = st.number_input("黄色 <", value=_d["haze"]["黄色"], step=100, key="hz_y")
        with col_hz2:
            hz_o = st.number_input("橙色 <", value=_d["haze"]["橙色"], step=100, key="hz_o")
        custom["haze"] = {"黄色": hz_y, "橙色": hz_o}

        st.write("**雷电检测窗口**")
        th_h = st.number_input("最近 N 小时内的雷暴码", min_value=1, max_value=24,
                               value=6, step=1, key="th_h")
        custom["thunder"] = {"hours": th_h}

        if st.button("[OK] 应用自定义阈值", use_container_width=True):
            # 写入会话状态，避免模块级全局把单个用户的阈值扩散到全部会话。
            st.session_state["_custom_thresholds"] = custom
            st.success("自定义阈值已应用（仅本会话生效）。")

    st.divider()
    st.checkbox("[调试] 显示详细错误信息", value=False, key="debug_mode",
                help="需同时在 Secrets 中设置 DEBUG_MODE=true 才会生效；"
                     "开启后图表/报告渲染失败时会展示完整 Python 报错堆栈。")
    # 已有数据时可在当前模块展开全站天气墙，分析结果保持原位。
    if st.session_state.get("df") is not None:
        if st.button("展开城市天气墙", key="sb_wall_cover",
                     use_container_width=True,
                     help="在当前模块展开天气墙，保留分析内容"):
            st.session_state["_weather_expanded"] = True
            st.session_state["_wall_show"] = True
            st.session_state["wall_show_toggle"] = True
            st.rerun()
    dark = st.checkbox("[显示] 暗色模式", value=st.session_state.get("dark_mode", False), key="dark_toggle",
                       help="切换「梦幻夜空 / 清透天空」主题，选择自动保存，重启后保持")
    if dark != st.session_state.get("dark_mode", False):
        # 需求 3：切换写入持久化（本地文件 + 登录时 Supabase user_metadata）
        theme_aether.set_theme(dark)
        st.rerun()
    # 天气墙显示开关：用户可自主显示/隐藏全站天气带，选择持久化（刷新保持）
    #
    # 单一真相源：以 widget 键 ``wall_show_toggle`` 为准，``_wall_show`` 只是它的
    # 一份只读镜像，供主区渲染时判断。
    #
    # 改造前这里把同一个开关拆成了两个状态（``_wall_show`` + widget 键），靠
    # 「值不一致才写回 + 再 st.rerun() 一次」缝合。这个写法有两个问题：
    #   1. 主题切换等无关 rerun 会插入同步间隙，两个状态存在可漂移的窗口，
    #      表现为「点一个开关，另一个的勾选状态跟着动」这类难以复现的现象；
    #   2. 每次切换都要多跑一轮完整脚本（整页重算），切换手感变钝。
    # 现在改成每次 rerun 都无条件同步镜像，且**不再额外 rerun**：
    # 开关值在本次渲染中立刻对主区生效（st.checkbox 同步返回新值）。
    wall_show = st.checkbox("[显示] 天气墙", value=st.session_state.get("_wall_show", True),
                            key="wall_show_toggle",
                            help="显示/隐藏全站天气带，选择自动保存")
    if st.session_state.get("_wall_show") != wall_show:
        st.session_state["_wall_show"] = wall_show
        from modules.city_prefs import save_show_wall
        save_show_wall(wall_show)  # 持久化：本地文件 + 登录时 Supabase
    st.divider()
    # 导入历史
    history = st.session_state.get("_import_history", [])
    if history:
        st.caption("📋 导入历史")
        for h in reversed(history[-3:]):
            st.caption(f"{h['time']} | {h['source']} | {h['n_rows']}条")
    st.divider()
    st.caption("[资料] 中国气象局第16号令 · 气象灾害预警信号发布与传播办法")
    st.divider()
    if is_authenticated():
        if st.button("[刷新] 重置当前模块数据", use_container_width=True,
                     key="sidebar_reset_current_tab",
                     help="清空当前 Tab 的业务数据（导入数据/预报/分析结果等），保留登录态和阈值设置"):
            _reset_current_tab()
    st.caption("※ 本平台分析结果仅供学习参考，不替代国家气象部门权威预报。")
    # 版本号展示：线上版本肉眼可辨（排查部署问题的重要依据）
    st.caption(f"© 气象数据交互分析平台 {APP_VERSION}")

# The native router owns URLs; the visible module selector sits below the brand.
from modules.ui.navigation import render_navigation
from modules.ui.shell import inject_workbench_style, render_brand, page_heading
from modules.ui.weather_region import render_weather_region
from modules.views.import_data import render_import_page

inject_workbench_style()
render_brand()


def _page_import():
    render_import_page(_safe_render, _adopt_dataset, _navigate_to, _render_data_summary_card)


def _page_visualization():
    _safe_render("可视化", render_visualization_tab, st.session_state.get("df"), st.session_state.get("source", ""))


def _page_forecast():
    _safe_render("数值预报", render_forecast_tab)


def _page_chart_reader():
    _safe_render("读图解析", render_chart_reader_tab)


def _page_export():
    _safe_render("报告导出", render_export_tab, _safe_render("报告-数据", _get_filtered_df),
                 st.session_state.get("warnings_list", []), st.session_state.get("quality_score", 0.0),
                 st.session_state.get("source", ""))


def _page_codec():
    _safe_render("报文解码", render_codec_tab)


_page, _route = render_navigation([_page_import, _page_visualization, _page_forecast,
                                   _page_chart_reader, _page_export, _page_codec])
_safe_render("城市天气", render_weather_region, _route)
with st.container(key="workbench_content"):
    _page.run()
