"""Account, invite, cloud storage and operational controls. No credentials reach JS."""
from __future__ import annotations

from collections import defaultdict, deque
from datetime import datetime, timezone
import hashlib
import logging
import secrets
import time
from uuid import UUID

from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.routing import Route

from api.core import Session, json_response, secret
from modules import dataset
from modules.supabase_backend import selfcheck_problems

log = logging.getLogger(__name__)
_attempts = defaultdict(deque)


def throttle(request, action, limit, seconds):
    now = time.monotonic()
    # Only the server supplies the peer address. Never trust arbitrary proxy headers.
    host = request.client.host if request.client else ""
    key = (action, host)
    if len(_attempts) > 2048:
        for old in list(_attempts):
            if not _attempts[old] or _attempts[old][-1] < now - 300:
                del _attempts[old]
        if len(_attempts) > 2048 and key not in _attempts:
            raise HTTPException(429, "服务繁忙，请稍后重试。")
    queue = _attempts[key]
    while queue and now - queue[0] >= seconds:
        queue.popleft()
    if len(queue) >= limit:
        raise HTTPException(429, "操作过于频繁，请稍后重试。")
    queue.append(now)


def _client(admin=False):
    from supabase import ClientOptions, create_client
    key = secret("SUPABASE_SERVICE_ROLE_KEY" if admin else "SUPABASE_ANON_KEY")
    url = str(secret("SUPABASE_URL", "")).strip()
    if not key or not url.startswith("https://"):
        raise HTTPException(503, "服务端尚未配置云端连接。")
    return create_client(url, key, options=ClientOptions(
        persist_session=False, auto_refresh_token=False, postgrest_client_timeout=15))


def _digest(code):
    return hashlib.sha256(code.strip().upper().encode()).hexdigest()


def _register(admin, credentials, code):
    if not code or not admin:
        raise HTTPException(400, "注册需要有效邀请码和已配置的管理服务。")
    params = {"p_code": _digest(code)}
    if admin.rpc("claim_invite_code", params).execute().data is not True:
        raise HTTPException(400, "邀请码无效、已使用或正在处理中。")
    try:
        user = admin.auth.admin.create_user({**credentials, "email_confirm": True}).user
        if not user or not user.id:
            raise ValueError()
    except Exception:
        # A timeout can leave the result uncertain. Keep the claim until its 15-minute expiry.
        raise HTTPException(400, "未能确认建号结果，请稍后重试或联系管理员。") from None
    try:
        consumed = admin.rpc("consume_invite_code", {**params, "p_user_id": str(user.id)}).execute().data
    except Exception:
        consumed = False
    if consumed is not True:
        try:
            admin.auth.admin.delete_user(str(user.id))
            admin.rpc("release_invite_code", params).execute()
        except Exception:
            log.error("注册回滚待核查 uid=%s", user.id)
            raise HTTPException(503, "账号状态待核实，请联系管理员。") from None
        raise HTTPException(400, "邀请码核销失败，未完成注册。")


def _remember_version(session, row):
    # Appending rows replaces the in-memory frame and clears dataset_id. Keep
    # the revision seen at load/save, independent of both that ID and list reads.
    session.state.setdefault("cloud_base_version", {})[row["id"]] = row["revision"]
    session.state["dataset_id"] = row["id"]


def _load(session, row, *, previous=False):
    from modules.observation_io import _check_shape
    prefix = "previous_" if previous else ""
    if previous and row.get("previous_csv_text") is None:
        raise HTTPException(404, "这份数据还没有上一版。")
    if type(row.get("revision")) is not int or row["revision"] < 1:
        raise HTTPException(503, "云端数据版本不可用，请联系管理员核查数据库升级。")
    try:
        item = dataset.from_text(row[prefix + "csv_text"], source=row[prefix + "name"])
        _check_shape(item.df)
    except dataset.ColumnConflict as exc:
        raise HTTPException(422, str(exc)) from None
    except (ValueError, TypeError, KeyError):
        raise HTTPException(422, "请检查云端文件的格式、版本和数据规模。") from None
    session.adopt(item.df, item.source)
    _remember_version(session, row)
    if previous:
        session.state["obs_method"] = (item.source, "已载入云端上一版，仅替换当前工作区。")


def _login(body):
    email, pw = body.get("email"), body.get("password")
    if not (isinstance(email, str) and "@" in email and len(email) <= 254
            and isinstance(pw, str) and 8 <= len(pw) <= 512):
        raise HTTPException(400, "请检查邮箱，密码至少需要 8 位。")
    credentials = {"email": email.strip(), "password": pw}
    client = _client()
    admin = _client(True) if secret("SUPABASE_SERVICE_ROLE_KEY") else None
    if body.get("register") is True:
        _register(admin, credentials, str(body.get("code", ""))[:128])
    try:
        user = client.auth.sign_in_with_password(credentials).user
        if not user or not user.id:
            raise ValueError()
    except Exception:
        raise HTTPException(401, "登录失败，请检查邮箱、密码和网络连接。") from None
    session = Session(str(user.id), user.email, client, admin, checked=time.monotonic())
    session.state["metadata"] = dict(user.user_metadata or {})
    try:
        rows = (client.table("datasets").select("id,name,csv_text,revision").eq("user_id", session.uid)
                .order("updated_at", desc=True).limit(1).execute().data)
        if rows:
            _load(session, rows[0])
    except Exception:
        log.warning("登录后未能加载最近的数据集")
    return session


def validate(session, sensitive=False):
    if not session.client:
        return
    try:
        if not session.client.auth.get_session():
            raise HTTPException(401, "登录已过期，请重新登录。")
        if sensitive or time.monotonic() - session.checked > 60:
            current = session.client.auth.get_user()
            if not current or str(current.user.id) != session.uid:
                raise HTTPException(401, "账号状态已变更，请重新登录。")
            session.checked = time.monotonic()
    except HTTPException:
        raise
    except Exception as exc:
        if str(getattr(exc, "status", "")) in {"400", "401", "403", "404"}:
            raise HTTPException(401, "登录已过期，请重新登录。") from None
        raise HTTPException(503, "登录状态暂时无法核验，请稍后重试。") from None


async def body_of(request):
    value = await request.json()
    if not isinstance(value, dict):
        raise HTTPException(400, "参数格式错误。")
    return value


def diagnostics_enabled():
    return str(secret("DEBUG_MODE", "")).lower() in {"1", "true"}


async def account(request):
    path = request.url.path
    s = request.state.session
    if path == "/api/login":
        throttle(request, "login", 15, 60)
        s = await run_in_threadpool(_login, await body_of(request))
        request.state.replace = s
    elif path == "/api/logout":
        request.state.replace = None
        if s.client:
            try:
                await run_in_threadpool(s.client.auth.sign_out, {"scope": "local"})
            except Exception:
                log.warning("服务端退出请求失败，已清除本站会话")
        s = Session()
    elif path == "/api/offline":
        if not request.state.local_preview:
            raise HTTPException(403, "本地离线入口未开启。")
        s = Session("local-" + secrets.token_hex(12), "本地离线", offline=True)
        request.state.replace = s
    elif path == "/api/theme":
        theme = (await body_of(request)).get("theme")
        if theme not in ("light", "dark"):
            raise HTTPException(400, "无效主题。")
        if s.client:
            await run_in_threadpool(s.client.auth.update_user, {"data": {"theme": theme}})
        s.state.setdefault("metadata", {})["theme"] = theme
    elif path == "/api/diagnostics":
        if not diagnostics_enabled():
            raise HTTPException(403, "服务端尚未开启诊断。")
        s.state["diagnostics"] = (await body_of(request)).get("enabled") is True
    elif path == "/api/reset":
        tab = (await body_of(request)).get("tab")
        prefixes = {"import": ("obs_", "dataset_id", "cloud_base_version"), "charts": ("_analysis", "_warn", "charts_"),
                    "forecast": ("fc_", "_forecast_", "nwp_", "gfs_cache", "aq_cache", "life_indices"),
                    "vision": ("vision_",), "export": ("report_", "_report", "obs_preview"), "codec": ("codec",)}
        if tab not in prefixes:
            raise HTTPException(400, "无效模块。")
        for k in list(s.state):
            if k.startswith(prefixes[tab]) and k not in {"vision_unpaid", "vision_attempts", "vision_last", "vision_usage"}:
                del s.state[k]
        if tab in ("forecast", "charts"):
            s.state.pop("obs_preview", None)
        if tab == "import":
            s.df, s.source = None, ""
            for key in ("history", "_analysis_result", "_warn_fp", "report_data", "_report_fp"):
                s.state.pop(key, None)
            s.revision += 1
    return json_response({**s.summary(), "previewEnabled": request.state.local_preview,
                          "diagnosticsAvailable": bool(s.uid and diagnostics_enabled()),
                          "diagnostics": bool(s.state.get("diagnostics")),
                          "configured": bool(secret("SUPABASE_URL") and secret("SUPABASE_ANON_KEY")),
                          "adminAvailable": bool(secret("ADMIN_PASSWORD") and secret("SUPABASE_SERVICE_ROLE_KEY"))})


def _id(value):
    try:
        return str(UUID(str(value)))
    except ValueError:
        raise HTTPException(400, "标识错误。") from None


_CONFLICT = "云端版本已变更，未覆盖或删除。请先另存当前工作区，再打开最新版本核对。"
_SAVE_ERRORS = {
    "版本冲突": _CONFLICT,
    "数据集不存在或无权修改": "这份数据已不可用，请另存当前工作区。",
    "配额不足": "存储空间不足。覆盖会同时保留上一版，请先下载备份并核对可用空间。",
    "数据集数量已达上限": "云端最多保存 200 份数据集，请先下载备份并整理已保存的数据。",
}


def _cloud(s, action, body):
    if not s.client:
        raise HTTPException(503, "本地离线模式不连接云数据库。")
    sb = s.client
    bases = s.state.get("cloud_base_version", {})
    if action == "cloud":
        items = (sb.table("datasets").select("id,name,updated_at,revision,previous_name")
                 .eq("user_id", s.uid).order("updated_at", desc=True).execute().data)
        return {"items": [dict(row, conflict=bases.get(row["id"], row["revision"]) != row["revision"])
                          for row in items],
                "selected": s.state.get("dataset_id"), "workspaceRevision": s.revision,
                "used": sb.rpc("get_storage_usage", {"p_user_id": s.uid}).execute().data,
                "quota": sb.rpc("get_storage_quota", {"p_user_id": s.uid}).execute().data}

    # Standalone browser tabs can share a session. Reject a write if another tab
    # has changed the workspace since the user saw the confirmation.
    if type(body.get("workspaceRevision")) is not int or body["workspaceRevision"] != s.revision:
        raise HTTPException(409, "工作区已变更或页面已过期，操作已取消。请重新查看当前数据。")
    row_id = None if action == "save" and body.get("id") is None else _id(body.get("id"))
    revision = body.get("revision")
    if row_id is not None:
        if type(revision) is not int or not 1 <= revision <= 2**53 - 1:
            raise HTTPException(409, "未指定有效的云端版本，请刷新数据集列表。")
        if action != "load" and bases.get(row_id, revision) != revision:
            raise HTTPException(409, _CONFLICT)
    if action == "save":
        name = str(body.get("name") or "").strip()
        if s.df is None or not 1 <= len(name) <= 200:
            raise HTTPException(400, "请选择数据并填写名称。")
        result = sb.rpc("save_dataset", {"p_name": name, "p_csv": dataset.to_text(s.df),
                                        "p_dataset_id": row_id,
                                        "p_expected_revision": revision if row_id else None}).execute().data
        if not isinstance(result, dict) or result.get("ok") is not True:
            code = result.get("error") if isinstance(result, dict) else None
            raise HTTPException(409, _SAVE_ERRORS.get(code, "未能保存，请核对配额和云端版本。"))
        _remember_version(s, result)
        return {"ok": True, "id": result["id"], "revision": result["revision"]}
    elif action == "load":
        previous = body.get("previous") is True
        fields = "id,revision,previous_name,previous_csv_text" if previous else "id,revision,name,csv_text"
        rows = (sb.table("datasets").select(fields).eq("user_id", s.uid)
                .eq("id", row_id).eq("revision", revision).limit(1).execute().data)
        if not rows:
            raise HTTPException(409, "云端版本已更新或删除，请刷新列表后重新选择。")
        _load(s, rows[0], previous=previous)
    elif action == "delete":
        result = (sb.table("datasets").delete().eq("user_id", s.uid).eq("id", row_id)
                  .eq("revision", revision).select("id").execute())
        if not result.data:
            raise HTTPException(409, "云端版本已更新或删除，本次未删除。请刷新列表后核对。")
        bases.pop(row_id, None)
        if row_id == s.state.get("dataset_id"):
            s.state.pop("dataset_id", None)
    else:
        raise HTTPException(404, "未知的数据集操作。")
    return {"ok": True}


async def cloud(request):
    action = request.url.path.split("/")[-1]
    body = await body_of(request) if request.method == "POST" else {}
    try:
        return json_response(await run_in_threadpool(_cloud, request.state.session, action, body))
    except Exception as exc:
        if getattr(exc, "code", None) in {"42703", "42883", "PGRST202", "PGRST204"}:
            raise HTTPException(503, "云端版本服务尚未就绪，请先下载备份并联系管理员核对数据库升级。") from None
        raise


LIMITS = {"storage_quota_bytes": 102400 * 1048576, "vision_calls_per_day": 200,
          "vision_tokens_per_day": 100000000, "outbound_calls_per_day": 100000}


def _admin(s, action, body):
    now = time.monotonic()
    if action == "unlock":
        pwd = str(secret("ADMIN_PASSWORD", ""))
        if not pwd or not secrets.compare_digest(str(body.get("password", "")).encode(), pwd.encode()):
            raise HTTPException(403, "管理密码错误或未配置。")
        s.admin = s.admin or _client(True)
    elif s.unlocked_until <= now or not s.admin:
        raise HTTPException(403, "请重新解锁管理面板。")
    sb = s.admin
    report = sb.rpc("security_selfcheck").execute().data
    if selfcheck_problems(report):
        s.unlocked_until = 0
        raise HTTPException(503, "数据库权限自检未通过，已停止管理操作。")
    if action == "unlock":
        s.unlocked_until = 0
    if action in ("unlock", "users"):
        users = []
        for page in range(1, 101):
            batch = sb.auth.admin.list_users(page=page, per_page=100)
            users.extend({"id": str(u.id), "email": u.email} for u in batch)
            if len(batch) < 100:
                break
        if action == "unlock":
            s.unlocked_until = time.monotonic() + 600
        return {"version": report.get("schema_version"), "users": users,
                "seconds": max(0, int(s.unlocked_until - time.monotonic()))}

    target, detail, result = None, {}, {}
    if action == "generate":
        count = body.get("count")
        if type(count) is not int or not 1 <= count <= 50:
            raise HTTPException(400, "邀请码数量应为 1 至 50。")
        codes = [secrets.token_hex(16).upper() for _ in range(count)]
        sb.table("invite_codes").insert([{"code": _digest(c)} for c in codes]).execute()
        detail, result = {"count": count}, {"codes": codes}
    elif action == "revoke":
        sb.table("invite_codes").update({"revoked_at": datetime.now(timezone.utc).isoformat()}).is_(
            "used_by", "null").is_("revoked_at", "null").execute()
    elif action in ("usage", "quota"):
        target = _id(body.get("id"))
        if action == "usage":
            from zoneinfo import ZoneInfo
            today = datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
            profile = sb.table("profiles").select(",".join(LIMITS)).eq("user_id", target).execute().data
            if not profile:
                raise HTTPException(404, "请先检查用户档案。")
            rows = sb.table("vision_usage").select("calls,total_tokens,reserved_tokens").eq(
                "user_id", target).eq("day", today).execute().data
            return {"profile": profile[0], "vision": rows[0] if rows else {},
                    "used": sb.rpc("get_storage_usage", {"p_user_id": target}).execute().data}
        detail = body.get("limits")
        if not isinstance(detail, dict) or not detail or any(
            k not in LIMITS or type(v) is not int or not 0 <= v <= LIMITS[k] for k,v in detail.items()
        ):
            raise HTTPException(400, "配额超出可调整范围。")
        if not sb.table("profiles").update(detail).eq("user_id", target).execute().data:
            raise HTTPException(404, "用户档案不存在。")
    else:
        raise HTTPException(404)
    try:
        sb.table("admin_audit_log").insert({"action": "admin." + action, "target_user": target,
            "detail": {**detail, "actor": s.uid or "admin_console", "sid": s.state["audit_id"]}}).execute()
    except Exception:
        log.error("管理员操作已执行但审计写入失败 action=%s", action)
        result["warning"] = "操作已执行，审计日志写入失败，请核查。"
    return {**result, "ok": True}


async def admin(request):
    action = request.path_params["action"]
    s = request.state.session
    if s.offline:
        raise HTTPException(403, "请退出离线模式后再操作。")
    if action == "lock":
        s.unlocked_until = 0
        if not s.uid:
            request.state.replace = None
        return json_response({"ok": True})
    if action == "unlock":
        throttle(request, "admin", 5, 300)
        s.state["audit_id"] = secrets.token_hex(12)
    value = await run_in_threadpool(_admin, s, action, await body_of(request))
    if action == "unlock":
        request.state.replace = s
    return json_response(value)


routes = [Route("/api/session", account), Route("/api/cloud", cloud),
          Route("/api/admin/{action}", admin, methods=["POST"])]
routes.extend(Route("/api/" + name, account, methods=["POST"])
              for name in ("login", "logout", "offline", "theme", "diagnostics", "reset"))
routes.extend(Route("/api/cloud/" + name, cloud, methods=["POST"]) for name in ("save", "load", "delete"))
