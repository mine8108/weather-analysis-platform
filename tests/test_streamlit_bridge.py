"""Run the mounted workbench without touching Cloud, Supabase or any account."""
from starlette.applications import Starlette
from starlette.routing import Mount
from starlette.testclient import TestClient

from api import accounts
from api.core import Session
from api.main import app
from streamlit_bridge import PUBLIC_ORIGIN, serve_workbench


def test_cloud_mount_preserves_auth_and_same_origin(monkeypatch):
    monkeypatch.delenv("WEATHER_ORIGIN", raising=False)
    monkeypatch.setenv("WEATHER_LOCAL_PREVIEW", "1")
    monkeypatch.setattr(accounts, "secret", lambda key, default=None: default)
    monkeypatch.setattr(accounts, "_login", lambda body: Session("test-uid", "user@example.invalid"))
    monkeypatch.setattr(app.state, "sessions", {})
    cloud = Starlette(routes=[Mount("/workbench", app=serve_workbench)])
    headers = {"Origin": PUBLIC_ORIGIN, "X-Weather-Request": "1"}
    with TestClient(cloud, base_url=PUBLIC_ORIGIN, headers=headers) as browser:
        page = browser.get("/workbench/")
        assert page.status_code == 200 and 'src="web/app.js"' in page.text
        assert "frame-ancestors 'self'" in page.headers["content-security-policy"]
        assert browser.get("/workbench/web/app.js").status_code == 200
        assert not browser.get("/workbench/api/session").json()["previewEnabled"]
        assert browser.post("/workbench/api/offline", json={}).status_code == 403
        assert browser.get("/workbench/api/manual").status_code == 401
        assert browser.post("/workbench/api/login", headers={"Origin": "https://wrong.invalid"},
                            json={}).status_code == 403
        # The proxy can terminate TLS. Response cookies still require HTTPS.
        login = browser.post(PUBLIC_ORIGIN.replace("https:", "http:") + "/workbench/api/login", json={})
        assert login.status_code == 200
        cookie = login.headers["set-cookie"].lower()
        assert all(flag in cookie for flag in ("httponly", "secure", "samesite=strict"))
        assert browser.get("/workbench/api/session").json()["user"]["id"] == "test-uid"
        assert browser.get("/workbench/api/manual.html").status_code == 200
        assert browser.post("/workbench/api/logout", json={}).status_code == 200
        assert browser.get("/workbench/api/manual").status_code == 401
        assert browser.get("https://wrong.invalid/workbench/api/session").status_code == 403


def test_standalone_page_stays_unframeable():
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 4000)) as browser:
        assert "frame-ancestors 'none'" in browser.get("/").headers["content-security-policy"]
