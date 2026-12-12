"""Host the workbench under Streamlit, including Community Cloud's filtered proxy.

A browser tab holds only its opaque, short-lived workbench handle in memory.
The ASGI client is per call, uses no network and never shares a cookie jar.
"""
import json
import os
import re
from urllib.parse import urlsplit

import httpx
from starlette.datastructures import URL, UploadFile
from starlette.exceptions import HTTPException
from starlette.middleware.body_limit import RequestBodyLimitMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from api.main import COOKIE, LOCAL, SECURITY, app, failure

PUBLIC_ORIGIN = "https://weather-analysis-platform-zyappduswtwhs8pok7e7a9c.streamlit.app"
NO_STORE = {**SECURITY, "Cache-Control": "no-store"}
API_PATH = re.compile(r"/api/[a-zA-Z0-9_./-]+(?:\?[a-zA-Z0-9_=&%+.-]+)?")
HANDLE = re.compile(r"[A-Za-z0-9_-]{43}")


def problem(status, message):
    # The Cloud proxy substitutes its own error page for some HTTP statuses.
    return JSONResponse({"status": status, "data": {"error": message}}, headers=NO_STORE)


async def invoke(request, site, message, fields=None):
    if not isinstance(message, dict):
        return problem(400, "请求格式错误。")
    method, path, key = (message.get(k, "") for k in ("method", "path", "session"))
    if (not isinstance(path, str) or len(path) > 512 or not API_PATH.fullmatch(path)
            or ".." in path or "//" in path or path == "/api/plotly.js"
            or method not in ("GET", "POST") or not isinstance(key, str)
            or (key and not HANDLE.fullmatch(key))):
        return problem(400, "请求格式错误。")

    async def in_process(scope, receive, send):
        scope["weather.origin"] = site
        await app(scope, receive, send)

    # The inner request is limited to our own ASGI app. Preserve the real client
    # for throttling and validate the browser's origin before reaching here.
    client = request.scope.get("client") or ("unknown", 0)
    transport = httpx.ASGITransport(app=in_process, client=client, raise_app_exceptions=False)
    headers = {"Origin": site, "X-Weather-Request": "1", "Accept-Encoding": "identity"}
    options = {}
    if fields is not None:
        if method != "POST":
            return problem(400, "文件请求格式错误。")
        files = []
        for name, value in fields.multi_items():
            if name == "_message":
                continue
            if isinstance(value, UploadFile):
                files.append((name, (value.filename or "upload", value.file, value.content_type)))
            else:
                files.append((name, (None, value)))
        options["files"] = files
    elif method == "POST":
        options["json"] = message.get("body", {})
    async with httpx.AsyncClient(transport=transport, base_url=site, headers=headers,
                                 cookies={COOKIE: key} if key else {}, trust_env=False) as client:
        result = await client.request(method, path, **options)
    if result.headers.get("content-type", "").split(";")[0] == "application/json":
        # Keep potentially large figure data encoded. The session handle is
        # rotated only by the API's login, logout and admin state transitions.
        meta = {"status": result.status_code}
        if "set-cookie" in result.headers:
            meta["session"] = result.cookies.get(COOKIE, "")
        content = json.dumps(meta).encode()[:-1] + b',"data":' + result.content + b'}'
        return Response(content, media_type="application/json", headers=NO_STORE)
    if result.status_code != 200:
        return problem(result.status_code, "请求未完成，请稍后重试。")
    # Never expose upstream headers or provider credentials to the browser.
    headers = dict(NO_STORE)
    for h in ("content-type", "content-disposition"):
        if h in result.headers:
            headers[h] = result.headers[h]
    return Response(result.content, headers=headers)


async def rpc(request, site):
    if (request.method != "POST" or request.headers.get("origin") != site or
            request.headers.get("sec-fetch-site", "same-origin") != "same-origin"):
        return problem(403, "请求来源无效。")
    kind = request.headers.get("content-type", "").split(";")[0].strip()
    try:
        if kind == "application/json":
            return await invoke(request, site, await request.json())
        if kind == "multipart/form-data":
            async with request.form(max_files=5, max_fields=12, max_part_size=65536) as fields:
                return await invoke(request, site, json.loads(fields.get("_message", "")), fields)
    except (ValueError, TypeError, UnicodeDecodeError, HTTPException):
        return problem(400, "请求格式错误。")
    return problem(415, "不支持的请求格式。")


async def mounted(scope, receive, send):
    if scope["type"] != "http":
        await send({"type": "websocket.close", "code": 1008})
        return
    root = scope.get("root_path", "")
    path = scope["path"].removeprefix(root) or "/"
    scope = dict(scope, path=path, root_path="", app_root_path="")
    if "raw_path" in scope:
        scope["raw_path"] = scope["raw_path"].removeprefix(root.encode()) or b"/"
    scope["weather.embedded"] = True
    url = URL(scope=scope)
    peer = scope.get("client")
    if url.hostname in LOCAL and peer and peer[0] in LOCAL:
        site = f"{url.scheme}://{url.netloc}"
    else:
        site = os.environ.get("WEATHER_ORIGIN", PUBLIC_ORIGIN).rstrip("/")
        if not site.startswith("https://") or url.netloc != urlsplit(site).netloc:
            await failure(403, "站点地址不匹配。")(scope, receive, send)
            return
        scope["scheme"] = "https"
        scope["weather.origin"] = site
    if path == "/rpc":
        result = await rpc(Request(scope, receive), site)
        await result(scope, receive, send)
    elif path == "/" or path == "/api/plotly.js" or path.startswith(("/web/", "/static/weather/", "/weather-ui/")):
        await app(scope, receive, send)
    else:
        await failure(404, "未找到页面。")(scope, receive, send)


serve_workbench = RequestBodyLimitMiddleware(mounted, max_body_size=25 * 1024 * 1024)
