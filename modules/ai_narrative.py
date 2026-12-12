"""AI 解读报告层：多模态读图调用 + 报告排版与导出。

职责边界：
- ``resolve_vision_config`` / ``call_vision_llm``：OpenAI 兼容的多模态调用，provider 无关。
- ``parse_sections`` / ``build_report_meta`` / ``_report_html`` / ``_build_docx`` /
  ``display_report``：把模型输出渲染为报告卡片，并导出 .docx（含原图）与 .md。

设计约束：
- 视觉模型密钥走 ``st.secrets``，绝不进代码与前端。
- ``LLM_VISION_MODEL`` 未配置即视为「未配置」，**不回落** ``LLM_MODEL``：默认的
  ``deepseek-chat`` 无视觉能力，回落会造成「配了却一直失败」的隐性故障。
- 调用失败**不做文本降级**：文本模型读不了图，编造摘要等同幻觉。失败由调用方
  展示可读错误并保留原图，本模块只抛异常，不产出替代文本。
"""

import html
import requests
import streamlit as st
from modules.ui.downloads import download_button
from modules.vision_transport import (
    DEFAULT_BASE_URL, VISION_TIMEOUT_SECONDS, _VISION_SYSTEM_PROMPT, _build_docx,
    _extract_message_text, _normalize_usage, build_report_meta, call_vision_llm, parse_sections,
)


def _secret(name, default=""):
    """读取 st.secrets，缺文件时兜底。

    ``st.secrets.get`` 在 secrets 文件完全不存在时会抛
    ``StreamlitSecretNotFoundError``（而不是返回默认值），必须在唯一入口兜住，
    否则未配置密钥的环境会整页崩溃而不是给出配置指引。
    """
    try:
        value = st.secrets.get(name, default)
    except Exception:  # noqa: BLE001 - 缺密钥文件、解析失败等都按未配置处理
        return default
    return default if value is None else value


def resolve_vision_config(profile=None):
    """解析视觉模型配置。传profile时使用工作台的Qwen/Terra/Sol档位。

    不传profile时保留旧接口行为：模型名须显式配置LLM_VISION_MODEL。
    """
    if profile is not None:
        from modules.vision_service import resolve_config
        return resolve_config(profile, secret_getter=_secret)
    # Legacy integrations may still explicitly request their former provider.
    # The workbench always passes the selected vision profile.
    model = str(_secret("LLM_VISION_MODEL") or "").strip()
    if not model:
        return None
    api_key = str(_secret("LLM_VISION_API_KEY")
                  or _secret("LLM_API_KEY") or "").strip()
    if not api_key:
        return None
    base_url = str(_secret("LLM_VISION_BASE_URL")
                   or _secret("LLM_BASE_URL")
                   or DEFAULT_BASE_URL).strip().rstrip("/")
    return {"api_key": api_key, "base_url": base_url, "model": model}


_CSS = """
/* 屏幕预览用 token 取色，跟随明暗主题；.docx 导出仍保持学术白底版式
   （见 _build_docx），因此两者视觉不再强绑定。 */
.report-card{background:var(--bg-primary);color:var(--text-primary);
  border:1px solid var(--border-color);
  border-radius:10px;padding:20px 24px;margin:10px 0;
  box-shadow:var(--shadow-sm);
  font-family:"Noto Sans SC","PingFang SC","Source Han Sans SC",sans-serif;
  line-height:1.75;}
.report-head{border-bottom:2px solid var(--accent);padding-bottom:8px;margin-bottom:14px;}
.report-title{font-size:20px;font-weight:700;color:var(--accent);letter-spacing:1px;}
.report-sub{font-size:12px;color:var(--text-muted);margin-top:4px;}
.sec{margin:14px 0;}
.sec-h{font-size:15px;font-weight:700;color:var(--accent);
  border-left:4px solid var(--accent);padding-left:10px;margin-bottom:6px;}
.report-card p{margin:4px 0;font-size:14px;color:var(--text-secondary);}
"""


def _report_html(sections, meta):
    """生成学术风报告 HTML（配色走 token，跟随应用主题）。"""
    body_html = ""
    for title, body in sections:
        paras = [p for p in body.split("\n") if p.strip()]
        if not paras:
            continue
        p_html = "".join("<p>%s</p>" % html.escape(p) for p in paras)
        body_html += ('<div class="sec"><div class="sec-h">%s</div>%s</div>'
                      % (html.escape(title), p_html))
    return (
        '<div class="report-card">'
        '<div class="report-head">'
        '<div class="report-title">%s</div>'
        '<div class="report-sub">生成时间：%s　｜　数据范围：%s</div>'
        "</div>%s</div>"
        "<style>%s</style>"
        % (html.escape(meta.get("title", "气象读图解析报告")),
           html.escape(meta["generated"]), html.escape(meta["scope"]),
           body_html, _CSS)
    )


def display_report(text, meta, images=None,
                   docx_name="气象读图解析报告.docx",
                   md_name="气象读图解析报告.md"):
    """统一渲染：报告卡片 + .docx（含原图）+ .md 原文下载。"""
    sections = parse_sections(text)
    st.markdown(_report_html(sections, meta), unsafe_allow_html=True)

    try:
        docx_bytes = _build_docx(sections, meta, images)
        download_button(
            label="[下载] 解读报告 (.docx)",
            data=docx_bytes,
            file_name=docx_name,
            mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            key="report_download_docx",
        )
    except Exception as exc:  # noqa: BLE001 - 导出失败不影响展示
        st.warning("报告生成成功，但 .docx 导出失败：%s" % exc)

    download_button(
        label="[下载] 解读原文 (.md)",
        data=(text or "").encode("utf-8"),
        file_name=md_name,
        mime="text/markdown",
        key="report_download_md",
    )
