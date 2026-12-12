"""Adapt the Streamlit mount without changing standalone Uvicorn's trust boundary."""
import os
from urllib.parse import urlsplit

from starlette.datastructures import URL

from api.main import LOCAL, app, failure

PUBLIC_ORIGIN = "https://weather-analysis-platform-zyappduswtwhs8pok7e7a9c.streamlit.app"


async def serve_workbench(scope, receive, send):
    if scope["type"] != "http":
        await send({"type": "websocket.close", "code": 1008})
        return
    # The API authenticates and dispatches by URL path. Remove exactly the
    # matched mount before *both* checks, including when behind a proxy.
    root = scope.get("root_path", "")
    path = scope["path"].removeprefix(root) or "/"
    scope = dict(scope, path=path, root_path="", app_root_path="")
    if "raw_path" in scope:
        scope["raw_path"] = scope["raw_path"].removeprefix(root.encode()) or b"/"
    scope["weather.embedded"] = True

    # Community Cloud terminates TLS before forwarding the request. Pin the
    # public origin; never build it from an Origin or X-Forwarded-* header.
    site = os.environ.get("WEATHER_ORIGIN", PUBLIC_ORIGIN).rstrip("/")
    url = URL(scope=scope)
    if url.hostname not in LOCAL:
        if not site.startswith("https://") or url.netloc != urlsplit(site).netloc:
            await failure(403, "站点地址不匹配。")(scope, receive, send)
            return
        scope["scheme"] = "https"
        scope["weather.origin"] = site
    await app(scope, receive, send)
