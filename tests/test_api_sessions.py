"""Session boundaries for the standalone API. No remote requests."""
from types import SimpleNamespace

from starlette.testclient import TestClient

from api import accounts
from api.main import app, COOKIE, IDLE

ORIGIN = "http://127.0.0.1:8765"
HEADERS = {"Origin": ORIGIN, "X-Weather-Request": "1"}


def test_local_session_isolation_and_expiry(monkeypatch):
    monkeypatch.setenv("WEATHER_LOCAL_PREVIEW", "1")
    monkeypatch.setattr(accounts, "secret", lambda key, default=None: default)
    with TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 4000)) as browser:
        assert browser.get("/api/manual").status_code == 401
        assert browser.post("/api/offline", headers={**HEADERS, "Origin": "https://wrong.invalid"}).status_code == 403
        assert browser.post("/api/offline", headers={"Origin": ORIGIN}).status_code == 403
        response = browser.post("/api/offline", headers=HEADERS)
        assert response.json()["offline"] and response.headers["cache-control"] == "no-store"
        cookie = response.headers["set-cookie"].lower()
        assert "httponly" in cookie and "samesite=strict" in cookie
        old = browser.cookies[COOKIE]
        assert len(browser.get("/api/manual").json()) == 14
        assert browser.get("/api/cloud").status_code == 503
        assert browser.post("/api/admin/unlock", headers=HEADERS, json={}).status_code == 403
        browser.cookies.clear()
        assert browser.get("/api/manual").status_code == 401
        browser.post("/api/offline", headers=HEADERS)
        current = browser.cookies[COOKIE]
        assert app.state.sessions[current].uid != app.state.sessions[old].uid
        app.state.sessions[current].touched -= IDLE
        assert browser.get("/api/manual").status_code == 401
        assert old in app.state.sessions and current not in app.state.sessions


def test_remote_preview_disabled_and_admin_fails_closed(monkeypatch):
    site = "https://weather.invalid"
    monkeypatch.setenv("WEATHER_LOCAL_PREVIEW", "1")
    monkeypatch.setenv("WEATHER_ORIGIN", site)
    monkeypatch.setattr(accounts, "secret", lambda key, default=None: "example" if key == "ADMIN_PASSWORD" else default)
    fake = SimpleNamespace(rpc=lambda name: SimpleNamespace(execute=lambda: SimpleNamespace(data={})))
    monkeypatch.setattr(accounts, "_client", lambda admin: fake)
    with TestClient(app, base_url=site, headers={**HEADERS, "Origin": site}) as browser:
        assert not browser.get("/api/session").json()["previewEnabled"]
        assert browser.post("/api/offline").status_code == 403
        assert browser.post("/api/admin/unlock", json={"password": "example"}).status_code == 503
        assert not app.state.sessions and not browser.cookies
        assert browser.post("/api/admin/users", json={}).status_code == 401
        assert browser.get("https://wrong.invalid/api/session").status_code == 403
