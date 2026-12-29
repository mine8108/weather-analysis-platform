"""Authenticated chart interpretation and weather report decoding."""
import math
import secrets
import time
from datetime import datetime, timezone

from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.formparsers import MultiPartException, MultiPartParser
from starlette.responses import Response
from starlette.routing import Route

from api.core import download, json_response, secret
from modules import ai_report_model as reports, chart_core as charts, vision_service as service
from modules import vision_transport as transport
from modules.codec import decode_metar, decode_synop, observation_end


async def _payload(request):
    data = await request.json()
    if not isinstance(data, dict):
        raise HTTPException(400, "请求参数格式有误。")
    return data


def _config(profile, *, for_poll=False):
    try:
        return service.resolve_config(profile, secret_getter=secret, env_path=False, for_poll=for_poll)
    except ValueError:
        return None


def _rpc(client, name, params=None):
    """Provider and database error bodies must stay out of API responses."""
    if client is None:
        return None
    try:
        result = client.rpc(name, params or {}).execute().data
        if isinstance(result, list):
            result = result[0] if result else None
        return result if isinstance(result, dict) and result.get("ok") is True else None
    except Exception:
        return None


def _settle(session, call_id, usage):
    # The call ID comes from the server reservation, usage from the provider.
    # Unknown cost consumes the full reservation. Only a known zero releases it.
    params = {
        "p_call_id": call_id,
        "p_prompt": int(usage.get("prompt") or 0),
        "p_completion": int(usage.get("completion") or 0),
        "p_reasoning": int(usage.get("reasoning") or 0),
        "p_total": int(usage.get("total") or 0) if usage else None,
    }
    if usage.get("_not_submitted") is True:
        params["p_not_submitted"] = True
    return bool(_rpc(session.admin, "settle_vision_call", params))


def _sources(images):
    return [{k: item[k] for k in ("id", "sha256", "name", "width", "height", "mime")}
            for item in images]


def _matching_sources(images, sources):
    return [i["sha256"] for i in images] == [s["sha256"] for s in sources]


def _accept(session, job, images):
    """Freeze the result independently of future uploads; never send full job records."""
    state = session.state
    if state.get("vision_last_id") == job["call_id"]:
        return
    state["vision_last_id"] = job["call_id"]
    state["vision_usage"] = charts.merge_usage(state.get("vision_usage"), job.get("usage"))
    notices = []
    if not job.get("usage"):
        notices.append("服务商未返回可靠用量，本次按预留预算计入配额。")
    if job.get("text"):
        model = reports.decode_report(job["text"], job["sources"])
        if job["status"] == "incomplete":
            notices.append("输出已截断，请核对原始内容。")
        elif job["status"] != "completed":
            notices.append("任务未正常完成，仅保留已返回内容供核对。")
        elif model["structured"]:
            chars = sum(len("".join(i["body"].split())) for i in model["sections"])
            if not 800 <= chars <= 2000:
                notices.append("解读正文长度超出 800 至 2000 字范围，已保留原始输出。")
        state["vision_result"] = {
            "id": job["call_id"], "profile": job["profile"], "model": model,
            "meta": transport.build_report_meta(f'气象图 {len(job["sources"])} 张 · {job["model"]}'),
            "fingerprint": job["fingerprint"], "usage": job.get("usage"),
        }
        state["vision_frozen"] = images if _matching_sources(images, job["sources"]) else []
    else:
        notices.append(job.get("failure_notice") or "本次未取得可用正文。")
        notices.append("未自动重发。" + ("已保留上次结果。" if state.get("vision_result") else ""))
    state["vision_notice"] = " ".join(notices)


def _recover(session, *, poll=False, acknowledge=None):
    """Resume by owner. Polling only retrieves the original response or retries settlement."""
    if session.offline or not session.admin:
        return None
    state = session.state
    pending = state.get("vision_unpaid")
    if pending:
        if not _settle(session, *pending):
            return {"status": "settling"}
        state.pop("vision_unpaid", None)

    with service.owner_guard(session.uid):
        return _recover_jobs(session, poll=poll, acknowledge=acknowledge)


def _recover_jobs(session, *, poll, acknowledge):
    store = service.JobStore()
    state = session.state
    try:
        waiting = store.waiting(session.uid)
        if acknowledge is not None and (not waiting or acknowledge != waiting[0]["call_id"]
                                        or not service.can_stop_tracking(waiting[0])):
            raise HTTPException(409, "当前任务状态已更新，请重新核对。")
        for job in waiting:
            call_id = job["call_id"]
            if job["status"] in service.ACTIVE_STATES and not job.get("acknowledged"):
                if acknowledge == call_id:
                    job = store.stop_tracking(session.uid, call_id)
                elif poll and job.get("response_id"):
                    job = store.poll(session.uid, call_id, _config(job["profile"], for_poll=True))
                if job["status"] in service.ACTIVE_STATES:
                    can_stop = service.can_stop_tracking(job)
                    identified = bool(job.get("response_id"))
                    return {"status": "running" if identified else "unknown", "profile": job["profile"],
                            "retry": bool(job.get("last_error")), "automatic": not can_stop,
                            "canStop": can_stop, "id": call_id if can_stop else None}
            if not job.get("settled"):
                job["settled"] = _settle(session, call_id, job.get("usage") or {})
            if not job.get("acknowledged"):
                _accept(session, job, state.get("vision_images", []))
                job["acknowledged"] = True
            store.save(session.uid, job)
            if not job.get("settled"):
                return {"status": "settling"}
    except (OSError, ValueError, KeyError, TypeError):
        raise HTTPException(503, "暂时无法读取原任务，请稍后再试。未重新生成。") from None
    return None


def _status(session, poll=False, acknowledge=None):
    pending = _recover(session, poll=poll, acknowledge=acknowledge)
    state = session.state
    images = state.get("vision_images", [])
    profiles = {key: {"label": p["label"], "ready": bool(not session.offline and session.admin and _config(key))}
                for key, p in service.PROFILES.items()}
    quota = _rpc(session.client, "get_vision_quota") if not session.offline else None
    result = state.get("vision_result")
    if result and result["profile"] == state.get("vision_profile"):
        result = {**result, "unchanged": result["fingerprint"] == reports.input_fingerprint(
            images, state.get("vision_note", ""))}
    selected = state.get("vision_profile")
    return {
        "profiles": profiles, "profile": selected if selected in profiles else service.DEFAULT_PROFILE,
        "deepseekImageLimit": charts.DEEPSEEK_IMAGE_TOKEN_LIMIT, **service.budget_preview(images),
        "note": state.get("vision_note", ""), "pending": pending, "quota": quota,
        "key": state.setdefault("vision_key", secrets.token_hex(16)),
        "attempts": state.get("vision_attempts", 0), "maxAttempts": charts.MAX_GENERATIONS_PER_SESSION,
        "cooldown": max(0, math.ceil(state.get("vision_last", 0) + charts.MIN_INTERVAL_SECONDS - time.time())),
        "usage": state.get("vision_usage"), "notice": state.get("vision_notice", ""),
        "images": state.get("vision_meta", []), "estimate": charts.estimate_image_tokens(images),
        "result": result, "frozen": bool(state.get("vision_frozen")),
    }


async def status(request):
    return json_response(await run_in_threadpool(_status, request.state.session))


async def poll(request):
    data = await _payload(request)
    if data.get("ack") is not None and (not isinstance(data["ack"], str) or data.get("confirmStop") is not True):
        raise HTTPException(400, "请先确认结束本地追踪及用量处理方式。")
    return json_response(await run_in_threadpool(_status, request.state.session, True, data.get("ack")))


class _ImagesForm(MultiPartParser):
    # Keep image files in memory even above Starlette's default 1 MiB spill threshold.
    spool_max_size = 25 * 1024 * 1024


async def upload(request):
    session = request.state.session
    state = session.state
    pictures = []
    if request.query_params.get("review") == "1":
        data = await _payload(request)
        review = state.get("vision_review")
        if not review or data.get("key") != review[0]:
            raise HTTPException(409, "本次选图已失效，请重新选择。")
        state.pop("vision_review")
        if data.get("accept") is not True:
            return json_response({})
        pictures = review[1]
    else:
        state.pop("vision_review", None)
    if request.query_params.get("clear") != "1" and not pictures:
        if not request.headers.get("content-type", "").startswith("multipart/form-data"):
            raise HTTPException(400, "请使用图片上传控件添加文件。")
        parser = _ImagesForm(request.headers, request.stream(), max_files=charts.MAX_IMAGES, max_fields=0)
        rejected = []
        try:
            form = await parser.parse()
            try:
                if not form.getlist("images"):
                    raise HTTPException(400, "请先选择气象图片。")
                for file in form.getlist("images"):
                    name = "".join(c for c in (file.filename or "未命名") if c.isprintable())[:120]
                    data = await file.read(charts.MAX_RAW_BYTES + 1)
                    item = await run_in_threadpool(charts.prepare_image, data, name)
                    if item["ok"]:
                        pictures.append(item)
                    else:
                        rejected.append(f'{name} · {item["error"]}')
            finally:
                await form.close()
        except MultiPartException:
            raise HTTPException(400, "请使用图片上传控件，每次最多选择 5 张。") from None
        if not pictures:
            raise HTTPException(400, "\n".join(rejected))
        if rejected:
            # Keep the previous selection intact until this batch is confirmed.
            key = secrets.token_hex(16)
            state["vision_review"] = (key, pictures)
            return json_response({"reviewKey": key, "rejected": rejected, "count": len(pictures)})
    images = reports.freeze_images(pictures)
    state["vision_images"] = images
    state["vision_meta"] = [{**src, "orig_kb": item["orig_kb"], "new_kb": item["new_kb"]}
                            for src, item in zip(_sources(images), pictures)]
    state["vision_key"] = secrets.token_hex(16)
    prior = state.get("vision_result")
    if prior and not state.get("vision_frozen") and _matching_sources(images, prior["model"]["source_images"]):
        state["vision_frozen"] = images
    return json_response({"images": state["vision_meta"], "key": state["vision_key"],
                          **service.budget_preview(images),
                          "estimate": charts.estimate_image_tokens(images), "frozen": bool(state.get("vision_frozen"))})


async def image(request):
    args = request.path_params
    scope = {"draft": "vision_images", "result": "vision_frozen"}.get(args["scope"])
    images = request.state.session.state.get(scope, [])
    i = args["index"]
    if i >= len(images) or images[i]["sha256"] != args["digest"]:
        raise HTTPException(404, "该图像已更换或不可用。")
    return Response(images[i]["data_bytes"], media_type=images[i]["mime"],
                    headers={"Cache-Control": "private, no-store"})


def _generate(session, data):
    state = session.state
    images = state.get("vision_images", [])
    profile, note = data.get("profile"), data.get("note", "")
    if not isinstance(profile, str) or profile not in service.PROFILES or not isinstance(note, str) or len(note) > 500:
        raise HTTPException(400, "请选择读图模型，补充说明最多 500 字。")
    if not images or not state.get("vision_key") or state["vision_key"] != data.get("key"):
        raise HTTPException(409, "待解析图片或提交状态已改变，请刷新确认。")
    if session.offline or not session.client or not session.admin or not (cfg := _config(profile)):
        raise HTTPException(503, "读图服务尚未配置，未发起模型请求。")
    if _recover(session):
        raise HTTPException(409, "请先取回原任务或完成结算。")
    if time.time() - state.get("vision_last", 0) < charts.MIN_INTERVAL_SECONDS:
        raise HTTPException(429, "请在上次生成 60 秒后再试。")
    count = state.get("vision_attempts", 0)
    if count >= charts.MAX_GENERATIONS_PER_SESSION:
        raise HTTPException(429, "本次会话读图次数已用完。")
    prompt = service.build_prompt(images, note)
    minimum = service.minimum_budget(images, profile, prompt)
    quota = _rpc(session.client, "get_vision_quota")
    if not quota or type(quota.get("tokens_remaining")) is not int or type(quota.get("calls_remaining")) is not int:
        raise HTTPException(503, "暂时无法核对配额，未请求模型。")
    if quota["calls_remaining"] <= 0:
        raise HTTPException(429, "今日读图次数已用完，未请求模型。")
    if quota["tokens_remaining"] < minimum:
        raise HTTPException(429, f"本次至少需要 {minimum:,} token，当前可用 {quota['tokens_remaining']:,}。未请求模型，不扣次数。")
    fingerprint = reports.input_fingerprint(images, note)
    if cfg["api_format"] != "responses_background":
        urls = [charts.image_to_data_url(i["data_bytes"], i["mime"]) for i in images]
    # The read above is a preview. The database must check the same bound
    # again while holding this user's row lock, before consuming a call.
    reservation = _rpc(session.client, "begin_vision_call", {"p_min_tokens": minimum})
    allowed, message = charts.quota_allows(reservation)
    if not allowed:
        raise HTTPException(429 if reservation else 503, message)
    call_id = reservation["call_id"]
    cap = service.output_budget(reservation, minimum)

    def stop_before_submission(message):
        usage = {"total": 0, "_not_submitted": True}
        if not _settle(session, call_id, usage):
            state["vision_unpaid"] = (call_id, usage)
        state["vision_notice"] = message
        return _status(session)

    if cap <= 0:
        return stop_before_submission("预留预算不足以处理这些图片，本次未请求模型。")
    started = time.time()
    if cfg["api_format"] == "responses_background":
        try:
            service.JobStore().submit(session.uid, call_id, cfg, prompt, images, cap, fingerprint)
        except service.SubmissionNotStarted:
            return stop_before_submission("暂时无法保存任务记录，本次未请求模型。")
        except Exception:
            # A checkpoint can fail after acceptance. Never retry the paid POST.
            state["vision_notice"] = "提交结果待确认，保留预留预算，请核对原任务。"
    else:
        usage, text, failure = {}, "", ""
        try:
            text = transport.call_vision_llm(
                prompt, urls,
                cfg["api_key"], base_url=cfg["base_url"], model=cfg["model"],
                max_tokens=cap, usage_out=usage, stream=True, read_timeout=service.WAIT_SECONDS)
        except transport.VisionError as exc:
            failure = str(exc)
        except Exception:
            # No upstream error body or reasoning text is returned to the browser.
            failure = "未能取得完整的读图结果，请先核对用量。"
        if not _settle(session, call_id, usage):
            state["vision_unpaid"] = (call_id, usage)
        _accept(session, {"call_id": call_id, "status": "completed" if text else "failed",
                          "text": text, "usage": usage, "failure_notice": failure,
                          "profile": profile, "model": cfg["model"],
                          "fingerprint": fingerprint, "sources": _sources(images)}, images)
    state.update(vision_key=secrets.token_hex(16), vision_profile=profile, vision_note=note,
                 vision_last=started, vision_attempts=count + 1)
    return _status(session)


async def generate(request):
    return json_response(await run_in_threadpool(_generate, request.state.session, await _payload(request)))


async def export(request):
    data = await _payload(request)
    state = request.state.session.state
    result = state.get("vision_result")
    if not result or data.get("id") != result["id"]:
        raise HTTPException(409, "解读结果已更新，请重新打开读图页。")
    model, meta = result["model"], result["meta"]
    if data.get("format") == "docx":
        content = await run_in_threadpool(transport._build_docx, reports.report_sections(model),
                                          meta, state.get("vision_frozen"))
        return download(content, "气象读图解析报告.docx",
                        "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
    if data.get("format") == "md":
        return download(reports.report_markdown(model, meta).encode(), "气象读图解析报告.md", "text/markdown")
    if data.get("format") == "txt":
        return download(model["raw_response"].encode(), "读图模型原始输出.txt", "text/plain")
    raise HTTPException(400, "请选择有效的导出格式。")


def _decode(data):
    kind, raw = data.get("type"), data.get("raw", "")
    if kind not in ("METAR", "SYNOP") or not isinstance(raw, str) or not raw.strip() or len(raw) > 4096:
        raise HTTPException(400, "请选择报文类型并输入一条不超过 4096 字的报文。")
    body = raw.strip().rstrip("=").strip().upper()
    if "=" in body or any(len(group) > 100 for group in body.split()):
        raise HTTPException(400, "请检查报文词组，每次仅解码一条报文。")
    source = {}
    decoder = decode_synop if kind == "SYNOP" else decode_metar
    reference = datetime.now(timezone.utc)
    values, errors = decoder(body, reference_time=reference, provenance=source)
    valid = {k: v for k, v in values.items() if v is not None and v != "UNKNOWN"
             and (not isinstance(v, float) or math.isfinite(v))}
    used = {source[k]["index"] for k in valid if k in source}
    tokens = body.split()
    boundary = observation_end(tokens, kind)
    # NOSIG 保留在核对列表，单独列出其余趋势、备注和地区扩展段。
    if tokens[boundary:] == ["NOSIG"]:
        boundary = len(tokens)
    other = [{"index": i + 1, "token": token} for i, token in enumerate(tokens[:boundary])
             if i not in used and token not in {"METAR", "SPECI", "AAXX", "BBXX"}]
    can_add = not errors and "station_id" in valid and "timestamp" in valid and len(valid) > 2
    return {"id": secrets.token_hex(16), "type": kind, "raw": raw, "reference": reference.isoformat(),
            "values": valid, "sources": source, "unparsed": other, "errors": errors,
            "extension": " ".join(tokens[boundary:]), "canAdd": can_add, "added": False}


def _has_report_key(previous, values):
    """Compare with the active frame, never with a stale flag from a previous import."""
    if previous is None or previous.empty or not {"station_id", "timestamp"} <= set(previous):
        return False
    from modules.nwp.time_window import beijing_time
    from modules.observation_validity import pressure_level_mask
    stamp = beijing_time(values["timestamp"])
    matches = previous.station_id.eq(values["station_id"]) & previous.timestamp.eq(stamp)
    return bool((matches & ~pressure_level_mask(previous)).any())


def _codec_view(session):
    result = session.state.get("codec")
    if not result:
        return None
    view = dict(result)
    added_revision = view.pop("_added_revision", None)
    view["added"] = added_revision == session.revision and session.df is not None
    view["duplicate"] = bool(not view["added"] and view["canAdd"]
                             and _has_report_key(session.df, view["values"]))
    return view


async def codec(request):
    session = request.state.session
    if request.method == "POST":
        session.state["codec"] = _decode(await _payload(request))
    return json_response({"result": await run_in_threadpool(_codec_view, session)})


def _append(session, data):
    import pandas as pd
    from modules.dataset import canonicalize, inherit_time_basis
    from modules.observation_io import _check_shape
    result = session.state.get("codec")
    if "expectedRevision" in data and (type(data["expectedRevision"]) is not int
                                       or data["expectedRevision"] != session.revision):
        raise HTTPException(409, "当前数据已经变更，请重新核对后追加。")
    if not result or result["id"] != data.get("id") or not result["canAdd"]:
        raise HTTPException(409, "请先核对站点、报文时间与观测值，再追加数据。")
    item = canonicalize(pd.DataFrame([result["values"]]))
    previous = session.df
    if previous is not None and not previous.empty:
        if not {"station_id", "timestamp"} <= set(previous):
            raise HTTPException(409, "当前数据缺少站点或时间列，无法核对重复记录。")
        if _has_report_key(previous, result["values"]):
            raise HTTPException(409, "当前数据中已有同一站点、同一时刻的记录。")
        item = pd.concat([previous, item], ignore_index=True)
        try:
            _check_shape(item)
        except ValueError:
            raise HTTPException(409, "追加后将超过数据行数、列数或单元格上限。") from None
        item = item.sort_values("timestamp", kind="stable", ignore_index=True)
        inherit_time_basis(item, previous)
    session.adopt(item, (session.source or result["type"]) if previous is not None else result["type"])
    result["_added_revision"] = session.revision
    return {"rows": len(item), "added": True}


async def append(request):
    return json_response(await run_in_threadpool(_append, request.state.session, await _payload(request)))


routes = [
    Route("/api/vision/status", status, methods=["POST"]),
    Route("/api/vision/upload", upload, methods=["POST"]),
    Route("/api/vision/image/{scope}/{digest}/{index:int}", image),
    Route("/api/vision/generate", generate, methods=["POST"]),
    Route("/api/vision/poll", poll, methods=["POST"]),
    Route("/api/vision/export", export, methods=["POST"]),
    Route("/api/codec", codec),
    Route("/api/codec/decode", codec, methods=["POST"]),
    Route("/api/codec/append", append, methods=["POST"]),
]
