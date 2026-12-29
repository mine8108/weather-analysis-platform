"""用户使用手册回归测试。

分两部分：
- 解析器与 HTML 生成：用合成夹具，不依赖真实手册内容；
- 内容契约：校验 docs/用户使用手册.md 的章节结构、事实锚点与禁用词。

无 pytest 时可直接运行（`python -B tests/test_manual.py`）。
"""
import io
import os
import sys

_APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _APP_DIR not in sys.path:
    sys.path.insert(0, _APP_DIR)

FIXTURE = """# 手册

导言段落。

## 1. 第一章

正文一。

### 1.1 小节

小节正文。

| 列 A | 列 B |
|---|---|
| 1 | 2 |

## 2. 第二章

正文二。
"""


# ============================================================
# 一、解析器与 HTML 生成（合成夹具）
# ============================================================

def test_parse_chapters_extracts_index_title_body():
    from modules.manual import parse_chapters
    chapters = parse_chapters(FIXTURE)
    assert [c["index"] for c in chapters] == [1, 2]
    assert [c["title"] for c in chapters] == ["第一章", "第二章"]
    assert "正文一" in chapters[0]["body_md"]
    assert "1.1 小节" in chapters[0]["body_md"]
    assert chapters[0]["anchor"] == "ch-1"


def test_parse_chapters_tolerates_gaps_without_raising():
    """编号不连续只返回实际章节，不抛异常（文档小错不应让整页不可用）。"""
    from modules.manual import parse_chapters
    text = "## 1. 甲\n\nA\n\n## 3. 丙\n\nC\n"
    chapters = parse_chapters(text)
    assert [c["index"] for c in chapters] == [1, 3]


def test_parse_chapters_ignores_h3_headings():
    from modules.manual import parse_chapters
    text = "## 1. 甲\n\n### 1.1 子节\n\nA\n"
    chapters = parse_chapters(text)
    assert len(chapters) == 1
    assert "### 1.1 子节" in chapters[0]["body_md"]


def test_parse_chapters_empty_text_returns_empty_list():
    from modules.manual import parse_chapters
    assert parse_chapters("") == []
    assert parse_chapters("# 只有一级标题\n") == []


def test_build_manual_html_embeds_anchors_and_toc():
    from modules.manual import build_manual_html
    text = build_manual_html(FIXTURE).decode("utf-8")
    assert "<!DOCTYPE html>" in text
    assert 'id="ch-1"' in text and 'id="ch-2"' in text
    assert 'href="#ch-1"' in text and 'href="#ch-2"' in text
    assert "第一章" in text
    assert "<style>" in text


def test_build_manual_html_renders_tables():
    from modules.manual import build_manual_html
    text = build_manual_html(FIXTURE).decode("utf-8")
    assert "<table>" in text
    assert "<th>" in text


def test_build_manual_html_reports_version():
    from config import APP_VERSION
    from modules.manual import build_manual_html
    text = build_manual_html(FIXTURE).decode("utf-8")
    assert APP_VERSION in text


def test_build_manual_html_escapes_html_in_content():
    """正文里的裸 HTML 必须被转义，避免导出文件被注入。"""
    from modules.manual import build_manual_html
    text = build_manual_html("## 1. 甲\n\n<script>alert(1)</script>\n").decode("utf-8")
    assert "<script>alert(1)</script>" not in text


def test_build_manual_html_is_utf8_bytes():
    from modules.manual import build_manual_html
    raw = build_manual_html(FIXTURE)
    assert isinstance(raw, bytes)
    assert "手册" in raw.decode("utf-8")


def test_manual_html_css_is_self_contained():
    """导出 HTML 是独立文档：它引用的每个 CSS 变量都必须自带定义。

    这条锁的是「导出的文件拿到别的机器上打开仍然有样式」——所以它不能依赖应用内
    的 design_tokens。同时这也是 research/check_py_vars.py 曾长期误报 --muted 的
    原因：那是本文件自带的调色板，不是 token 名写错。
    审计已修正为把同文件内的 `--x:` 定义计入；这条测试从产品侧独立守住同一性质。
    """
    import re
    from modules.manual import build_manual_html
    html = build_manual_html(FIXTURE).decode("utf-8")
    defined = set(re.findall(r"--([A-Za-z0-9_-]+)\s*:", html))
    used = set(re.findall(r"var\(--([A-Za-z0-9_-]+)\)", html))
    assert used, "导出 HTML 里没有找到任何 var() 引用，测试可能失效"
    assert used <= defined, sorted(used - defined)


def test_load_manual_markdown_returns_empty_when_missing():
    """文件缺失时返回空串而不是抛异常，由页面负责提示。"""
    from modules import manual
    original = manual.MANUAL_PATH
    try:
        manual.MANUAL_PATH = os.path.join(_APP_DIR, "docs", "__not_exist__.md")
        assert manual.load_manual_markdown() == ""
    finally:
        manual.MANUAL_PATH = original


# ============================================================
# 二、legacy_app.py 接线
# ============================================================

def _app_source():
    with io.open(os.path.join(_APP_DIR, "legacy_app.py"), encoding="utf-8") as handle:
        return handle.read()


def test_app_wires_manual_entry_and_interception():
    """legacy_app.py 必须提供侧边栏入口并在主区之前拦截手册页。"""
    source = _app_source()
    assert "render_sidebar_entry" in source
    assert "_manual_open" in source
    assert "render_manual_page" in source
    # 拦截必须发生在 Tab 导航之前，否则手册页会与 Tab 内容叠加
    assert source.index("render_manual_page") < source.index("_page, _route = render_navigation(")


def test_app_manual_interception_stops_script():
    """拦截分支必须 st.stop()，否则手册页之后仍会渲染 Tab。"""
    source = _app_source()
    idx = source.index("render_manual_page")
    window = source[idx:idx + 400]
    assert "st.stop()" in window, window


def test_app_manual_entry_is_in_sidebar_block():
    """手册入口按钮必须渲染在 st.sidebar 上下文内。"""
    source = _app_source()
    sidebar_start = source.index("with st.sidebar:")
    entry_idx = source.index("render_sidebar_entry")
    # 入口位于侧边栏块内：在侧边栏开始之后、主内容区之前的范围内
    main_start = source.index("from modules.ui.navigation import render_navigation")
    assert sidebar_start < entry_idx < main_start


# ============================================================
# 三、手册内容契约（针对真实 docs/用户使用手册.md）
# ============================================================

EXPECTED_TITLES = ["这份手册怎么用", "判断当前模式和可用功能", "登录、注册与本地启动", "导航与天气墙",
                   "数据导入与质量控制", "可视化分析怎么读", "数值预报",
                   "AI 读图解析", "报告导出", "报文解码",
                   "ERA5 再分析数据获取", "数据保存、阈值与工作台设置",
                   "常见问题与排查顺序", "标准、单位与术语速查"]


def _manual_text():
    from modules.manual import load_manual_markdown
    return load_manual_markdown()


def test_manual_exists_and_is_readable():
    from modules.manual import MANUAL_PATH
    assert os.path.exists(MANUAL_PATH), MANUAL_PATH
    assert len(_manual_text()) > 6000, "手册正文过短，疑似未完成"


def test_manual_has_fourteen_contiguous_chapters():
    from modules.manual import parse_chapters
    chapters = parse_chapters(_manual_text())
    assert [c["index"] for c in chapters] == list(range(1, 15))
    assert [c["title"] for c in chapters] == EXPECTED_TITLES


def test_every_chapter_has_substance():
    from modules.manual import parse_chapters
    for chapter in parse_chapters(_manual_text()):
        assert len(chapter["body_md"].strip()) >= 300, \
            "第 %d 章内容过薄" % chapter["index"]


def test_manual_contains_no_placeholders():
    text = _manual_text()
    for bad in ("TODO", "TBD", "待补", "XXX", "待定"):
        assert bad not in text, bad


def test_manual_has_no_stale_tab_references():
    text = _manual_text()
    for bad in ("再分析数据处理", "气候态", "全站城市天气带", "旧站", "旧版", "侧边栏",
                "评审 / 老师", "三类读者", "三条阅读路径", "Tab", "st.sidebar"):
        assert bad not in text, bad


def test_manual_states_actual_aqi_standard():
    """手册区分逐时 AQI、分期日均限值及 NOx 与 NO₂。"""
    from config import AQI_STANDARD_LABEL, LIMIT_STANDARD_LABEL
    text = _manual_text()
    for term in (AQI_STANDARD_LABEL, LIMIT_STANDARD_LABEL.split(" 二级")[0], "20 个", "NO₂", "NOx", "2031"):
        assert term in text


def test_manual_mentions_current_navigation():
    from modules.manual import parse_chapters
    chapters = parse_chapters(_manual_text())
    for chapter in chapters:
        body = chapter["body_md"]
        assert "### 首次使用者" in body and "### 排障者" in body, chapter["title"]
    for need in ("天气墙", "数据导入", "可视化分析", "数值预报", "AI 读图解析",
                 "报告导出", "报文解码", "左上角", "右上角"):
        assert need in chapters[3]["body_md"], need


def test_manual_documents_upload_limits_and_terminal_path():
    """第 8 章需写明图片与配额上限，第 11 章需写明手动打开终端与许可接受。"""
    text = _manual_text()
    assert "1.5 MiB" in text
    assert "7.5 MiB" in text
    assert "最多 5 张" in text
    assert "80,000" in text
    assert "终端" in text
    assert "许可" in text


def test_manual_html_export_is_self_contained():
    import re
    from modules.manual import build_manual_html
    text = build_manual_html(_manual_text()).decode("utf-8")
    assert text.count('id="ch-') == 14
    ids = re.findall(r' id="([^"]+)"', text)
    assert len(ids) == len(set(ids))
    assert set(re.findall(r'href="#([^"]+)"', text)) <= set(ids)
    assert 'href="#ch-13"' in text.split('<section class="chapter">')[1]
    assert "气象分析工作台" in text
    assert "<table>" in text
    for title in EXPECTED_TITLES:
        assert title in text, title


def test_manual_does_not_describe_removed_main_area_expander():
    """主区「使用手册折叠块」已在读图解析改造中删除，手册不得再描述它。"""
    assert "使用手册折叠块" not in _manual_text()


def test_manual_documents_global_weather_and_evidence_workflow():
    """操作手册须描述当前全站导航与原图核对流程。"""
    from modules.manual import parse_chapters
    text = _manual_text()
    chapters = {c["index"]: c["body_md"] for c in parse_chapters(text)}
    for index, labels in {
        1: ("下载模板", "导入并检查", "ST01", "下载 Word 报告"),
        4: ("管理城市", "我的关注", "查看预报", "3、7 或 16 天"),
        5: ("文件上传", "手动录入", "在线数据", "ERA5", "确认追加"),
        7: ("获取预报", "本地逐时预报", "运行预报验证"),
        8: ("核心结论", "生成时冻结", "原图核对", "结束本地追踪"),
        9: ("处理后观测 CSV", "逐时预报 CSV"),
        10: ("填入示例", "解码报文", "核对原文与 JSON"),
        11: ("核对请求参数", "下载 ERA5 脚本包"),
        12: ("预警阈值设置", "打开上一版", "重置当前模块"),
    }.items():
        for label in labels:
            assert label in chapters[index], (index, label)
    assert "默认预置全国 34" not in text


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
