"""Run with uvicorn api.main:app --host 127.0.0.1 --port 8765 --workers 1."""
import asyncio
import json
import logging
import os
import re
import secrets
import time
from contextlib import asynccontextmanager, suppress
from importlib.util import find_spec
from pathlib import Path
from urllib.parse import urlsplit

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.middleware.gzip import GZipMiddleware
from starlette.responses import FileResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from api import accounts, forecast, observations, vision
from api.core import ROOT, Session, download, json_response

log = logging.getLogger(__name__)
COOKIE = "weather_session"
VERSIONED_ART = re.compile(r"/static/weather/art/(?:cards|scenes)/[a-z-]+\.[0-9a-f]{12}\.(webp|avif)")
IDLE = 3600
PUBLIC = {"/api/session", "/api/login", "/api/logout", "/api/offline", "/api/admin/unlock",
          "/api/admin/lock"}
LOCAL = {"127.0.0.1", "localhost", "::1"}
SECURITY = {
    "Content-Security-Policy": "default-src 'self'; object-src 'none'; frame-ancestors 'none'; "
        "base-uri 'none'; form-action 'self'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: blob:; font-src 'self' data:; worker-src 'self' blob:",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(self)",
}


def failure(status, msg):
    return json_response({"error": msg}, status_code=status)


async def http_error(request, exc):
    return failure(exc.status_code, exc.detail if isinstance(exc.detail, str) else "请求失败。")


def prune(store):
    now = time.monotonic()
    for sid, s in list(store.items()):
        if not s.lock.locked() and (now - s.touched >= IDLE or (not s.uid and s.unlocked_until <= now)):
            store.pop(sid, None)


@asynccontextmanager
async def lifespan(app):
    async def sweep():
        while True:
            await asyncio.sleep(60)
            prune(app.state.sessions)
    task = asyncio.create_task(sweep())
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
        app.state.sessions.clear()


async def dispatch(request, call_next):
    path = request.url.path
    local = request.url.hostname in LOCAL and request.client and request.client.host in LOCAL
    # Production is same-origin HTTPS. The local preview is opt-in and loopback-only.
    site = request.scope.get("weather.origin") or os.getenv("WEATHER_ORIGIN", "").rstrip("/")
    if not local and (not site.startswith("https://") or request.url.netloc != urlsplit(site).netloc
                      or request.url.scheme != "https"):
        return failure(403, "请使用已配置的 HTTPS 站点访问。")
    if not path.startswith("/api/") or path == "/api/plotly.js":
        return await call_next(request)
    request.state.local_preview = bool(local and os.getenv("WEATHER_LOCAL_PREVIEW") == "1")
    if request.method not in ("GET", "HEAD"):
        origin = f"{request.url.scheme}://{request.url.netloc}" if local else site
        if (request.method != "POST" or request.headers.get("origin") != origin
                or request.headers.get("x-weather-request") != "1"):
            return failure(403, "请求来源无效。")
    store = request.app.state.sessions
    sid = request.cookies.get(COOKIE, "")
    s = store.get(sid)
    if s and time.monotonic() - s.touched >= IDLE:
        store.pop(sid, None)
        s = None
    if s is None:
        sid, s = "", Session()
    async with s.lock:
        if sid and store.get(sid) is not s:
            return failure(401, "会话已失效。")
        if path not in PUBLIC and not s.uid and not (
            path.startswith("/api/admin/") and s.unlocked_until > time.monotonic()
        ):
            return failure(401, "请先登录。")
        if s.offline and not request.state.local_preview:
            return failure(401, "离线入口已关闭。")
        if s.client and path not in {"/api/logout", "/api/login"}:
            try:
                await run_in_threadpool(accounts.validate, s, path.startswith(("/api/admin/", "/api/vision/generate")))
            except HTTPException as exc:
                if exc.status_code == 401:
                    store.pop(sid, None)
                return await http_error(request, exc)
        if not sid and path in ("/api/login", "/api/offline", "/api/admin/unlock"):
            prune(store)
            if len(store) >= request.app.state.capacity:
                return failure(503, "当前工作区已满，请稍后再试。")
        request.state.session = s
        s.touched = time.monotonic()
        response = await call_next(request)
        if hasattr(request.state, "replace"):
            store.pop(sid, None)
            new = request.state.replace
            if new is None:
                response.delete_cookie(COOKIE, path="/")
            else:
                token = secrets.token_urlsafe(32)
                store[token] = new
                response.set_cookie(COOKIE, token, httponly=True, secure=request.url.scheme == "https",
                                    samesite="strict", path="/")
        return response


async def guard(request, call_next):
    try:
        result = await dispatch(request, call_next)
    except (json.JSONDecodeError, UnicodeDecodeError):
        result = failure(400, "请检查请求格式和文件编码。")
    except HTTPException as exc:
        result = await http_error(request, exc)
    except Exception as exc:
        # Never log file payloads, query parameters, raw provider error text or access tokens.
        trace = secrets.token_hex(5)
        log.error("API failure %s (%s)", trace, type(exc).__name__)
        s = getattr(request.state, "session", None)
        detail = ""
        if s and s.uid and s.state.get("diagnostics") and accounts.diagnostics_enabled():
            detail = f" · {type(exc).__name__}"
        result = failure(500, f"操作未完成，请稍后重试。记录号 {trace}{detail}")
    result.headers.update(SECURITY)
    if request.scope.get("weather.embedded") and request.url.path == "/":
        result.headers["Content-Security-Policy"] = SECURITY["Content-Security-Policy"].replace(
            "frame-ancestors 'none'", "frame-ancestors 'self'")
        result.headers["X-Frame-Options"] = "SAMEORIGIN"
    if request.url.path.startswith("/api/") and request.url.path != "/api/plotly.js":
        result.headers["Cache-Control"] = "no-store"
    elif result.status_code in (200, 206, 304) and VERSIONED_ART.fullmatch(request.url.path):
        # Keep preset AVIF and WebP quality through intermediary caches.
        result.headers["Cache-Control"] = "public, max-age=31536000, immutable, no-transform"
        result.headers["Content-Type"] = "image/avif" if request.url.path.endswith(".avif") else "image/webp"
    elif (request.url.path.startswith("/web/") and request.url.path.endswith((".css", ".js"))) or (
            request.url.path == "/weather-ui/weather.js"):
        # Stable module URLs must be revalidated against the active workbench.
        result.headers["Cache-Control"] = "no-cache"
    return result


async def home(request):
    return FileResponse(ROOT / "web/index.html", headers={"Cache-Control": "no-cache"})


async def plotly(request):
    path = Path(find_spec("plotly").origin).parent / "package_data/plotly.min.js"
    return FileResponse(path, media_type="text/javascript", headers={"Cache-Control": "public,max-age=86400"})


def manual(request):
    from modules.manual import _renderer, build_manual_html, load_manual_markdown, parse_chapters
    raw = load_manual_markdown()
    if request.url.path.endswith(".html"):
        return download(build_manual_html(raw), "气象工作台用户手册.html", "text/html")
    renderer = _renderer()
    return json_response([{"name": x["title"], "html": renderer.render(x["body_md"])}
                          for x in parse_chapters(raw)])


routes = [
    Route("/", home), Route("/api/plotly.js", plotly),
    Route("/api/manual", manual), Route("/api/manual.html", manual),
    *accounts.routes, *observations.routes, *forecast.routes, *vision.routes,
    Mount("/web", StaticFiles(directory=ROOT / "web")),
    Mount("/static/weather", StaticFiles(directory=ROOT / "static/weather")),
    Mount("/weather-ui", StaticFiles(directory=ROOT / "modules/ui/weather_frontend")),
]
app = Starlette(routes=routes, lifespan=lifespan, max_body_size=25 * 1024 * 1024,
                exception_handlers={HTTPException: http_error},
                middleware=[Middleware(BaseHTTPMiddleware, dispatch=guard),
                            Middleware(GZipMiddleware, minimum_size=1500)])
app.state.sessions = {}
app.state.capacity = max(1, int(os.getenv("WEATHER_MAX_SESSIONS", "32")))
