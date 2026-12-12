"""Offline API tests. No real credentials, billable requests, or Supabase writes."""
import asyncio
import io
import json
import zipfile
from unittest.mock import Mock

import httpx
import pytest
from PIL import Image
from starlette.applications import Starlette

from api import vision
from api.core import Session


def png(color):
    buf = io.BytesIO()
    Image.new("RGB", (330, 220), color).save(buf, "PNG")
    return buf.getvalue()


@pytest.fixture
def sandbox(monkeypatch, tmp_path):
    session = Session(uid="test-owner", client=Mock(), admin=Mock())
    app = Starlette(routes=vision.routes)
    store = vision.service.JobStore(tmp_path)
    monkeypatch.setattr(vision.service, "JobStore", lambda: store)
    monkeypatch.setattr(vision.service.requests.Session, "request", Mock(side_effect=AssertionError("no network")))
    monkeypatch.setattr(vision, "_config", lambda p: {
        **vision.service.PROFILES[p], "profile": p, "api_key": "mock-only",
        "base_url": "https://invalid.example", "api_format": "chat_completions" if p == "qwen" else "responses_background",
    })
    session.client.rpc.return_value.execute.return_value.data = {
        "ok": True, "allowed": True, "call_id": "call-test", "reserved_tokens": 80000,
    }
    session.admin.rpc.return_value.execute.return_value.data = {"ok": True}

    async def serve(scope, receive, send):
        scope["state"] = {"session": session}
        await app(scope, receive, send)

    def request(path, **kwargs):
        async def run():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=serve), base_url="https://test") as client:
                return await client.request("POST" if kwargs else "GET", "/api/" + path, **kwargs)
        return asyncio.run(run())
    return session, request


def test_codec_provenance_utc_and_duplicate_check(sandbox):
    session, request = sandbox
    raw = "METAR ZBAA 260800Z 18005MPS 9999 SCT030 24/12 Q1018 NOSIG="
    result = request("codec/decode", json={"type": "METAR", "raw": raw}).json()["result"]
    assert result["sources"]["visibility"] == {"index": 4, "token": "9999"}
    assert result["unparsed"] == [{"index": 9, "token": "NOSIG"}]
    assert request("codec/append", json={"id": result["id"]}).json()["rows"] == 1
    assert session.df.iloc[0].timestamp.hour == 16
    assert request("codec/append", json={"id": result["id"]}).status_code == 409
    synop = request("codec/decode", json={"type": "SYNOP", "raw": "AAXX 26081 54511 11580 81805 10240"}).json()["result"]
    assert request("codec/append", json={"id": synop["id"]}).json()["rows"] == 2
    assert request("codec").json()["result"]["added"] is True


def test_invalid_files_and_missing_reservation_prevent_paid_call(sandbox, monkeypatch):
    session, request = sandbox
    generate = Mock()
    monkeypatch.setattr(vision.transport, "call_vision_llm", generate)
    assert request("vision/upload", files={"images": ("bad.png", b"oops")}).status_code == 400
    upload = request("vision/upload", files={"images": ("test.png", png("white"))}).json()
    session.client.rpc.return_value.execute.return_value.data = {"ok": True, "allowed": True}
    assert request("vision/generate", json={"profile": "qwen", "key": upload["key"]}).status_code == 429
    session.offline = True
    assert request("vision/generate", json={"profile": "qwen", "key": upload["key"]}).status_code == 503
    generate.assert_not_called()
    session.admin.rpc.assert_not_called()


def test_mixed_upload_only_replaces_selection_on_confirmation(sandbox):
    session, request = sandbox
    old = request("vision/upload", files={"images": ("old.png", png("white"))}).json()
    files = [("images", ("bad.png", b"oops")), ("images", ("new.png", png("red")))]
    batch = request("vision/upload", files=files).json()
    assert batch["count"] == 1 and "bad.png" in batch["rejected"][0]
    assert session.state["vision_key"] == old["key"]
    url = "vision/upload?review=1"
    assert request(url, json={"key": batch["reviewKey"], "accept": False}).json() == {}
    assert request(url, json={"key": batch["reviewKey"], "accept": True}).status_code == 409
    assert session.state["vision_meta"] == old["images"]
    batch = request("vision/upload", files=files).json()
    selected = request(url, json={"key": batch["reviewKey"], "accept": True}).json()
    assert [i["name"] for i in selected["images"]] == ["new.png"]
    assert selected["key"] != old["key"] and "vision_review" not in session.state
    session.client.rpc.assert_not_called()


def test_qwen_settlement_replay_and_frozen_exports(sandbox, monkeypatch):
    session, request = sandbox
    def complete(prompt, images, key, **kw):
        assert len(images) == 2 and 0 < kw["max_tokens"] <= 32768
        kw["usage_out"].update(prompt=120, completion=80, total=200)
        return "【图像信息】\n原始正文"
    model = Mock(side_effect=complete)
    monkeypatch.setattr(vision.transport, "call_vision_llm", model)
    images = [png("red"), png("blue")]
    upload = request("vision/upload", files=[("images", (f"{i}.png", b)) for i, b in enumerate(images)]).json()
    body = {"profile": "qwen", "key": upload["key"], "note": "风向"}
    result = request("vision/generate", json=body)
    assert result.json()["result"]["model"]["raw_response"].endswith("原始正文")
    assert "mock-only" not in result.text
    assert session.admin.rpc.call_args.args[1]["p_total"] == 200
    assert request("vision/generate", json=body).status_code == 409
    assert model.call_count == 1
    request("vision/upload", files={"images": ("changed.png", png("black"))})
    for fmt in ("md", "txt", "docx"):
        export = request("vision/export", json={"id": "call-test", "format": fmt})
        if fmt == "docx":
            with zipfile.ZipFile(io.BytesIO(export.content)) as z:
                assert [z.read(f"word/media/image{i}.png") for i in (1, 2)] == images
        else:
            assert "原始正文" in export.text


def test_background_poll_never_resubmits_or_releases_unknown_usage(sandbox, monkeypatch):
    session, request = sandbox
    def response(status):
        data = {"id": "resp_offline", "status": status, "output": []}
        return Mock(status_code=200, json=lambda: data, headers={}, content=json.dumps(data).encode())
    post, get = Mock(return_value=response("queued")), Mock(return_value=response("failed"))
    monkeypatch.setattr(vision.service.requests, "post", post)
    monkeypatch.setattr(vision.service.requests, "get", get)
    draft = request("vision/upload", files={"images": ("test.png", png("black"))}).json()
    result = request("vision/generate", json={"key": draft["key"], "profile": "terra"}).json()
    assert result["pending"]["status"] == "running"
    session.admin.rpc.assert_not_called()
    assert request("vision/poll", json={}).json()["pending"] is None
    request("vision/poll", json={})
    assert post.call_count == get.call_count == session.admin.rpc.call_count == 1
    assert session.admin.rpc.call_args.args[1]["p_total"] is None
