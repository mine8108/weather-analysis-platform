"""Per-browser state and small, UI-independent adapters shared by API routes."""
from __future__ import annotations

import asyncio
import datetime as dt
import math
import os
import time
import tomllib
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import quote

import numpy as np
import pandas as pd
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse, Response

ROOT = Path(__file__).resolve().parents[1]
_UNDO_MAX_BYTES = 4 * 1024 * 1024


@lru_cache(maxsize=1)
def _settings():
    path = ROOT / ".streamlit" / "secrets.toml"
    return tomllib.loads(path.read_text(encoding="utf-8-sig")) if path.is_file() else {}


def secret(name, default=None):
    return os.environ.get(name) or _settings().get(name, default)


def _jsonable(x):
    if x is None or x is pd.NA or x is pd.NaT:
        return None
    if isinstance(x, (dt.date, dt.time)):
        return x.isoformat()
    if isinstance(x, np.generic):
        return _jsonable(x.item())
    if isinstance(x, float) and not math.isfinite(x):
        return None
    if isinstance(x, pd.DataFrame):
        x = x.to_dict("records")
    if isinstance(x, (np.ndarray, pd.Series, pd.Index)):
        x = x.tolist()
    if isinstance(x, (list, tuple)):
        return [_jsonable(v) for v in x]
    if isinstance(x, dict):
        return {str(k): _jsonable(v) for k, v in x.items()}
    return x


def json_response(data, status_code=200):
    return JSONResponse(_jsonable(data), status_code=status_code)


def download(content: bytes, filename: str, media_type: str):
    name = quote(Path(filename).name, safe="")
    return Response(content, media_type=media_type,
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{name}"})


@dataclass
class Session:
    uid: str = ""
    email: str = ""
    client: Any = None
    admin: Any = None
    offline: bool = False
    df: pd.DataFrame | None = None
    source: str = ""
    state: dict = field(default_factory=dict)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    touched: float = field(default_factory=time.monotonic)
    checked: float = 0
    unlocked_until: float = 0
    revision: int = 0

    def adopt(self, df, source, *, remember=True):
        if df is None or df.empty:
            raise HTTPException(400, "数据集为空。")
        # Imported frames are replaced, never edited in place. Retain at most
        # one small frame in this session, separate from cloud save targets.
        self.state.pop("obs_previous", None)
        if remember and self.df is not None and self.state.get("obs_can_remember", False):
            self.state["obs_previous"] = (self.df, self.source, self.state.get("obs_method"))
        self.df, self.source = df, str(source or "当前数据")[:200]
        self.state["obs_can_remember"] = int(df.memory_usage(index=True, deep=True).sum()) <= _UNDO_MAX_BYTES
        self.revision += 1
        for key in ("_warn_fp", "_analysis_result", "report_data", "_report_fp",
                    "dataset_id", "obs_method", "obs_preview", "_filter_date_range", "warnings_list", "quality_score"):
            self.state.pop(key, None)
        history = self.state.setdefault("history", [])
        history.append({"source": self.source, "rows": len(df),
                        "time": dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).strftime("%H:%M")})
        del history[:-10]

    def summary(self):
        dataset = None
        if self.df is not None:
            df = self.df
            dates = pd.to_datetime(df["timestamp"], errors="coerce").dropna() if "timestamp" in df else None
            valid = dates is not None and not dates.empty
            dataset = {"source": self.source, "rows": len(df), "columns": list(df.columns),
                       "canRemember": self.state.get("obs_can_remember", False),
                       "missingTime": len(df) - len(dates) if dates is not None else 0,
                       "start": dates.min().date() if valid else None,
                       "end": dates.max().date() if valid else None}
            if "obs_previous" in self.state:
                previous, source, _ = self.state["obs_previous"]
                dataset["previous"] = {"source": source, "rows": len(previous)}
        theme = self.state.get("metadata", {}).get("theme")
        return {"user": {"id": self.uid, "email": self.email} if self.uid else None,
                "dataset": dataset, "revision": self.revision, "offline": self.offline,
                "theme": "dark" if theme == "dark" else "light",
                "history": self.state.get("history", []), "admin": self.unlocked_until > time.monotonic()}


def reserve_outbound(session):
    if not session.client or session.offline:
        raise HTTPException(503, "在线数据需要连接 Supabase 并登录。")
    try:
        result = session.client.rpc("begin_outbound_call", {}).execute().data
    except Exception:
        raise HTTPException(503, "暂时无法核对外部请求配额，请稍后重试。") from None
    if not isinstance(result, dict) or result.get("ok") is not True:
        raise HTTPException(503, "外部请求配额服务返回异常。")
    if result.get("allowed") is not True:
        raise HTTPException(429, "当日外部请求配额已用完，次日零点重置。")
    return result
