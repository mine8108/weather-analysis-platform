"""Local one-step recovery is independent of cloud revisions and never crosses a reset."""
import asyncio
import json
from types import SimpleNamespace

import pandas as pd
import pytest
from starlette.exceptions import HTTPException

from api import accounts, core, observations
from modules import dataset


def _upload(s, name, content, column=""):
    observations._import(s, dict(kind="file", content=content.encode(), filename=name, column=column))


def _undo(s, revision):
    return observations._import(s, dict(kind="undo", expectedRevision=revision))


def test_restore_preserves_original_untimed_rows_and_invalidates_derived_state():
    s = core.Session(offline=True)
    _upload(s, "原表.csv", "temperature\n10\n11\n12\n13\n")
    original = s.df.copy()
    s.state["dataset_id"] = "old"
    s.state["cloud_base_version"] = {"old": 7}
    rows = [dict(timestamp="2026-07-01T15:00", temperature=14)]
    observations._import(s, dict(kind="manual", rows=rows, append=True, expectedRevision=1))
    s.state["obs_preview"] = {"token": "discard"}
    s.state["dataset_id"] = "new"
    info = s.summary()["dataset"]
    assert info["rows"] == 5 and info["missingTime"] == 4
    assert info["previous"] == {"source": "原表.csv", "rows": 4}
    for old in [None, False, 1, 9]:
        with pytest.raises(HTTPException, match="工作区") as err:
            _undo(s, old)
        assert err.value.status_code == 409 and len(s.df) == 5
    restored = json.loads(_undo(s, 2).body)
    assert restored["rows"] == 4 and "未识别时间" in restored["method"]
    pd.testing.assert_frame_equal(s.df, original)
    assert s.revision == 3 and "dataset_id" not in s.state and "obs_preview" not in s.state
    assert s.state["cloud_base_version"] == {"old": 7}
    with pytest.raises(HTTPException, match="工作区"):
        _undo(s, 3)


def test_only_last_version_is_recoverable_and_time_basis_survives():
    s = core.Session(offline=True)
    _upload(s, "A.csv", "temperature\n1\n2\n")
    _upload(s, "B.csv", "temperature\n3\n4\n", "__sequence__")
    _upload(s, "C.csv", "temperature\n5\n6\n")
    assert "previous" not in core.Session(offline=True, df=s.df).summary()["dataset"]
    _undo(s, s.revision)
    assert list(s.df.temperature) == [3, 4] and dataset.time_note(s.df)
    assert "previous" not in s.summary()["dataset"]


def test_no_retained_frame_over_memory_budget(monkeypatch):
    monkeypatch.setattr(core, "_UNDO_MAX_BYTES", 1)
    s = core.Session(offline=True)
    _upload(s, "A.csv", "temperature\n20\n")
    assert not s.summary()["dataset"]["canRemember"]
    _upload(s, "B.csv", "temperature\n30\n")
    assert "obs_previous" not in s.state


def test_reset_discards_recoverable_frame():
    s = core.Session(offline=True)
    _upload(s, "A.csv", "temperature\n20\n")
    _upload(s, "B.csv", "temperature\n21\n")
    assert "obs_previous" in s.state

    async def body():
        return {"tab": "import"}

    request = SimpleNamespace(state=SimpleNamespace(session=s, local_preview=True),
                              url=SimpleNamespace(path="/api/reset"), json=body)
    asyncio.run(accounts.account(request))
    assert s.df is None and "obs_previous" not in s.state
    with pytest.raises(HTTPException):
        _undo(s, s.revision)
