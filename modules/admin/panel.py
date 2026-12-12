"""管理员面板：邀请码、用户列表、配额调整与安全自检。

从 auth.py 拆出（批次 4）。依赖 auth 的客户端工厂与邀请码摘要函数，
因此只能在登录会话建立之后惰性导入。
"""

import secrets
import time
from datetime import datetime, timedelta, timezone

import streamlit as st

import auth
from auth import _hash_invite_code, _schema_error_msg, get_supabase_admin
from modules.supabase_backend import selfcheck_problems
from utils import safe_error_text

_LOG = auth._LOG


_ADMIN_MAX_ATTEMPTS = 5          # 单个会话连续失败 5 次后进入退避
_ADMIN_LOCK_SECONDS = 300        # 单会话退避 5 分钟
_ADMIN_GLOBAL_WINDOW = 60        # 全局滑动窗口（秒）
_ADMIN_GLOBAL_MAX = 20           # 全局窗口内最多失败次数
_ADMIN_SESSION_SECONDS = 600     # 解锁后 10 分钟自动失效

# 读图配额默认值（与 sql/schema.sql 第 9 节保持一致；tests/test_vision_quota.py 锁定）。
# 仅供核对新用户默认值，编辑时始终读取该用户实际配额。
_DEFAULT_VISION_CALLS = 10
_DEFAULT_VISION_TOKENS = 80000

# 安全修复（SEC-11）：失败计数按会话隔离（key 为服务端生成的随机 sid），
# 全局只做滑动窗口限速。旧实现用进程级硬锁，匿名者每 5 分钟失败 5 次
# 就能让管理员长期无法解锁。
_ADMIN_FAILS = {}
_ADMIN_GLOBAL_FAILS = []


def _admin_sid() -> str:
    """每会话一个服务端随机标识；客户端无法伪造或跨会话复用。"""
    sid = st.session_state.get("_admin_sid")
    if not sid:
        sid = secrets.token_hex(16)
        st.session_state["_admin_sid"] = sid
    return sid


def _try_admin_unlock(admin_pw: str, pw: str) -> None:
    """校验管理员密码：常量时间比较 + 单会话退避 + 全局滑动窗口限速。"""
    now = time.time()
    sid = _admin_sid()

    # 全局窗口只限速，不锁死所有来源
    global _ADMIN_GLOBAL_FAILS
    _ADMIN_GLOBAL_FAILS = [
        t for t in _ADMIN_GLOBAL_FAILS if now - t < _ADMIN_GLOBAL_WINDOW
    ]
    if len(_ADMIN_GLOBAL_FAILS) >= _ADMIN_GLOBAL_MAX:
        st.error("尝试过于频繁，请稍后再试。")
        return

    fails = [t for t in _ADMIN_FAILS.get(sid, [])
             if now - t < _ADMIN_LOCK_SECONDS]
    _ADMIN_FAILS[sid] = fails
    if len(fails) >= _ADMIN_MAX_ATTEMPTS:
        wait = int(_ADMIN_LOCK_SECONDS - (now - fails[0]))
        st.error(f"尝试次数过多，请 {max(wait, 1)} 秒后再试。")
        return

    if pw and secrets.compare_digest(pw.encode("utf-8"), admin_pw.encode("utf-8")):
        _ADMIN_FAILS.pop(sid, None)
        st.session_state["admin_unlocked"] = True
        st.session_state["admin_unlock_time"] = now
        st.rerun()
        return

    fails.append(now)
    _ADMIN_GLOBAL_FAILS.append(now)
    remaining = _ADMIN_MAX_ATTEMPTS - len(fails)
    if remaining <= 0:
        st.error(
            f"密码错误次数过多，本会话已锁定 {_ADMIN_LOCK_SECONDS // 60} 分钟。"
        )
    else:
        st.error(f"密码错误。剩余尝试 {remaining} 次。")


def _admin_unlock_expired() -> bool:
    """解锁超过 _ADMIN_SESSION_SECONDS 后自动失效。"""
    t = st.session_state.get("admin_unlock_time", 0)
    return bool(t) and (time.time() - t) > _ADMIN_SESSION_SECONDS


def render_admin_panel():
    """折叠式管理员入口：生成邀请码、列出用户、设置配额、查看用量。"""
    # 安全修复（SEC-26）：与 auth._secrets_get 一致，缺 secrets 文件时返回空串，
    # 不再让登录页因 StreamlitSecretNotFoundError 整页崩溃。
    admin_pw = auth._secrets_get("ADMIN_PASSWORD")

    with st.expander("🔧 管理员入口", expanded=False):
        if not admin_pw:
            st.warning(
                "未配置 ADMIN_PASSWORD，管理员功能不可用。"
                "请在 Secrets 中添加 ADMIN_PASSWORD。"
            )
            return

        if not st.session_state.get("admin_unlocked"):
            pw = st.text_input("管理员密码", type="password", key="admin_pw")
            if st.button("解锁", key="admin_unlock_btn"):
                _try_admin_unlock(admin_pw, pw)
            return

        # 安全修复（P-05）：解锁超时自动失效
        if _admin_unlock_expired():
            st.session_state["admin_unlocked"] = False
            st.warning("管理员会话已超时，请重新解锁。")
            return

        sb_admin = get_supabase_admin()
        if sb_admin is None:
            st.warning("未配置 SUPABASE_SERVICE_ROLE_KEY，无法执行管理操作。")
            return

        st.success("已解锁。以下操作仅管理员可见。")

        # --- schema 健康检查 ---
        missing = _missing_tables(sb_admin,
                                  ["invite_codes", "profiles", "datasets",
                                   "gfs_cache", "vision_usage"])
        if missing:
            st.error(
                f"⚠️ 数据库表未创建：{', '.join(missing)}\n\n"
                "请前往 **Supabase 控制台 → SQL Editor**，"
                "粘贴并运行 `sql/schema.sql` 中的全部内容，然后刷新本页面。"
            )
            return

        # --- 安全自检（S1）---
        # 表存在不等于安全边界成立：RLS 可能被关、函数执行权可能被重新授给
        # anon、写权限可能被加回来。自检不通过就停止管理操作，避免在边界已破
        # 的情况下继续改配额或生成邀请码。
        report = _run_security_selfcheck(sb_admin)
        if report is None:
            st.error(
                "⚠️ 无法执行数据库安全自检，已停止管理操作。若刚升级代码，"
                "请先重跑 `sql/schema.sql`，然后刷新本页面。"
            )
            return
        problems = selfcheck_problems(report)
        if problems:
            st.error(
                "⚠️ 数据库安全自检未通过，已停止管理操作：\n\n- "
                + "\n- ".join(problems)
                + "\n\n请重跑 `sql/schema.sql` 或到 Supabase 控制台核对策略。"
            )
            return
        _schema_ver = report.get("schema_version")
        st.caption(
            "✅ 数据库安全自检通过（RLS、函数执行权、写权限）。"
            + (f" schema 版本：{_schema_ver}" if _schema_ver else "")
        )

        # --- 5.1 生成邀请码 ---
        st.subheader("生成邀请码")
        col1, col2 = st.columns([1, 2])
        with col1:
            n = st.number_input("数量", min_value=1, max_value=50, value=5, step=1,
                                key="invite_n")
        with col2:
            if st.button("生成并复制", key="invite_gen"):
                codes = [_gen_code() for _ in range(int(n))]
                try:
                    # 安全修复 R-22：库里只写 SHA-256 摘要，明文仅在内存中展示一次
                    sb_admin.table("invite_codes").insert(
                        [{"code": _hash_invite_code(c)} for c in codes]
                    ).execute()
                    st.session_state["invite_codes_out"] = codes
                    _audit_admin(sb_admin, "invite.generate",
                                 detail={"count": int(n)})
                    st.success("已生成，请复制下方邀请码（仅本次显示，之后无法再查看）。")
                except Exception as e:
                    st.error(_schema_error_msg(e))
        codes_out = st.session_state.get("invite_codes_out")
        if codes_out:
            st.code("\n".join(codes_out), language="text")
            st.caption("将上面任一行发给用户即可授权其注册（每码仅用一次，7 天内有效）。")
        st.caption("邀请码默认 7 天有效；作废后未使用的码立即失效。")
        if st.button("作废全部未使用邀请码", key="invite_revoke"):
            try:
                sb_admin.table("invite_codes").update(
                    {"revoked_at": datetime.now(timezone.utc).isoformat()}
                ).is_("used_by", "null").is_("revoked_at", "null").execute()
                _audit_admin(sb_admin, "invite.revoke_all")
                st.success("已作废全部未使用邀请码。")
            except Exception as e:
                st.error(_schema_error_msg(e))

        st.divider()

        # --- 5.2 列出用户 ---
        st.subheader("用户列表")
        try:
            users = _list_users(sb_admin)
        except Exception as e:
            st.error(safe_error_text(e, "获取用户失败。"))
            users = []
        if not users:
            st.caption("暂无用户或获取失败。")
        if users:
            user_opts = {f"{u['email']} ({u['id'][:8]})": u["id"] for u in users}
            sel = st.selectbox("选择用户", list(user_opts.keys()), key="admin_user_sel")
            uid = user_opts[sel]

            _render_user_quotas(sb_admin, uid)


def _save_quota(sb_admin, uid, fields, action, detail):
    """只在目标用户的配额确实写入后记录成功。"""
    try:
        result = sb_admin.table("profiles").update(fields).eq("user_id", uid).execute()
        if not result.data:
            st.error("未找到该用户的配额记录，请刷新用户列表。")
            return
    except Exception as exc:
        st.error(safe_error_text(exc, "更新失败。"))
        return
    _audit_admin(sb_admin, action, uid, detail)
    if "storage_quota_bytes" in fields:
        from db import get_storage_quota_bytes
        get_storage_quota_bytes.clear(uid)
    st.success("配额已更新。")


def _render_user_quotas(sb_admin, uid):
    # 只用同一份用户档案填充表单，避免查询失败时把默认配额写回数据库。
    try:
        profile = (
            sb_admin.table("profiles")
            .select("storage_quota_bytes,vision_calls_per_day,vision_tokens_per_day,"
                    "outbound_calls_per_day")
            .eq("user_id", uid)
            .execute().data[0]
        )
        quota_b = int(profile["storage_quota_bytes"])
        calls_limit = int(profile["vision_calls_per_day"])
        tokens_limit = int(profile["vision_tokens_per_day"])
        outbound_limit = int(profile["outbound_calls_per_day"])
    except Exception as exc:
        _LOG.warning("管理员读取用户配额失败 err=%s", type(exc).__name__)
        st.error("未能读取完整的用户配额，已暂停编辑。请刷新后重试。")
        return

    if not (0 <= quota_b <= 102400 * 1048576 and 0 <= calls_limit <= 200
            and 0 <= tokens_limit <= 100000000 and 0 <= outbound_limit <= 100000):
        st.warning("当前配额超出面板可编辑范围，请在数据库中核对。")
        return

    try:
        used = sb_admin.rpc("get_storage_usage", {"p_user_id": uid}).execute()
        used_b = int(used.data)
    except Exception:
        st.warning("存储用量查询失败，已暂停编辑存储配额。")
    else:
        st.write(f"存储用量：**{_fmt_mb(used_b)} / {_fmt_mb(quota_b)}**")
        new_mb = st.number_input(
            "配额（MB）", min_value=0, max_value=102400,
            value=quota_b // 1048576, step=1, key=f"quota_mb_{uid}"
        )
        if st.button("保存配额", key=f"quota_save_{uid}"):
            _save_quota(sb_admin, uid, {"storage_quota_bytes": new_mb * 1048576},
                        "quota.storage.update", {"mb": new_mb})

    st.divider()
    st.subheader("读图配额（每日）")
    try:
        today = datetime.now(timezone(timedelta(hours=8))).date().isoformat()
        rows = (
            sb_admin.table("vision_usage")
            .select("calls,total_tokens")
            .eq("user_id", uid)
            .eq("day", today)
            .execute().data
        )
        used_row = rows[0] if rows else {}
        st.caption(
            "今日已用 %s / %s 次 · token %s / %s（每日 0 点北京时间重置）"
            % (used_row.get("calls", 0), calls_limit, used_row.get("total_tokens", 0), tokens_limit)
        )
    except Exception:
        st.caption("读图用量查询失败。")

    vc1, vc2 = st.columns(2)
    with vc1:
        calls_day = st.number_input(
            "每日次数", min_value=0, max_value=200, step=1,
            value=calls_limit, key=f"vq_calls_{uid}")
    with vc2:
        tokens_day = st.number_input(
            "每日 token", min_value=0, max_value=100000000, step=10000,
            value=tokens_limit, key=f"vq_tokens_{uid}")
    st.caption("单次调用不设固定 token 上限，可用额度等于当日剩余 token。")
    if st.button("保存读图配额", key=f"vq_save_{uid}"):
        _save_quota(sb_admin, uid, {"vision_calls_per_day": calls_day,
                                    "vision_tokens_per_day": tokens_day},
                    "quota.vision.update", {"calls": calls_day, "tokens": tokens_day})

    st.subheader("外部请求配额（每日）")
    out_calls = st.number_input(
        "每日外部请求次数", min_value=0, max_value=100000, step=10,
        value=outbound_limit, key=f"oq_calls_{uid}")
    st.caption("覆盖 GFS / 空气质量 / 历史 API / 天气墙批量请求；0 表示停用。")
    if st.button("保存外部请求配额", key=f"oq_save_{uid}"):
        _save_quota(sb_admin, uid, {"outbound_calls_per_day": out_calls},
                    "quota.outbound.update", {"calls": out_calls})


def _audit_admin(sb_admin, action, target_user=None, detail=None):
    """写管理员审计日志；失败只记 error 日志，不影响管理操作。

    安全修复（SEC-23）：附带本会话的管理员 sid 作为操作者线索；写失败
    提升到 error 级别，便于从日志告警里发现审计链路故障。
    """
    if sb_admin is None:
        return
    payload_detail = dict(detail or {})
    try:
        sid = st.session_state.get("_admin_sid")
        if sid:
            payload_detail.setdefault("actor_sid", str(sid))
    except Exception:
        pass
    try:
        sb_admin.table("admin_audit_log").insert({
            "action": action,
            "target_user": target_user,
            "detail": payload_detail,
        }).execute()
    except Exception:
        # 安全修复（SEC-23）：审计写失败必须显式告警，不能只当普通日志忽略
        _LOG.error("写管理员审计日志失败 action=%s", action, exc_info=True)


def _gen_code() -> str:
    """生成 128 bit 可读大写邀请码（32 个十六进制字符）。"""
    return secrets.token_hex(16).upper()


def _user_dict(u) -> dict:
    """将 gotrue User 对象或字典统一为字典。"""
    if isinstance(u, dict):
        return u
    if hasattr(u, "model_dump"):
        return u.model_dump()
    if hasattr(u, "to_dict"):
        return u.to_dict()
    return {
        "id": getattr(u, "id", ""),
        "email": getattr(u, "email", ""),
        "created_at": getattr(u, "created_at", ""),
    }


_USERS_PER_PAGE = 100


_USERS_MAX_PAGES = 100  # 硬上限，避免异常分页导致死循环


def _users_from_response(res) -> list:
    """兼容 supabase-py 各版本的 list_users 返回结构。"""
    if hasattr(res, "users"):
        return list(res.users or [])
    if isinstance(res, list):
        return res
    if isinstance(res, dict):
        return list(res.get("users", []) or [])
    return []


def _list_users(sb_admin) -> list:
    """返回用户列表（dict），按页拉全，兼容不支持分页参数的老版本。"""
    users = []
    page = 1
    while page <= _USERS_MAX_PAGES:
        try:
            res = sb_admin.auth.admin.list_users(
                page=page, per_page=_USERS_PER_PAGE)
        except TypeError:
            # 老版本没有分页参数，只能拉一页；避免无限重试。
            res = sb_admin.auth.admin.list_users()
            page = _USERS_MAX_PAGES + 1
        batch = _users_from_response(res)
        users.extend(batch)
        if len(batch) < _USERS_PER_PAGE:
            break
        page += 1
    out = []
    for user in users:
        item = _user_dict(user)
        if item:
            out.append(item)
    return out


def _missing_tables(sb_admin, tables: list) -> list:
    """检查 public 下哪些表不存在（通过试读 limit 0）。"""
    missing = []
    for t in tables:
        try:
            sb_admin.table(t).select("*", count="exact").limit(0).execute()
        except Exception:
            missing.append(t)
    return missing


def _run_security_selfcheck(sb_admin):
    """调用数据库自检函数，返回 dict；函数缺失或调用失败时返回 None。

    旧库没有这个函数时，管理面板会提示重跑 schema.sql，而不是把“查不到”
    误判成“自检通过”。
    """
    if sb_admin is None:
        return None
    try:
        res = sb_admin.rpc("security_selfcheck").execute()
        data = res.data if hasattr(res, "data") else res
        if isinstance(data, list):
            data = data[0] if data else None
        return data if isinstance(data, dict) else None
    except Exception:
        _LOG.warning("安全自检 RPC 调用失败", exc_info=True)
        return None


def _fmt_mb(b: int) -> str:
    return f"{b / 1048576:.2f} MB"
