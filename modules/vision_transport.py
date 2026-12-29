"""Shared vision model protocol and report serialization, independent of the web UI."""
import io
import json
from datetime import datetime

import requests

DEFAULT_BASE_URL = "https://api.deepseek.com"
DEEPSEEK_MODEL = "deepseek-flash"
VISION_TIMEOUT_SECONDS = 90

_VISION_SYSTEM_PROMPT = (
    "你是严谨的气象分析助手，只依据用户提供的图像与说明进行判读，"
    "不做无根据的推测，中文输出。"
)


# 空正文的处置提示。三种常见原因的处置完全不同，只报「空内容」等于丢掉现场。
_FINISH_HINTS = {
    "length": "输出被截断：可能撞上服务商自身的输出上限，或当日剩余 token 已不足"
              "以容纳完整正文。可精简补充说明、减少图片张数，或次日再试。",
    "content_filter": "内容被服务商安全策略拦截，请更换图片或模型。",
    "stop": "模型已结束但未返回可用正文，请核对图片与用量。",
}


class VisionError(ValueError):
    """A locally authored error safe to show without the provider response."""


def rejection_message(status):
    reason = {
        400: "请核对图片和模型参数", 401: "请管理员检查服务端认证",
        402: "请管理员核对服务商余额", 403: "请管理员核对模型访问权限",
        404: "请管理员核对模型名称与接口地址", 413: "请减少图片数量或缩小图片",
        422: "请核对图片和模型参数", 429: "请稍后再试或联系管理员检查服务商限额",
    }.get(status)
    return f"模型服务拒绝请求（HTTP {status}），{reason}。" if reason else ""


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


def _token_count(value):
    if isinstance(value, str) and value.isascii() and value.isdecimal() and len(value) <= 18:
        value = int(value)
    return value if type(value) is int and 0 <= value < 10**18 else None


def _normalize_usage(usage):
    """把 usage 归一化为 {prompt, completion, reasoning, total}。

    不同服务商字段名不一致，reasoning 还藏在 completion_tokens_details 里。
    归一化后调用方不需要知道服务商差异。
    """
    if not isinstance(usage, dict):
        return {}
    prompt = _token_count(usage.get("prompt_tokens"))
    completion = _token_count(usage.get("completion_tokens"))
    total = _token_count(usage.get("total_tokens"))
    if "prompt_tokens" not in usage and "completion_tokens" not in usage and total is not None:
        return {"prompt": 0, "completion": 0, "reasoning": 0, "total": total}
    if prompt is None or completion is None:
        return {}
    if "total_tokens" in usage and total != prompt + completion:
        return {}
    details = usage.get("completion_tokens_details") or {}
    if not isinstance(details, dict):
        return {}
    reasoning = _token_count(details.get("reasoning_tokens", 0))
    if reasoning is None or reasoning > completion:
        return {}
    return {"prompt": prompt, "completion": completion, "reasoning": reasoning, "total": prompt + completion}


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
    }
    if model == DEEPSEEK_MODEL:
        # The chart prompt supplies the JSON example. Keep Flash's native thinking mode.
        payload["response_format"] = {"type": "json_object"}
    else:
        payload["temperature"] = 0.3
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
    if stream and not 200 <= resp.status_code < 300:
        resp.close()
        raise VisionError(rejection_message(resp.status_code) or "模型服务未正常响应，请先核对用量。")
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
    if stream and (choice.get("finish_reason") != "stop" or not text):
        raise VisionError(_FINISH_HINTS.get(choice.get("finish_reason"), "读图结果未正常完成，请先核对用量。"))
    if not text:
        raise ValueError(_empty_content_reason(choice, message, model, data))
    return text


# A stream can carry a JSON envelope per token. Bound that traffic separately
# from the visible report so the last event containing usage can still arrive.
_MAX_STREAM_BYTES = 32 * 1024 * 1024
_MAX_VISIBLE_BYTES = 2 * 1024 * 1024


def _consume_vision_stream(response, usage_out, *, receipt=None):
    """Discard reasoning. An optional local receipt retains model and raw usage only."""
    parts, usage, finish, done = [], None, None, False
    stream_size = visible_size = 0
    try:
        for raw in response.iter_lines(chunk_size=512):
            stream_size += len(raw) + 1
            if stream_size > _MAX_STREAM_BYTES:
                raise VisionError("视觉模型流式传输量超过接收上限，请先核对用量。")
            if not raw:
                continue
            line = raw.decode("utf-8") if isinstance(raw, bytes) else raw
            if not line.startswith("data:"):
                continue
            value = line[5:].strip()
            if value == "[DONE]":
                done = True
                break
            chunk = json.loads(value)
            if not isinstance(chunk, dict) or chunk.get("error"):
                raise VisionError("视觉服务流式响应异常。")
            if receipt is not None and chunk.get("model"):
                receipt["returned_model"] = chunk["model"]
            if isinstance(chunk.get("usage"), dict):
                usage = chunk["usage"]
                if receipt is not None:
                    receipt["usage"] = usage
                if usage_out is not None:
                    usage_out.update(_normalize_usage(usage))
            for choice in chunk.get("choices") or []:
                if choice.get("index", 0) != 0:
                    continue
                content = (choice.get("delta") or {}).get("content")
                if isinstance(content, str) and content:
                    visible_size += len(content.encode("utf-8"))
                    if visible_size <= _MAX_VISIBLE_BYTES:
                        parts.append(content)
                if choice.get("finish_reason"):
                    finish = choice["finish_reason"]
    except (requests.RequestException, UnicodeError, json.JSONDecodeError):
        raise VisionError("读图结果传输中断，请先核对用量。") from None
    finally:
        response.close()
    if not done:
        raise VisionError("未收到读图结果的结束回执，请先核对用量。")
    if visible_size > _MAX_VISIBLE_BYTES:
        raise VisionError("视觉模型可见正文超过接收上限。")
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
    from docx.image.image import Image as DocxImage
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
    section = doc.sections[0]
    max_width = min(Cm(15), section.page_width - section.left_margin - section.right_margin)
    body_height = section.page_height - section.top_margin - section.bottom_margin
    for i, item in enumerate(images or []):
        data = item.get("data_bytes")
        if not data:
            continue
        picture = doc.add_paragraph()
        picture.alignment = 1  # 居中
        picture.paragraph_format.keep_with_next = True
        picture.paragraph_format.space_after = Pt(3)
        picture.paragraph_format.line_spacing = 1.0
        # Keep the original image bytes. Reserve caption space, and room for
        # the title and metadata on page one. Scale by pixels, ignoring DPI.
        max_height = body_height - Cm(5.5 if i == 0 else 2.5)
        source = DocxImage.from_blob(data)
        scale = min(max_width / source.px_width, max_height / source.px_height)
        picture.add_run().add_picture(io.BytesIO(data), width=round(source.px_width * scale),
                                      height=round(source.px_height * scale))
        caption = doc.add_paragraph()
        caption.alignment = 1
        caption.paragraph_format.keep_together = True
        caption.paragraph_format.line_spacing = 1.0
        caption.paragraph_format.space_before = Pt(0)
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
