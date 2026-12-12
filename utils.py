"""工具模块：DataFrame 指纹、API 重试、预加载缓存"""

import functools
import hashlib
import time

import requests
import pandas as pd


def supabase_secrets_ready() -> bool:
    """Supabase URL 与 anon key 都已配置时返回 True。

    只做 secrets 预检，不创建客户端、不触发 st.stop。缓存与偏好持久化共用
    这一处判断，避免每个模块各写一份 try/except。
    """
    import streamlit as st
    try:
        return bool(str(st.secrets.get("SUPABASE_URL", "")).strip()) and bool(
            str(st.secrets.get("SUPABASE_ANON_KEY", "")).strip()
        )
    except Exception:
        return False


# ============================================================
# 零、Toast 安全封装
# ============================================================

def _safe_toast(body, icon=None):
    """安全包装 st.toast。

    Streamlit 的 st.toast(icon=...) 在 icon 非合法 emoji 时（U+2713 ✓ 这类排版
    符号、:shortcode: 写法）会抛 StreamlitAPIException 并使整页崩溃。此处捕获该
    异常并降级为无 icon 重试，让非法 icon 永不冒泡到线上。
    """
    import streamlit as st
    try:
        st.toast(body, icon=icon)
    except st.errors.StreamlitAPIException:
        st.toast(body)


# ============================================================
# 一、DataFrame 指纹
# ============================================================

def df_fingerprint(df):
    """全量内容指纹：包括列顺序、类型、索引和每一行。"""
    if df is None:
        return "empty"
    digest = hashlib.sha256(repr((list(df.columns), list(map(str, df.dtypes)))).encode())
    try:
        digest.update(pd.util.hash_pandas_object(df, index=True).values.tobytes())
    except TypeError:
        digest.update(df.to_csv(index=True).encode("utf-8"))
    return digest.hexdigest()


def tab_fingerprint_match(tab_name, df):
    """检查 Tab 的 DataFrame 是否与上次相同（用于避免重复渲染）"""
    fp = df_fingerprint(df)
    key = f"_tab_fp_{tab_name}"
    import streamlit as st
    last = st.session_state.get(key, "")
    if last == fp:
        return False  # 相同，不需要重绘
    st.session_state[key] = fp
    return True  # 不同，需要重绘


# ============================================================
# 二、API 重试 + 降级
# ============================================================

_MAX_RESPONSE_BYTES = 5 * 1024 * 1024


def check_response_size(resp, max_bytes=_MAX_RESPONSE_BYTES):
    """响应体大小兜底（SEC-34）。

    第三方响应若声明了异常大的 Content-Length，直接拒绝解析，避免把
    本应用当成放大器或一次性读入大体积 JSON。没有该响应头时跳过（chunked
    响应无法在解析前无损判断，交给 requests 的 timeout 兜底）。
    """
    try:
        headers = getattr(resp, "headers", None) or {}
        raw = headers.get("Content-Length", headers.get("content-length"))
        if raw is None:
            return
        size = int(raw)
    except (TypeError, ValueError):
        return
    if size > max_bytes:
        raise ValueError(
            "响应体过大（%.1f MB），已拒绝解析" % (size / 1048576.0)
        )


def _api_cache_key(func, args, kwargs) -> str:
    """按「函数名 + 参数指纹」生成降级缓存键（安全修复 SEC-07）。

    旧实现只按函数名缓存，导致 API 故障时把上一次查询（可能是另一个坐标 /
    另一个城市）的结果当作本次结果返回。参数指纹保证降级数据只用于同一请求。
    """
    try:
        raw = repr((args, sorted(kwargs.items())))
    except Exception:
        raw = repr(args)
    digest = hashlib.md5(raw.encode("utf-8", "replace")).hexdigest()[:12]
    return "_api_cache_%s_%s" % (func.__name__, digest)


def retry_with_backoff(max_retries=3, base_delay=2, backoff_factor=2, max_delay=60, *, fallback=True):
    """带指数退避的重试装饰器，针对 429 做特殊处理"""
    def decorator(func):
        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            import streamlit as st
            last_error = None
            cache_key = _api_cache_key(func, args, kwargs) if fallback else None
            for attempt in range(1, max_retries + 1):
                try:
                    result = func(*args, **kwargs)
                    # 成功时写入缓存（键含参数指纹）
                    if fallback:
                        st.session_state[cache_key] = result
                    return result
                except Exception as e:
                    last_error = e
                    is_429 = False
                    retry_after = None
                    if isinstance(e, requests.exceptions.HTTPError):
                        resp = getattr(e, "response", None)
                        if resp is not None and resp.status_code == 429:
                            is_429 = True
                            raw_ra = resp.headers.get("Retry-After")
                            try:
                                retry_after = int(raw_ra)
                            except (TypeError, ValueError):
                                retry_after = None

                    if attempt < max_retries:
                        if is_429 and retry_after:
                            delay = min(retry_after, max_delay)
                        else:
                            delay = min(base_delay * (backoff_factor ** (attempt - 1)), max_delay)

                        if is_429:
                            st.warning(
                                f"请求过于频繁（429），{delay}s 后重试（{attempt}/{max_retries}）…"
                            )
                        else:
                            st.warning(
                                f"请求失败（{attempt}/{max_retries}），{delay}s 后重试… "
                                f"({str(e)[:80]})"
                            )
                        time.sleep(delay)
                    else:
                        if is_429:
                            st.error(
                                "请求过于频繁（429），已达最大重试。"
                                "Open-Meteo 免费 API 有速率限制，请减少并发或稍后重试。"
                            )
                        else:
                            st.error(
                                f"请求失败，已达最大重试（{max_retries} 次）: "
                                f"{str(e)[:200]}"
                            )
            # 全部重试失败，降级（只复用同一参数集的缓存）
            cached = st.session_state.get(cache_key) if fallback else None
            if fallback and cached is not None:
                st.warning("请求失败，使用同一请求的上次缓存数据（可能过期）。")
                return cached
            return None, f"API 不可用: {str(last_error)[:200]}"
        return wrapper
    return decorator


# ============================================================
# 三、导航栈工具
# ============================================================

def go_back(fallback=0):
    """从导航栈弹出上一级 Tab 并跳转，栈空时跳到 fallback"""
    import streamlit as st
    stack = st.session_state.get("_nav_stack", [])
    if stack:
        st.session_state["active_tab"] = stack.pop()
        st.session_state["_nav_stack"] = stack
    else:
        st.session_state["active_tab"] = fallback
    st.session_state["_route_request"] = st.session_state["active_tab"]
    st.rerun()


def render_back_button(label="← 返回", fallback=0, key=None):
    """渲染一个返回上一级按钮（用于各模块空状态或操作后）"""
    import streamlit as st_local
    k = key or f"back_{fallback}"
    if st_local.button(label, key=k):
        go_back(fallback)

# ============================================================
# 四、异常文案脱敏（修复 R-19）
# ============================================================

def safe_error_text(exc, fallback="操作失败，请稍后重试或联系管理员。"):
    """把异常转成可安全展示给用户的界面文案。

    默认只返回通俗摘要，避免把内部路径、SQL 片段、第三方响应原文暴露给普通
    用户；侧边栏「调试模式」开启时才附带原始信息，便于排查问题。
    """
    try:
        from config import get_debug_mode
        debug = bool(get_debug_mode())
    except Exception:
        debug = False
    if debug:
        return f"{fallback}（调试详情：{str(exc)[:200]}）"
    return fallback
