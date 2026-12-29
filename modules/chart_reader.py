"""Streamlit 读图界面。图片处理、提示词与预算计算由两个入口共用。"""
import hashlib
import time
from collections import OrderedDict

import streamlit as st
from modules.ui.table import render_table
from modules.chart_core import (
    ALLOWED_UPLOAD_TYPES, JPEG_QUALITY, MAX_EDGE_PX, MAX_GENERATIONS_PER_SESSION,
    MAX_IMAGES, MAX_IMAGE_BYTES, MAX_PIXELS, MAX_RAW_BYTES, MAX_TOTAL_BYTES,
    MIN_EDGE_PX, MIN_INTERVAL_SECONDS, SAFETY_MARGIN_TOKENS, USAGE_KEYS,
    build_chart_prompt, cached_report_images, check_total_size, daily_quota_exhausted,
    estimate_image_tokens, format_daily_quota, format_usage, image_to_data_url,
    merge_usage, prepare_image, quota_allows, quota_budget, report_images_for_export,
)

# 处理结果缓存：按原始字节哈希，避免每次 rerun 重复解码/重编码（SEC-13）
_PROCESS_CACHE = OrderedDict()
_PROCESS_CACHE_MAX = 12

def process_image(raw, name):
    """带缓存的图片处理入口（SEC-13）：同一份字节只解码/重编码一次。"""
    try:
        key = hashlib.sha256(raw).hexdigest() + "|" + str(name or "")[:80]
    except Exception:
        key = None
    if key is not None:
        cached = _PROCESS_CACHE.get(key)
        if cached is not None:
            _PROCESS_CACHE.move_to_end(key)
            return dict(cached)
    result = prepare_image(raw, name, raw_limit=MAX_RAW_BYTES, image_limit=MAX_IMAGE_BYTES)
    if key is not None:
        _PROCESS_CACHE[key] = dict(result)
        _PROCESS_CACHE.move_to_end(key)
        while len(_PROCESS_CACHE) > _PROCESS_CACHE_MAX:
            _PROCESS_CACHE.popitem(last=False)
    return result


# ============================================================
# 页面渲染
# ============================================================

_SETUP_HINT = (
    "读图解析使用服务端配置。本地可使用项目根目录下已被Git忽略的"
    " `.env.local`，也支持进程环境变量或 Streamlit Secrets。\n\n"
    "默认 DeepSeek Flash 使用 `DEEPSEEK_API_KEY`，连接 DeepSeek 官方接口。\n\n"
    "GPT-6.3 Astra 使用 `OPENAI_API_KEY`，两家密钥独立。"
    "`OPENAI_BASE_URL` 可选，默认 `https://api.openai.com/v1`。"
)

_FAILURE_TABLE = """
| 现象 | 可能原因 | 处置 |
|---|---|---|
| 提示「读图解析尚未配置」 | 所选模型的服务端凭据未配置 | 按上方说明完成服务端配置 |
| 某张图标记为失败 | 超过体积/像素上限、分辨率过低或文件不是有效图片 | 按该图给出的原因处理；伪装扩展名的文件会被拒绝 |
| 整体拒绝上传 | 张数超过 5 张、单图超过 1.5 MiB，或提交合计超过 7.5 MiB | 减少张数或先自行压缩 |
| 正在后台解读或读取暂未成功 | 任务仍在运行，或读取环节遇到临时网络问题 | 查看原任务进度，取回同一任务结果，不重复生成 |
| 未收到任务编号 | 提交未得到可靠回执，结果与用量待核对 | 保留预算，不自动重发；先核查用量与原任务 |
| 结构、长度或输出结束状态未通过 | 模型输出未满足报告要求 | 保留原始内容与用量，核查提示信息；不会自动付费改写 |
| 解读里出现「图中未标注」 | 图中确实没有该信息 | 这是刻意的反幻觉约束，不是故障 |
| 解读与图不符 | 模型判读能力有限，尤其是等值线密集或非中文标注的图 | 在补充说明里指明图种、层次与关注点可显著改善 |
"""


def _render_failure_table():
    with st.expander("常见失败原因与处理", expanded=False):
        st.markdown(_FAILURE_TABLE)


def _record_usage(usage, call_id):
    """把一次调用的用量并入会话累计、写回服务端，并记下最近一次。

    必须在成功与失败两条路径上都调用：服务商对失败的调用同样计费。
    服务端写入失败只提示、不阻断——解读结果已经拿到，不该因为记账失败而丢弃。
    """
    from db import record_vision_usage

    last = merge_usage(None, usage)
    total = merge_usage(st.session_state.get("chart_reader_usage_total"), usage)
    st.session_state["chart_reader_usage_last"] = last
    st.session_state["chart_reader_usage_total"] = total
    pending = st.session_state.get("_pending_vision_usage", {})
    if not record_vision_usage(usage, call_id):
        pending[call_id] = usage
        st.caption("本次用量暂未结算，预算仍保留；重新打开此页会重试结算。")
    else:
        pending.pop(call_id, None)
    st.session_state["_pending_vision_usage"] = pending
    if not usage:
        st.caption("服务商未返回可靠用量，本次按预留预算计入每日配额。")
    return last, total


def _generate(cfg, images, note):
    """执行一次读图解析。失败即报错并保留原图，不产出任何替代文本。"""
    from modules.vision_service import JobStore, build_prompt, minimum_budget, output_budget
    if st.session_state.get("_pending_vision_usage"):
        st.error("原任务用量待结算，请先重新打开读图页完成结算。")
        return
    if cfg.get("api_format") == "responses_background":
        return _start_background_generation(cfg, images, note)
    if _vision_owner():
        try:
            if JobStore().waiting(_vision_owner()):
                st.error("请先取回原任务或完成结算。")
                return
        except (OSError, ValueError):
            st.error("暂时无法核对原任务，未请求模型。")
            return
    from db import begin_vision_call
    from modules.ai_narrative import build_report_meta, call_vision_llm

    now = time.time()
    last = float(st.session_state.get("chart_reader_last_gen", 0) or 0)
    if now - last < MIN_INTERVAL_SECONDS:
        st.warning("生成过于频繁，请 %d 秒后再试。"
                   % int(MIN_INTERVAL_SECONDS - (now - last)))
        return
    count = int(st.session_state.get("chart_reader_gen_count", 0) or 0)
    if count >= MAX_GENERATIONS_PER_SESSION:
        st.warning("本会话尝试次数已达上限（%d 次），请刷新页面后继续。"
                   % MAX_GENERATIONS_PER_SESSION)
        return

    # 服务端每日配额：先占后用，避免并发下多个标签同时穿透
    prompt = build_prompt(images, note) if cfg.get("profile") else build_chart_prompt(images, note)
    minimum = minimum_budget(images, cfg.get("profile"), prompt)
    data_urls = [image_to_data_url(item["data_bytes"], item["mime"]) for item in images]
    quota_state = begin_vision_call(minimum)
    _uid = (st.session_state.get("auth_user") or {}).get("id") or "anonymous"
    allowed, notice = quota_allows(quota_state, _uid)
    if notice:
        (st.warning if allowed else st.error)(notice)
    if not allowed:
        return
    # 安全修复（SEC-24）：预算要预留本次图片 prompt 的开销，否则实际总量会超配额。
    budget = output_budget(quota_state, minimum)
    if cfg.get("output_cap"):
        budget = min(budget, cfg["output_cap"])
    if budget <= 0:
        _record_usage({"total": 0, "_not_submitted": True}, quota_state["call_id"])
        st.warning("今日 token 剩余额度不足以再生成一次，"
                   "请次日再试或联系管理员调整配额。")
        return

    usage = {}
    st.session_state["chart_reader_last_gen"] = time.time()
    with st.spinner("正在读图解析，请等待完整结果…"):
        try:
            text = call_vision_llm(prompt, data_urls, cfg["api_key"],
                                   base_url=cfg["base_url"], model=cfg["model"],
                                   max_tokens=budget, usage_out=usage,
                                   stream=cfg.get("stream", False), read_timeout=cfg.get("read_timeout_seconds"))
        except Exception as exc:  # noqa: BLE001 - 任何失败都报错，不降级
            _record_usage(usage, quota_state["call_id"])
            st.session_state["chart_reader_gen_count"] = count + 1
            from modules.vision_transport import VisionError
            st.error(str(exc) if isinstance(exc, VisionError) else "未能取得完整的读图结果，请先核对用量。")
            spent = int(usage.get("completion") or 0)
            st.caption("本次尝试可能消耗服务商用量%s，实际费用以账单为准。"
                       "原图已保留，未自动重发。"
                       % ("（消耗 %s）" % format_usage(usage) if spent else ""))
            return

    _record_usage(usage, quota_state["call_id"])
    from modules.ai_report_model import decode_report, freeze_images, input_fingerprint
    frozen = freeze_images(images)
    st.session_state["chart_reader_text"] = text
    st.session_state["chart_reader_meta"] = build_report_meta(
        "上传气象图 %d 张（模型：%s）" % (len(images), cfg["model"]))
    # 固化当次图片：报告与图片的对应关系在此刻固定，导出不再依赖上传区现状
    st.session_state["chart_reader_report_images"] = frozen
    st.session_state["chart_reader_result"] = decode_report(text, frozen)
    if cfg.get("profile"):
        st.session_state["chart_reader_result_profile"] = cfg["profile"]
        result = st.session_state["chart_reader_result"]
        chars = len("".join("".join(s["body"].split()) for s in result["sections"])) if result["structured"] else None
        st.session_state["chart_reader_job_notice"] = ("本次结构校验未通过，保留原始解读与用量供核查。" if not result["structured"] else
            "本次正文超出800—2000字范围，保留原始解读与用量；未自动改写。" if not 800 <= chars <= 2000 else "")
    st.session_state["chart_reader_input_fingerprint"] = input_fingerprint(images, note)
    st.session_state.pop("chart_reader_selected_evidence", None)
    st.session_state["chart_reader_last_gen"] = time.time()
    st.session_state["chart_reader_gen_count"] = count + 1


def _vision_owner():
    return str((st.session_state.get("auth_user") or {}).get("id") or "")


def _settle_background_job(store, job):
    """Record usage once in this report; server settlement remains idempotent."""
    from db import record_vision_usage
    owner = _vision_owner()
    if job.get("settled"):
        return job
    if not job.get("usage_recorded"):
        _record_usage(job.get("usage") or {}, job["call_id"])
        job["usage_recorded"] = True
        job["settled"] = job["call_id"] not in st.session_state.get("_pending_vision_usage", {})
    else:
        job["settled"] = bool(record_vision_usage(job.get("usage") or {}, job["call_id"]))
        if job["settled"]:
            pending = st.session_state.get("_pending_vision_usage", {})
            pending.pop(job["call_id"], None)
            st.session_state["_pending_vision_usage"] = pending
    store.save(owner, job)
    return job


def _accept_background_result(store, job):
    from modules.ai_narrative import build_report_meta
    from modules.ai_report_model import decode_report, freeze_images
    job = _settle_background_job(store, job)
    text = job.get("text", "")
    if text:
        sources = job["sources"]
        frozen = st.session_state.get("chart_reader_job_images") or []
        if [i.get("sha256") for i in frozen] != [i["sha256"] for i in sources]:
            candidates = freeze_images([i for i in st.session_state.get("chart_reader_images", []) if i.get("ok")])
            frozen = candidates if [i["sha256"] for i in candidates] == [i["sha256"] for i in sources] else []
        st.session_state["chart_reader_text"] = text
        st.session_state["chart_reader_meta"] = build_report_meta(
            "上传气象图 %d 张（模型：%s · %s）" % (len(sources), job["model"], job["reasoning_effort"]))
        st.session_state["chart_reader_report_images"] = frozen
        st.session_state["chart_reader_result"] = decode_report(text, frozen or sources)
        st.session_state["chart_reader_input_fingerprint"] = job["fingerprint"]
        st.session_state["chart_reader_result_profile"] = job["profile"]
        st.session_state.pop("chart_reader_selected_evidence", None)
        notices = {"truncated": "本次输出被截断，已保留实际用量及原始内容；未自动重新生成。",
                   "response_failed": "后台任务未正常完成，保留已有内容与用量供核查；未自动重新生成。",
                   "invalid_structure": "本次结构校验未通过，保留原始解读供核查；未自动重新生成。",
                   "body_length_failed": "本次正文超出800—2000字范围，保留原始解读与用量；未自动改写。"}
        st.session_state["chart_reader_job_notice"] = notices.get(job.get("output_contract"), "")
        if not frozen:
            st.session_state["chart_reader_job_notice"] += " 原图仅保存在原会话内存中，请重新上传相同原图恢复图面核对。"
    else:
        reason = job.get("failure_notice") or "本次任务未返回可用正文。"
        st.session_state["chart_reader_job_notice"] = reason + "未自动重发，请核对用量。"
    job["acknowledged"] = True
    store.save(_vision_owner(), job)
    st.session_state.pop("chart_reader_job_id", None)
    st.session_state.pop("chart_reader_job_images", None)


def _start_background_generation(cfg, images, note):
    from db import begin_vision_call
    from modules.ai_report_model import freeze_images, input_fingerprint
    from modules.vision_service import JobStore, build_prompt, minimum_budget, output_budget, SubmissionNotStarted
    owner = _vision_owner()
    if not owner:
        st.error("请登录后再生成读图解析。")
        return
    store = JobStore()
    try:
        waiting = store.waiting(owner)
    except (OSError, ValueError):
        st.error("本地任务记录暂不可用，本次未发起模型请求。")
        return
    if waiting:
        if not waiting[0].get("acknowledged"):
            st.session_state["chart_reader_job_id"] = waiting[0]["call_id"]
        st.warning("已有待完成或待结算任务，请先取回原任务结果。")
        return
    now = time.time()
    last = float(st.session_state.get("chart_reader_last_gen", 0) or 0)
    count = int(st.session_state.get("chart_reader_gen_count", 0) or 0)
    if now - last < MIN_INTERVAL_SECONDS:
        st.warning("生成过于频繁，请稍后再试。")
        return
    if count >= MAX_GENERATIONS_PER_SESSION:
        st.warning("本会话尝试次数已达上限。")
        return
    prompt = build_prompt(images, note)
    minimum = minimum_budget(images, cfg["profile"], prompt)
    quota = begin_vision_call(minimum)
    allowed, notice = quota_allows(quota, owner)
    if not allowed:
        st.error(notice)
        return
    cap = output_budget(quota, minimum)
    if cap <= 0:
        _record_usage({"total": 0, "_not_submitted": True}, quota["call_id"])
        st.warning("今日剩余token额度不足以完成本次解读。")
        return
    st.session_state["chart_reader_job_notice"] = ""
    st.session_state["chart_reader_job_images"] = freeze_images(images)
    with st.spinner("正在提交读图任务…"):
        try:
            job = store.submit(owner, quota["call_id"], cfg, prompt, images, cap, input_fingerprint(images, note))
        except SubmissionNotStarted:
            _record_usage({"total": 0, "_not_submitted": True}, quota["call_id"])
            st.session_state.pop("chart_reader_job_images", None)
            st.error("暂时无法保存任务记录，本次未请求模型。")
            return
        except Exception:
            # A connection or checkpoint error may occur after acceptance. Never release blindly.
            st.session_state["chart_reader_gen_count"] = count + 1
            st.session_state["chart_reader_last_gen"] = now
            _record_usage({}, quota["call_id"])
            st.error("任务提交未能确认，本次未自动重发；请先核查原任务及用量。")
            return
    st.session_state["chart_reader_gen_count"] = count + 1
    st.session_state["chart_reader_last_gen"] = now
    st.session_state["chart_reader_job_id"] = job["call_id"]
    st.rerun()


@st.fragment(run_every="4s")
def _render_background_progress():
    from modules.ai_narrative import resolve_vision_config
    from modules.vision_service import JobStore, ACTIVE_STATES, can_stop_tracking
    call_id = st.session_state.get("chart_reader_job_id")
    if not call_id or not _vision_owner():
        return
    store = JobStore()
    try:
        job = store.load(_vision_owner(), call_id)
    except (OSError, ValueError):
        st.error("原任务记录暂不可读取，请稍后再查看；未重新生成。")
        return
    with st.container(border=True):
        st.markdown("#### 解读进度")
        st.caption(job["model"])
        manual = st.button("查看最新进度", key="chart_reader_poll_job", disabled=not job.get("response_id"))
        if job["status"] in ACTIVE_STATES and job.get("response_id") and (not can_stop_tracking(job) or manual):
            try:
                cfg = resolve_vision_config(profile=job["profile"], for_poll=True)
            except ValueError:
                cfg = None
            job = store.poll(_vision_owner(), call_id, cfg)
        if job["status"] not in ACTIVE_STATES:
            _accept_background_result(store, job)
            st.rerun()
        if job.get("response_id"):
            if not can_stop_tracking(job):
                st.info("模型正在解读，完成后自动显示结果。专业图和多图通常需要更长等待。")
            else:
                st.info("任务仍可在后台继续处理。点击“查看最新进度”取回结果，无需重新生成。")
            if job.get("last_error"):
                st.caption("读取暂未成功，原任务仍保留；后续只查看同一任务。")
        else:
            st.warning("尚未收到任务编号，是否完成和用量均待确认。原预算保留，不会自动重发。")
        if can_stop_tracking(job):
            confirmed = st.checkbox("我了解结束本地追踪无法取消服务商任务，工作台将无法再取回结果。"
                                    "未知用量按整笔预留预算计入原调用日。",
                                    key=f"chart_reader_end_confirm_{call_id}")
            if st.button("结束本地追踪", key="chart_reader_ack_unknown", disabled=not confirmed) and confirmed:
                try:
                    job = store.stop_tracking(_vision_owner(), call_id)
                except (ValueError, OSError):
                    st.error("原任务状态已更新或暂不可读取，请稍后再试。")
                    return
                _accept_background_result(store, job)
                st.rerun()


def render_chart_reader_tab():
    """Upload and review share one immutable result snapshot; no calls on layout changes."""
    from modules.ai_narrative import resolve_vision_config
    from modules.ai_report_model import decode_report, input_fingerprint
    from modules.ui.ai_result import render_ai_result
    from modules.ui.shell import page_heading
    from db import record_vision_usage, get_vision_quota

    pending = st.session_state.get("_pending_vision_usage", {})
    for call_id, usage in list(pending.items()):
        if record_vision_usage(usage, call_id):
            pending.pop(call_id, None)
    st.session_state["_pending_vision_usage"] = pending
    from modules.vision_service import PROFILES, JobStore, DEFAULT_PROFILE, build_prompt, minimum_budget
    selected_profile = st.session_state.get("chart_reader_model_profile", DEFAULT_PROFILE)
    if selected_profile not in PROFILES:
        selected_profile = DEFAULT_PROFILE
        st.session_state["chart_reader_model_profile"] = selected_profile
    try:
        cfg = resolve_vision_config(profile=selected_profile)
    except ValueError:
        cfg = None
    if _vision_owner() and not st.session_state.get("chart_reader_job_id"):
        try:
            waiting = JobStore().waiting(_vision_owner())
            for job in waiting:
                if job.get("acknowledged") and not job.get("settled"):
                    _settle_background_job(JobStore(), job)
            unread = [j for j in waiting if not j.get("acknowledged")]
            if unread:
                st.session_state["chart_reader_job_id"] = unread[0]["call_id"]
        except (OSError, ValueError):
            st.warning("任务记录暂不可读取；请检查本地任务目录后再生成。")
    has_result = bool(st.session_state.get("chart_reader_text"))
    if has_result:
        title, settings = st.columns([3, 1], vertical_alignment="center")
        with title:
            page_heading("AI 读图解析", "以原图为依据，突出核心结论、图面特征和判断边界。")
        input_panel = settings.popover("上传图片与解读设置", width="stretch")
    else:
        page_heading("AI 读图解析", "以原图为依据，突出核心结论、图面特征和判断边界。")
        input_panel = st.container(border=True)
    with input_panel:
        left, right = st.columns([1.15, 1])
        with left:
            st.markdown("#### 气象图像")
            version = st.session_state.get("chart_reader_upload_version", 0)
            uploads = st.file_uploader("上传气象图（最多 5 张，单图 1.5 MiB 以内）", type=ALLOWED_UPLOAD_TYPES,
                                      accept_multiple_files=True, max_upload_size=2, key=f"chart_input_upload_{version}")
            st.caption("单图实际限制 1.5 MiB，合计 7.5 MiB；上传器显示的 2 MB 为传输上限。")
            images = list(st.session_state.get("chart_reader_images") or [])
            upload_error = ""
            if uploads:
                if len(uploads) > MAX_IMAGES:
                    upload_error = f"最多上传 {MAX_IMAGES} 张，当前选了 {len(uploads)} 张，请精简后再生成。"
                    st.error(upload_error)
                else:
                    images = [process_image(item.getvalue(), item.name or "未命名") for item in uploads]
                    st.session_state["chart_reader_images"] = images
            ok_images = [item for item in images if item.get("ok")]
            if ok_images:
                names = [f"图 {i + 1} · {item['name']}" for i, item in enumerate(ok_images)]
                index = st.selectbox("预览原图", range(len(ok_images)), format_func=lambda i: names[i], key="chart_reader_input_preview")
                st.image(ok_images[index]["data_bytes"], caption=names[index], width="stretch")
            else:
                st.info("添加天气图、卫星云图、雷达回波或模式形势图。图例、单位和时间标注越清楚，越便于核查。")
            if images:
                with st.expander("图片处理详情"):
                    render_table([{"文件名": i["name"], "状态": "已就绪" if i["ok"] else i.get("error", "失败"),
                                   "原始 (KB)": i["orig_kb"], "提交 (KB)": i["new_kb"],
                                   "尺寸": f"{i['width']} × {i['height']}" if i.get("width") else "—"} for i in images],
                                 hide_index=True)
                if st.button("清空待解析图片", key="chart_reader_clear"):
                    st.session_state["chart_reader_images"] = []
                    st.session_state["chart_reader_upload_version"] = version + 1
                    st.rerun()
        with right:
            st.selectbox("解读模型", list(PROFILES), format_func=lambda key: PROFILES[key]["label"],
                         key="chart_reader_model_profile")
            st.caption("默认使用 DeepSeek Flash。选择 GPT-6.3 Astra 后可在后台解读并查看进度。")
            st.markdown("#### 解读关注点")
            if "chart_reader_note" not in st.session_state:
                st.session_state["chart_reader_note"] = st.session_state.get("chart_reader_note_saved", "")
            note = st.text_area("补充说明", placeholder="例如：500 hPa 形势图，请关注槽脊位置、数值标注与可能影响。",
                                max_chars=500, height=140, key="chart_reader_note", label_visibility="collapsed",
                                on_change=lambda: st.session_state.update(chart_reader_note_saved=st.session_state["chart_reader_note"]))
            total_error = check_total_size(images) or upload_error
            if total_error:
                st.error(total_error)
            count = int(st.session_state.get("chart_reader_gen_count", 0) or 0)
            remaining = max(0, MAX_GENERATIONS_PER_SESSION - count)
            quota_state = get_vision_quota() if cfg else None
            quota_line = format_daily_quota(quota_state)
            if quota_line:
                st.caption(quota_line + " · 每日北京时间 0 点重置")
            daily_blocked = daily_quota_exhausted(quota_state)
            too_small = False
            if ok_images and quota_state and not daily_blocked:
                minimum = minimum_budget(ok_images, selected_profile, build_prompt(ok_images, note))
                too_small = (quota_state.get("tokens_remaining") or 0) < minimum
                if too_small:
                    st.warning(f"本次至少需要 {minimum:,} token，当前额度不足。未请求模型，不扣次数。")
            if not cfg:
                st.info("读图服务尚未配置。可以准备图片，配置完成后再生成。")
                with st.expander("服务配置说明"):
                    st.markdown(_SETUP_HINT)
            if daily_blocked:
                st.warning("今日额度暂不可用；若存在待结算请求，请等待结算完成。")
            if cfg and not quota_state:
                st.warning("暂时无法核对配额，请稍后重试。")
            disabled = (not cfg or not quota_state or not ok_images or bool(total_error) or daily_blocked
                        or too_small or bool(pending) or remaining <= 0 or bool(st.session_state.get("chart_reader_job_id")))
            st.caption("点击生成后，图片及补充说明将发送至所选模型的服务商。")
            if st.button("生成读图解析", key="chart_reader_generate", type="primary", icon=":material/auto_awesome:",
                         disabled=disabled, width="stretch"):
                _generate(cfg, ok_images, note)
            with st.expander("额度与图片提交详情"):
                st.caption(f"本会话已尝试 {count}/{MAX_GENERATIONS_PER_SESSION} 次，剩余 {remaining} 次。就绪图片 {len(ok_images)} 张。")
                label = "图像 token 上限" if selected_profile == "deepseek" else "图像 token 粗估"
                st.caption(f"提交合计约 {sum(i['new_kb'] for i in ok_images)} KiB，{label} {estimate_image_tokens(ok_images, selected_profile):,}。")
                st.caption("失败调用也可能消耗服务商用量；以返回的实际用量和服务端结算为准。")
                total_usage = st.session_state.get("chart_reader_usage_total") or {}
                if total_usage:
                    st.caption("本会话累计 " + format_usage(total_usage))
                if pending:
                    st.caption("有待结算请求，预算仍保留；重新进入本页时会重试结算。")
            st.markdown("**完整解读结构**")
            st.caption("图像信息 · 图面要素 · 分布特征 · 数值与极值 · 趋势演变 · 风险与结论")
    if st.session_state.get("chart_reader_job_id"):
        _render_background_progress()
    if st.session_state.get("chart_reader_job_notice"):
        st.warning(st.session_state["chart_reader_job_notice"])
    text = st.session_state.get("chart_reader_text")
    meta = st.session_state.get("chart_reader_meta")
    if text and meta:
        # Empty legacy snapshots must not be rebound to a later upload.
        frozen = report_images_for_export(st.session_state.get("chart_reader_report_images"), [])
        model = st.session_state.get("chart_reader_result")
        if not model or model.get("raw_response") != text:
            model = decode_report(text, frozen)
        generated_fp = st.session_state.get("chart_reader_input_fingerprint")
        if generated_fp and generated_fp != input_fingerprint(ok_images, note):
            st.info("待解析图片或关注点已改变；下方保留上次生成结果及其原图，重新生成后更新。")
        result_profile = st.session_state.get("chart_reader_result_profile")
        if result_profile and result_profile != selected_profile:
            st.info("当前模型选择已改变；下方保留上次模型的结果，点击生成后才会更新。")
        render_ai_result(model, meta, frozen)
    _render_failure_table()
