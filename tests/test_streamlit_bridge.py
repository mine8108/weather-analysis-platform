"""Exercise the Community Cloud transport without connecting to any real account."""
import json
from io import BytesIO

from PIL import Image
from starlette.applications import Starlette
from starlette.routing import Mount
from starlette.testclient import TestClient

from api import accounts
from api.core import Session
from api.main import app
from modules.weather_scenes import places, scene_for
from streamlit_bridge import PUBLIC_ORIGIN, serve_workbench

cloud = Starlette(routes=[Mount("/workbench", app=serve_workbench)])
RPC = "/workbench/rpc"
HEADERS = {"Origin": PUBLIC_ORIGIN, "Sec-Fetch-Site": "same-origin"}


def test_cloud_mount_preserves_auth_and_same_origin(monkeypatch):
    monkeypatch.delenv("WEATHER_ORIGIN", raising=False)
    monkeypatch.setenv("WEATHER_LOCAL_PREVIEW", "1")
    monkeypatch.setattr(accounts, "secret", lambda key, default=None: default)
    monkeypatch.setattr(accounts, "_login", lambda body: Session("test-uid", "user@example.invalid"))
    monkeypatch.setattr(app.state, "sessions", {})
    with TestClient(cloud, base_url=PUBLIC_ORIGIN, headers=HEADERS) as browser:
        page = browser.get("/workbench/")
        assert page.status_code == 200 and 'src="web/app.js"' in page.text
        assert "frame-ancestors 'self'" in page.headers["content-security-policy"]
        assert browser.get("/workbench/web/app.js").status_code == 200
        assert browser.get("/workbench/web/weather-effects.js").status_code == 200
        city = next(c for c in places().values() if c["zh"] == "重庆")
        image = scene_for(city, 3, 0)["image"]
        for field, mime in (("avif", "image/avif"), ("src", "image/webp")):
            res = browser.get("/workbench/" + image[field])
            assert res.status_code == 200 and res.headers["content-type"] == mime
            directives = {item.strip() for item in res.headers["cache-control"].split(",")}
            assert {"immutable", "no-transform"} <= directives and 0 < len(res.content) <= 85 * 1024
        assert browser.get("/workbench/api/manual").status_code == 404
        start = {"path": "/api/session", "method": "GET"}
        assert not browser.post(RPC, json=start).json()["data"]["previewEnabled"]
        assert browser.post(RPC, json={"path": "/api/offline", "method": "POST"}).json()["status"] == 403
        manual = {"path": "/api/manual", "method": "GET"}
        assert browser.post(RPC, json=manual).json()["status"] == 401
        login = {"path": "/api/login", "method": "POST"}
        for headers in ({"Origin": "https://wrong.invalid"}, {"Sec-Fetch-Site": "cross-site"}):
            assert browser.post(RPC, headers=headers, json=login).json()["status"] == 403
        # The proxy terminates TLS, filters custom headers and discards incoming cookies.
        result = browser.post(PUBLIC_ORIGIN.replace("https:", "http:") + RPC, json=login)
        assert result.json()["status"] == 200 and not browser.cookies
        assert result.headers["cache-control"] == "no-store"
        key = result.json()["session"]
        assert key and key not in json.dumps(result.json()["data"])
        assert browser.post(RPC, json={**start, "session": key}).json()["data"]["user"]["id"] == "test-uid"
        assert browser.post(RPC, json=manual).json()["status"] == 401
        download = browser.post(RPC, json={**manual, "path": "/api/manual.html", "session": key})
        assert download.headers["content-disposition"].startswith("attachment")
        assert len(download.content) > 1000
        logout = browser.post(RPC, json={"path": "/api/logout", "method": "POST", "session": key})
        assert logout.json()["session"] == ""
        assert browser.post(RPC, json={**manual, "session": key}).json()["status"] == 401
        assert browser.post("https://wrong.invalid" + RPC, json=start).status_code == 403


def test_cloud_uploads_and_previews_remain_private(monkeypatch):
    monkeypatch.setenv("WEATHER_LOCAL_PREVIEW", "1")
    monkeypatch.setattr(accounts, "secret", lambda key, default=None: default)
    monkeypatch.setattr(app.state, "sessions", {})
    origin = "http://127.0.0.1:8651"
    with TestClient(cloud, base_url=origin, headers={"Origin": origin}, client=("127.0.0.1", 4000)) as browser:
        key = browser.post(RPC, json={"method": "POST", "path": "/api/offline"}).json()["session"]

        def upload(path, files):
            message = {"path": path, "method": "POST", "session": key}
            return browser.post(RPC, data={"_message": json.dumps(message)}, files=files).json()

        imported = upload("/api/observations/import", {"file": ("data.csv", b"timestamp,temperature\n2026-12-01,25\n2026-12-02,23\n")})
        assert imported["status"] == 200
        buffer = BytesIO()
        Image.new("RGB", (400, 320), "white").save(buffer, format="PNG")
        response = upload("/api/vision/upload", {"images": ("cloud.png", buffer.getvalue(), "image/png")})
        assert response["status"] == 200
        sha = response["data"]["images"][0]["sha256"]
        image = {"method": "GET", "path": f"/api/vision/image/draft/{sha}/0"}
        assert browser.post(RPC, json=image).json()["status"] == 401
        assert browser.post(RPC, json={**image, "session": key}).headers["content-type"].startswith("image/")
        for path in ("/api/../web/app.js", "https://example.invalid", "//example.invalid/api/login"):
            assert browser.post(RPC, json={"method": "GET", "path": path}).json()["status"] == 400


def test_standalone_page_stays_unframeable():
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 4000)) as browser:
        assert "frame-ancestors 'none'" in browser.get("/").headers["content-security-policy"]
