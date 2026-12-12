"""管理员配额与注册失败路径，仅使用模拟客户端。"""
from unittest.mock import MagicMock, Mock

import auth
import db
from modules.admin import panel


def test_zero_quota_and_targeted_cache_invalidation(monkeypatch):
    client = Mock()
    client.rpc.return_value.execute.return_value.data = 0
    monkeypatch.setattr(db, "get_supabase", lambda: client)
    assert db._scalar_rpc("get_storage_quota", 10485760, "u1") == 0
    for name in ("get_storage_usage_bytes", "get_storage_quota_bytes", "list_datasets"):
        monkeypatch.setattr(db, name, Mock())
    db.invalidate_dataset_cache("u1")
    db.get_storage_usage_bytes.clear.assert_called_once_with("u1")
    db.list_datasets.clear.assert_called_once_with("u1")
    db.get_storage_quota_bytes.clear.assert_not_called()


def test_quota_controls_use_selected_user_and_real_values(monkeypatch):
    client, ui = Mock(), MagicMock()
    monkeypatch.setattr(panel, "st", ui)
    ui.columns.return_value = (MagicMock(), MagicMock())
    ui.button.return_value = False
    client.rpc.return_value.execute.return_value.data = 0
    profile = client.table.return_value.select.return_value.eq.return_value
    profile.execute.return_value.data = [
        dict(storage_quota_bytes=0, vision_calls_per_day=0,
             vision_tokens_per_day=0, outbound_calls_per_day=0)
    ]
    for uid in ("u1", "u2"):
        ui.reset_mock()
        panel._render_user_quotas(client, uid)
        inputs = ui.number_input.call_args_list
        assert len(inputs) == 4
        assert all(c.kwargs["value"] == 0 and c.kwargs["key"].endswith(uid) for c in inputs)
        assert all(c.kwargs["key"].endswith(uid) for c in ui.button.call_args_list)

    ui.reset_mock()
    client.rpc.return_value.execute.side_effect = TimeoutError
    panel._render_user_quotas(client, "u1")
    assert all("quota_save" not in c.kwargs["key"] for c in ui.button.call_args_list)
    ui.reset_mock()
    profile.execute.return_value.data = []
    panel._render_user_quotas(client, "u1")
    ui.button.assert_not_called()
    client.table.return_value.update.assert_not_called()


def test_storage_quota_only_cleared_after_successful_write(monkeypatch):
    client = Mock()
    monkeypatch.setattr(panel, "st", Mock())
    monkeypatch.setattr(panel, "_audit_admin", Mock())
    monkeypatch.setattr(db, "get_storage_quota_bytes", Mock())
    update = client.table.return_value.update.return_value.eq.return_value
    for rows in ([], [{"user_id": "u1"}]):
        update.execute.return_value.data = rows
        panel._save_quota(client, "u1", {"storage_quota_bytes": 0},
                          "quota.storage.update", {"mb": 0})
        if not rows:
            panel._audit_admin.assert_not_called()
            db.get_storage_quota_bytes.clear.assert_not_called()
    panel._audit_admin.assert_called_once()
    db.get_storage_quota_bytes.clear.assert_called_once_with("u1")


def test_failed_account_rollback_keeps_invite_claim(monkeypatch, caplog):
    client = Mock()
    monkeypatch.setattr(auth, "st", Mock(session_state={}))
    monkeypatch.setattr(auth, "get_supabase_admin", lambda: client)
    client.auth.admin.create_user.return_value.user.id = "uid-test"
    client.auth.admin.delete_user.side_effect = TimeoutError
    client.rpc.return_value.execute.side_effect = [Mock(data=True), Mock(data=False)]
    auth._register_with_invite(client, "u@example.invalid", "test", "TESTCODE")
    assert [c.args[0] for c in client.rpc.call_args_list] == ["claim_invite_code", "consume_invite_code"]
    assert "待核实" in auth.st.session_state["auth_error"]
    assert "uid-test" in caplog.text and "TESTCODE" not in caplog.text
    client.auth.sign_in_with_password.assert_not_called()
