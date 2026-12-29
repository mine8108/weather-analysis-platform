"""Exercise the real PostgREST query builder against an in-memory HTTP transport."""
import json

import httpx
import pytest
from postgrest import SyncPostgrestClient
from starlette.exceptions import HTTPException

from api.accounts import _cloud, _load
from api.core import Session


ROW = "00000000-0000-0000-0000-000000000001"
COPY = "00000000-0000-0000-0000-000000000002"
OLD = {"id": ROW, "name": "旧文件", "revision": 1,
       "csv_text": "timestamp,temperature\n2026-01-01 00:00,10\n"}


@pytest.fixture
def workspace():
    requests, responses = [], []

    def respond(request):
        requests.append(request)
        return httpx.Response(200, json=responses.pop(0))

    with httpx.Client(transport=httpx.MockTransport(respond), trust_env=False) as http:
        s = Session("owner", client=SyncPostgrestClient("https://example.invalid", http_client=http))
        _load(s, OLD)
        yield s, requests, responses
    assert not responses


def test_legacy_delete_checks_what_the_user_saw_and_detects_stale_rows(workspace, monkeypatch):
    import db
    s, requests, responses = workspace
    monkeypatch.setattr(db, "_user_id", lambda: s.uid)
    monkeypatch.setattr(db, "get_supabase", lambda: s.client)
    cleared = []
    monkeypatch.setattr(db, "invalidate_dataset_cache", cleared.append)
    assert not db.delete_dataset(ROW, expected_revision=True)
    assert not requests
    responses.extend([[], [{"id": ROW}]])
    assert not db.delete_dataset(ROW, expected_revision=1)
    assert db.delete_dataset(ROW, expected_revision=2)
    assert cleared == ["owner", "owner"]
    for revision, req in enumerate(requests, 1):
        assert req.method == "DELETE"
        assert req.url.params["revision"] == f"eq.{revision}"
        assert req.url.params["id"] == f"eq.{ROW}"
        assert req.url.params["user_id"] == "eq.owner"


def test_append_and_list_refresh_cannot_bypass_conflict_but_copy_is_allowed(workspace):
    s, requests, responses = workspace
    s.adopt(s.df.copy(), "追加文件")
    assert "dataset_id" not in s.state
    responses.extend([[{"id": ROW, "revision": 2}], 50, 500])
    listing = _cloud(s, "cloud", {})
    assert listing["items"][0]["conflict"] is True
    assert "csv_text" not in requests[0].url.params["select"]
    assert s.state["cloud_base_version"][ROW] == 1
    body = {"id": ROW, "name": "副本", "workspaceRevision": listing["workspaceRevision"]}
    for action in ("save", "delete"):
        with pytest.raises(HTTPException, match="另存") as exc:
            _cloud(s, action, {**body, "revision": 2})
        assert exc.value.status_code == 409
    assert len(requests) == 3
    responses.append({"ok": False, "error": "版本冲突"})
    with pytest.raises(HTTPException, match="另存"):
        _cloud(s, "save", {**body, "revision": 1})
    assert json.loads(requests[-1].content)["p_expected_revision"] == 1
    responses.append({"ok": True, "id": COPY, "revision": 1})
    assert _cloud(s, "save", {**body, "id": None})["id"] == COPY
    payload = json.loads(requests[-1].content)
    assert payload["p_expected_revision"] is None and payload["p_dataset_id"] is None
    assert s.state["cloud_base_version"] == {ROW: 1, COPY: 1}


def test_conflicting_columns_explain_error_and_preserve_current_data(workspace):
    s, _, _ = workspace
    original = s.df
    with pytest.raises(HTTPException, match="pm25") as exc:
        _load(s, {**OLD, "csv_text": "timestamp,pm25,pm2_5\n2026-01-01,10,20\n"})
    assert exc.value.status_code == 422
    assert s.df is original


def test_previous_only_loads_into_workspace_until_explicit_save(workspace):
    s, requests, responses = workspace
    responses.append([{"id": ROW, "revision": 3, "previous_csv_text": OLD["csv_text"],
                       "previous_name": OLD["name"]}])
    body = {"workspaceRevision": s.revision, "id": ROW, "revision": 3, "name": "恢复"}
    _cloud(s, "load", {**body, "previous": True})
    assert len(requests) == 1 and requests[0].method == "GET"
    params = requests[0].url.params
    assert params["user_id"] == "eq.owner" and params["revision"] == "eq.3"
    assert "previous_csv_text" in params["select"] and s.source == OLD["name"]
    assert s.df.temperature.tolist() == [10]
    assert s.state["cloud_base_version"][ROW] == 3
    with pytest.raises(HTTPException, match="工作区已变更"):
        _cloud(s, "save", body)
    responses.append({"ok": True, "id": ROW, "revision": 4})
    _cloud(s, "save", {**body, "workspaceRevision": s.revision})
    assert json.loads(requests[-1].content)["p_expected_revision"] == 3
    assert s.state["cloud_base_version"][ROW] == 4


@pytest.mark.parametrize("action", ["load", "delete", "save"])
def test_stale_workspace_and_invalid_versions_are_rejected_before_request(workspace, action):
    s, requests, _ = workspace
    body = {"id": ROW, "name": "原文件", "workspaceRevision": s.revision}
    for version in (None, True, 0, "1", 1.5, 2**53):
        with pytest.raises(HTTPException) as exc:
            _cloud(s, action, {**body, "revision": version})
        assert exc.value.status_code == 409
    with pytest.raises(HTTPException, match="工作区已变更"):
        _cloud(s, action, {**body, "revision": 1, "workspaceRevision": 0})
    assert not requests


def test_unopened_target_and_delete_require_exact_version(workspace):
    s, requests, responses = workspace
    body = {"id": COPY, "name": "未打开", "workspaceRevision": s.revision, "revision": 7}
    responses.append({"ok": True, "id": COPY, "revision": 8})
    _cloud(s, "save", body)
    assert json.loads(requests[-1].content)["p_expected_revision"] == 7
    responses.extend([[], [{"id": COPY}]])
    with pytest.raises(HTTPException, match="本次未删除"):
        _cloud(s, "delete", {**body, "revision": 8})
    assert s.state["dataset_id"] == COPY
    _cloud(s, "delete", {**body, "revision": 8})
    assert "dataset_id" not in s.state and COPY not in s.state["cloud_base_version"]
    for request in requests[-2:]:
        assert request.method == "DELETE"
        assert request.url.params["revision"] == "eq.8"
        assert request.url.params["user_id"] == "eq.owner"
        assert request.url.params["id"] == "eq." + COPY
        assert request.url.params["select"] == "id"
