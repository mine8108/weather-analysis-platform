"""Shared vision model protocol and report serialization, independent of the web UI."""
import io
import json
from datetime import datetime

import requests

DEFAULT_BASE_URL = "https://api.deepseek.com"
VISION_TIMEOUT_SECONDS = 90
# 单次调用不再设固定输出预算：应用侧只按当日剩余 token 决定本次可用的 max_tokens，
# 每日配额是唯一的 token 约束（见 modules/chart_reader.quota_budget）。

_VISION_SYSTEM_PROMPT = (
    "你是严谨的气象分析助手，只依据用户提供的图像与说明进行判读，"
    "不做无根据的推测，中文输出。"
)


# 空正文的处置提示。三种常见原因的处置完全不同，只报「空内容」等于丢掉现场。
_FINISH_HINTS = {
    "length": "输出被截断：可能撞上服务商自身的输出上限，或当日剩余 token 已不足"
              "以容纳完整正文。可精简补充说明、减少图片张数，或次日再试。",
    "content_filter": "内容被服务商安全策略拦截，请更换图片或模型。",
    "stop": "模型正常结束却没输出正文，最常见的原因是该模型不支持图像输入。",
}


def _extract_message_text(message):
    """取正文，兼容 content 为字符串与分片列表两种形态。

    部分 OpenAI 兼容服务商把 content 返回为
    ``[{"type": "text", "text": ...}, ...]``。只认字符串会把这类正常响应误判为空正文。
    """
    content = message.get("content")
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        pieces = []
        for item in content:
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                pieces.append(item["text"])
            elif isinstance(item, str):
                pieces.append(item)
        return "\n".join(piece.strip() for piece in pieces if piece.strip())
    return ""


def _response_snippet(data, limit=300):
    """原始响应片段，把服务商的实际返回带进错误信息，便于直接判因。"""
    try:
        raw = json.dumps(data, ensure_ascii=False)
    except (TypeError, ValueError):
        raw = str(data)
    return raw if len(raw) <= limit else raw[:limit] + "…"


def _empty_content_reason(choice, message, model, data):
    """空正文的错误文本：finish_reason、模型名、响应片段一并带出。"""
    finish = str(choice.get("finish_reason") or "未提供")
    detail = "finish_reason=%s，model=%s" % (finish, model)
    reasoning = str(message.get("reasoning_content") or "").strip()
    if reasoning:
        detail += "；响应只有 reasoning_content（%d 字），正文为空" % len(reasoning)
    return ("视觉模型返回空正文（%s）。%s响应片段：%s"
            % (detail, _FINISH_HINTS.get(finish, ""), _response_snippet(data)))


def _as_int(value):
    """把服务商返回的计数安全转成 int；缺失、字符串、None 一律按 0。"""
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _normalize_usage(usage):
    """把 usage 归一化为 {prompt, completion, reasoning, total}。

    不同服务商字段名不一致，reasoning 还藏在 completion_tokens_details 里。
    归一化后调用方不需要知道服务商差异。
    """
    usage = usage if isinstance(usage, dict) else {}
    def valid_count(key):
        value = usage.get(key)
        return (isinstance(value, int) and not isinstance(value, bool) and value >= 0
                or isinstance(value, str) and value.isascii() and value.isdecimal())
    if not (valid_count("total_tokens")
            or valid_count("prompt_tokens") and valid_count("completion_tokens")):
        return {}  # 缺失或异常的计数必须保留为未知用量，不能释放预留预算。
    details = usage.get("completion_tokens_details")
    details = details if isinstance(details, dict) else {}
    return {
        "prompt": _as_int(usage.get("prompt_tokens")),
        "completion": _as_int(usage.get("completion_tokens")),
        "reasoning": _as_int(details.get("reasoning_tokens")),
        "total": _as_int(usage.get("total_tokens")),
    }


def call_vision_llm(prompt, images_b64, api_key, base_url=None, model=None,
                    max_tokens=None, usage_out=None, stream=False, read_timeout=None):
    """调用多模态模型生成读图解读。失败抛异常，由调用方处理。

    images_b64 为 data URL 列表（``data:image/jpeg;base64,...``）。
    ``max_tokens`` 省略时不向服务商传该字段，单次调用不设固定上限；传入时用
    调用方算出的当日剩余额度约束本次输出，保证日配额不被单次调用突破。
    ``usage_out`` 传入 dict 时会写入归一化后的用量；**失败路径也会写**，因为
    服务商对这次调用已经计费了（实测被截断的调用照样扣满预算）。只记成功路径
    会让失败风暴在账面上完全隐形。
    """
    if not model:
        raise ValueError("未指定视觉模型（LLM_VISION_MODEL）")
    base_url = (base_url or DEFAULT_BASE_URL).rstrip("/")

    content = [{"type": "text", "text": prompt}]
    for data_url in images_b64 or []:
        content.append({"type": "image_url", "image_url": {"url": data_url}})

    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": _VISION_SYSTEM_PROMPT},
            {"role": "user", "content": content},
        ],
        "temperature": 0.3,
    }
    if max_tokens is not None:
        payload["max_tokens"] = int(max_tokens)
    if stream:
        payload.update(stream=True, stream_options={"include_usage": True})

    url = base_url + "/chat/completions"
    headers = {
        "Authorization": "Bearer %s" % api_key,
        "Content-Type": "application/json",
    }

    def _post():
        if stream:
            return requests.post(url, headers=headers, json=payload,
                                 timeout=(10, read_timeout or 180), stream=True, allow_redirects=False)
        return requests.post(url, headers=headers, json=payload,
                             timeout=VISION_TIMEOUT_SECONDS)

    resp = _post()
    # 无法确认供应商支持的上限时终止，禁止删除预算约束后重试。
    if (getattr(resp, "status_code", None) == 400
            and "max_tokens" in payload
            and "max_tokens" in str(getattr(resp, "text", "")).lower()):
        raise ValueError("视觉服务拒绝 max_tokens 预算参数；本次已停止，"
                         "请配置支持输出限额的模型或调整预算后重试。")
    resp.raise_for_status()
    if stream:
        data = _consume_vision_stream(resp, usage_out)
    else:
        from utils import check_response_size
        check_response_size(resp)
        data = resp.json()
    # 记账先于解析：后面任何分支抛异常，用量都已经落账
    if usage_out is not None and isinstance(data.get("usage"), dict) and data["usage"]:
        usage_out.update(_normalize_usage(data.get("usage")))
    try:
        choice = data["choices"][0]
        message = choice["message"]
    except (KeyError, IndexError, TypeError):
        raise ValueError("视觉模型返回结构异常，未取到 choices/message。响应片段：%s"
                         % _response_snippet(data))

    text = _extract_message_text(message)
    if stream and choice.get("finish_reason") != "stop":
        raise ValueError("视觉模型输出未正常完成（finish_reason=%s），未自动重新生成。" % choice.get("finish_reason"))
    if not text:
        raise ValueError(_empty_content_reason(choice, message, model, data))
    return text


def _consume_vision_stream(response, usage_out):
    """Qwen streaming keeps visible text and final usage; reasoning text is discarded."""
    parts, usage, finish, done, size = [], None, None, False, 0
    try:
        for raw in response.iter_lines(chunk_size=1):
            if not raw:
                continue
            size += len(raw)
            if size > 2 * 1024 * 1024:
                raise ValueError("视觉模型流式响应超过接收上限。")
            line = raw.decode("utf-8") if isinstance(raw, bytes) else raw
            if not line.startswith("data:"):
                continue
            value = line[5:].strip()
            if value == "[DONE]":
                done = True
                break
            chunk = json.loads(value)
            if not isinstance(chunk, dict) or chunk.get("error"):
                raise ValueError("视觉服务流式响应异常，未自动重发。")
            if isinstance(chunk.get("usage"), dict):
                usage = chunk["usage"]
                if usage_out is not None:
                    usage_out.update(_normalize_usage(usage))
            for choice in chunk.get("choices") or []:
                if choice.get("index", 0) != 0:
                    continue
                content = (choice.get("delta") or {}).get("content")
                if isinstance(content, str):
                    parts.append(content)
                if choice.get("finish_reason"):
                    finish = choice["finish_reason"]
    except (requests.RequestException, UnicodeError, json.JSONDecodeError):
        raise ValueError("读图结果传输中断，已保留已知用量或未知用量预算；未自动重发。") from None
    finally:
        response.close()
    if not done:
        raise ValueError("未收到读图结果的结束回执，已保留预算；未自动重发。")
    return {"usage": usage, "choices": [{"message": {"content": "".join(parts)}, "finish_reason": finish}]}


# ============================================================
# 二、报告排版与导出
# ============================================================

def parse_sections(text):
    """Recognize section headings at line starts; inline citations remain body text."""
    import re
    parts = re.split(r"(?m)^[ \t]*(?:#{1,6}[ \t]+)?(?:\d+[.、．][ \t]*)?(?:\*\*)?【([^】\n]{1,24})】(?:\*\*)?[ \t]*", text or "")
    sections = []
    preamble = parts[0].strip()
    if preamble:
        sections.append(("解读摘要", preamble))
    for i in range(1, len(parts), 2):
        title = parts[i].strip()
        body = parts[i + 1].strip() if i + 1 < len(parts) else ""
        if title:
            sections.append((title, body))
    return sections


def build_report_meta(scope, title="气象读图解析报告"):
    """构造报告元信息。版本号由页面注入，正文不硬编码。"""
    from zoneinfo import ZoneInfo
    return {"scope": scope, "title": title,
            "generated": datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d %H:%M UTC+8")}


def _set_cjk(run, font="Noto Sans SC"):
    """设置段落样式或文本片段的中西文字体。"""
    from docx.oxml.ns import qn
    run.font.name = font
    rpr = run._element.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = rpr.makeelement(qn("w:rFonts"), {})
        rpr.append(rfonts)
    rfonts.set(qn("w:eastAsia"), font)
    rfonts.set(qn("w:ascii"), font)
    rfonts.set(qn("w:hAnsi"), font)


def _build_docx(sections, meta, images=None):
    """导出 .docx（学术白底版式）。images 非空时把原图嵌入报告，便于留档。"""
    from docx import Document
    from docx.shared import Pt, RGBColor, Cm

    doc = Document()
    normal = doc.styles["Normal"]
    normal.font.size = Pt(11)
    _set_cjk(normal)

    title = doc.add_heading(meta.get("title", "气象读图解析报告"), level=0)
    for run in title.runs:
        _set_cjk(run)
    sub = doc.add_paragraph()
    srun = sub.add_run("生成时间：%s    数据范围：%s"
                       % (meta["generated"], meta["scope"]))
    srun.font.size = Pt(9)
    srun.font.color.rgb = RGBColor(0x64, 0x74, 0x8B)
    _set_cjk(srun)

    # 原图紧随页头，读图报告不带图会失去留档价值
    # 只可能是 PNG/JPEG：读图管线保证不输出 WebP（python-docx 不支持）
    for item in (images or []):
        data = item.get("data_bytes")
        if not data:
            continue
        picture = doc.add_paragraph()
        picture.alignment = 1  # 居中
        picture.add_run().add_picture(io.BytesIO(data), width=Cm(15))
        caption = doc.add_paragraph()
        crun = caption.add_run(item.get("name", "上传图片"))
        crun.font.size = Pt(8)
        crun.font.color.rgb = RGBColor(0x64, 0x74, 0x8B)
        _set_cjk(crun)

    for title_txt, body in sections:
        heading = doc.add_heading(title_txt, level=1)
        for run in heading.runs:
            _set_cjk(run)
        for para_text in body.split("\n"):
            if para_text.strip():
                para = doc.add_paragraph(para_text.strip())
                for run in para.runs:
                    _set_cjk(run)

    buf = io.BytesIO()
    doc.save(buf)
    buf.seek(0)
    return buf.getvalue()
