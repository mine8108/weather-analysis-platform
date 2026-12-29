"""Vision profiles and durable, single-submission OpenAI background jobs.

Images remain in memory. Journals contain response IDs, visible reports and usage,
never credentials, image bytes or internal reasoning text. Retrieval never generates.
"""
from __future__ import annotations

import hashlib
from contextlib import contextmanager
from functools import wraps
import json
import os
from pathlib import Path
import re
import threading
import time
import weakref

import requests

from modules.vision_transport import DEEPSEEK_MODEL, DEFAULT_BASE_URL, rejection_message

ROOT = Path(__file__).resolve().parents[1]
PROFILES = {
    "deepseek": {"label": "DeepSeek Flash（默认）", "model": DEEPSEEK_MODEL, "reasoning_effort": "native"},
    "astra": {"label": "GPT-6.3 Astra", "model": "gpt-6.3-astra", "reasoning_effort": "high"},
}
DEFAULT_PROFILE = "deepseek"
# Old response IDs can still be retrieved with the original OpenAI model and endpoint.
_RETIRED_MODELS = {"terra": "gpt-6.1-terra", "sol": "gpt-6.1-sol"}
OUTPUT_CAP = 32768
WAIT_SECONDS = 180
POLL_FAILURE_LIMIT = 3
ACTIVE_STATES = {"reserved", "submitting", "queued", "in_progress", "unknown"}
RESPONSE_ID = re.compile(r"resp_[A-Za-z0-9_-]{1,200}\Z")

_owner_locks = weakref.WeakValueDictionary()
_owner_lock_guard = threading.Lock()


@contextmanager
def owner_guard(owner):
    """Serialise this account's journal updates across browser sessions in one worker."""
    with _owner_lock_guard:
        lock = _owner_locks.setdefault(str(owner), threading.RLock())
    with lock:
        yield


def _guarded(method):
    @wraps(method)
    def run(self, owner, *args, **kwargs):
        with owner_guard(owner):
            return method(self, owner, *args, **kwargs)
    return run


class SubmissionNotStarted(Exception):
    """The initial checkpoint failed before any provider request could be sent."""


def can_stop_tracking(job):
    if job.get("acknowledged") or job["status"] not in ACTIVE_STATES:
        return False
    return (job["status"] == "unknown"
            or job.get("poll_failures", 0) >= POLL_FAILURE_LIMIT
            or time.time() - job["created_at"] >= WAIT_SECONDS)


def minimum_budget(images, profile, prompt):
    """Cover the same input estimate and margin as quota_budget, plus positive output."""
    from modules.chart_core import SAFETY_MARGIN_TOKENS, estimate_image_tokens
    return estimate_image_tokens(images, profile) + len(prompt.encode("utf-8")) + 800 + SAFETY_MARGIN_TOKENS + 1


def output_budget(reservation, minimum):
    """The minimum already includes one output token."""
    return min(OUTPUT_CAP, max(0, reservation["reserved_tokens"] - minimum + 1))


def budget_preview(images):
    """Allow local note edits to update the estimate without sending draft notes."""
    prompt = build_prompt(images)
    extra = len(build_prompt(images, "a").encode()) - len(prompt.encode()) - 1
    return {"minimumBudget": {key: minimum_budget(images, key, prompt) for key in PROFILES},
            "notePrefixBytes": extra}


def resolve_config(profile=DEFAULT_PROFILE, secret_getter=None, env_path=None, *, for_poll=False):
    spec = PROFILES.get(profile)
    if for_poll and profile in _RETIRED_MODELS:
        spec = {"model": _RETIRED_MODELS[profile]}
    if not spec:
        raise ValueError("未知读图模型选项")
    def setting(name):
        value = os.environ.get(name, "")
        if not value and secret_getter:
            value = secret_getter(name, "")
        return str(value or "").strip()
    def local_value(name):
        if env_path is False:
            return ""
        path = Path(env_path) if env_path is not None else ROOT / ".env.local"
        if path.is_file() and not path.is_symlink():
            for line in path.read_text(encoding="utf-8-sig").splitlines():
                field, sep, value = line.partition("=")
                if sep and field.strip() == name:
                    return value.strip().strip("\"'")
        return ""
    if profile == "deepseek":
        key = setting("DEEPSEEK_API_KEY") or local_value("DEEPSEEK_API_KEY")
        if not key:
            return None
        return {**spec, "profile": profile, "api_key": key, "base_url": DEFAULT_BASE_URL,
                "api_format": "chat_completions", "output_cap": OUTPUT_CAP, "stream": True,
                "read_timeout_seconds": WAIT_SECONDS}
    key = setting("OPENAI_API_KEY") or local_value("OPENAI_API_KEY")
    if not key:
        return None
    base_url = setting("OPENAI_BASE_URL") or "https://api.openai.com/v1"
    if not base_url.startswith("https://"):
        raise ValueError("OpenAI 服务地址必须使用 HTTPS")
    return {**spec, "profile": profile, "api_key": key,
            "base_url": base_url.rstrip("/"), "api_format": "responses_background",
            "output_cap": OUTPUT_CAP, "read_timeout_seconds": WAIT_SECONDS}


def report_schema(image_count):
    from modules.ai_report_model import SECTION_TITLES
    string = {"type": "string"}
    def obj(properties):
        return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}
    def arr(item, minimum=0, maximum=8):
        return {"type": "array", "items": item, "minItems": minimum, "maxItems": maximum}
    return obj({
        "schema_version": {"type": "integer", "enum": [1]},
        "findings": arr(obj({"id": string, "text": string,
            "kind": {"type": "string", "enum": ["visible", "conditional"]},
            "evidence_ids": arr(string, 1), "limitation_ids": arr(string)}), 1, 3),
        "evidence": arr(obj({"id": string, "image_id": {"type": "string", "enum": [f"img_{i+1}" for i in range(image_count)]},
            "location": string, "feature": string}), 1, 8),
        "limitations": arr(obj({"id": string, "missing": string, "impact": string, "next_input": string}), 1, 4),
        "sections": arr(obj({"title": {"type": "string", "enum": list(SECTION_TITLES)}, "body": string}), 6, 6),
    })


def build_prompt(images, note=""):
    from modules.chart_core import build_chart_prompt
    return build_chart_prompt(images, note) + (
        "\n六段 sections 的 body 合计控制在800—2000字。以去除空白后的Unicode字符数计算，"
        "含标点、数字和字母，不计标题、JSON键名、findings、evidence和limitations。"
        "图中不可判读的信息如实说明，不编造数值或为凑字数重复。"
    )


def _count(value):
    return type(value) is int and value >= 0


def normalize_usage(native):
    if not isinstance(native, dict):
        return {}
    a, b = native.get("input_tokens"), native.get("output_tokens")
    if not (_count(a) and _count(b)):
        return {}
    total = native.get("total_tokens", a + b)
    if not _count(total) or total != a + b:
        return {}
    details = native.get("output_tokens_details") or {}
    if not isinstance(details, dict):
        return {}
    reasoning = details.get("reasoning_tokens", 0)
    if not _count(reasoning) or reasoning > b:
        return {}
    return {"prompt": a, "completion": b, "reasoning": reasoning, "total": total}


def _read_response(response):
    if not 200 <= response.status_code < 300:
        raise ValueError(f"服务返回 HTTP {response.status_code}")
    if len(response.content) > 2 * 1024 * 1024:
        raise ValueError("模型响应超过接收上限")
    data = response.json()
    if not isinstance(data, dict) or not RESPONSE_ID.fullmatch(str(data.get("id", ""))):
        raise ValueError("模型返回的任务编号无效")
    if data.get("status") not in {"queued", "in_progress", "completed", "incomplete", "failed", "cancelled"}:
        raise ValueError("模型返回的任务状态无效")
    return data


def _apply_response(job, data):
    if job.get("response_id") and data["id"] != job["response_id"]:
        raise ValueError("返回的任务编号与原请求不一致")
    job.update(response_id=data["id"], status=data["status"], updated_at=time.time(), last_error="", poll_failures=0)
    if job["status"] in {"completed", "incomplete", "failed", "cancelled"}:
        # A progress update may contain partial usage. Only a final count can settle the job.
        job["usage"] = normalize_usage(data.get("usage"))
        job["text"] = "\n".join(
            p["text"] for item in data.get("output", []) if isinstance(item, dict) and item.get("type") == "message"
            for p in item.get("content", []) if isinstance(p, dict) and p.get("type") == "output_text" and isinstance(p.get("text"), str)
        ).strip()
        from modules.ai_report_model import decode_report
        report = decode_report(job["text"], job["sources"])
        count = len(re.sub(r"\s+", "", "".join(s["body"] for s in report["sections"]))) if report["structured"] else None
        job["body_chars"] = count
        job["output_contract"] = ("truncated" if job["status"] == "incomplete" else
            "response_failed" if job["status"] != "completed" else
            "invalid_structure" if not report["structured"] else
            "body_length_failed" if not 800 <= count <= 2000 else "ok")
    return job


class JobStore:
    """Owner-isolated journals; exclusive creation happens before the one POST."""
    def __init__(self, root=None):
        self.root = Path(root) if root is not None else ROOT / ".vision-jobs"

    def _path(self, owner, call_id):
        if not owner or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", str(call_id)):
            raise ValueError("缺少有效的用户或调用标识")
        owner_hash = hashlib.sha256(str(owner).encode()).hexdigest()
        return self.root / owner_hash / (str(call_id) + ".json")

    @_guarded
    def load(self, owner, call_id):
        data = json.loads(self._path(owner, call_id).read_text(encoding="utf-8"))
        if data.get("owner_hash") != hashlib.sha256(str(owner).encode()).hexdigest() or data.get("call_id") != str(call_id):
            raise ValueError("任务归属不一致")
        return data

    @_guarded
    def save(self, owner, job):
        path = self._path(owner, job["call_id"])
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(f".{os.getpid()}.tmp")
        with temp.open("w", encoding="utf-8") as f:
            json.dump(job, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, path)

    @_guarded
    def waiting(self, owner):
        if not owner:
            return []
        folder = self._path(owner, "index").parent
        jobs = [self.load(owner, p.stem) for p in folder.glob("*.json")]
        return sorted([j for j in jobs if not j.get("acknowledged") or not j.get("settled")],
                      key=lambda j: j["created_at"], reverse=True)

    @_guarded
    def submit(self, owner, call_id, cfg, prompt, images, max_tokens, fingerprint):
        from modules.ai_report_model import freeze_images
        from modules.vision_transport import _VISION_SYSTEM_PROMPT
        from modules.chart_core import image_to_data_url
        if cfg["profile"] not in PROFILES or cfg["api_format"] != "responses_background":
            raise ValueError("所选模型不支持新建后台任务")
        cap = min(int(max_tokens), OUTPUT_CAP)
        if cap <= 0 or not 1 <= len(images) <= 5:
            raise ValueError("本次输出预算或图片数量无效")
        path = self._path(owner, call_id)
        job = {"call_id": str(call_id), "owner_hash": path.parent.name, "profile": cfg["profile"],
               "model": cfg["model"], "reasoning_effort": cfg["reasoning_effort"], "base_url": cfg["base_url"],
               "output_cap": cap, "created_at": time.time(), "updated_at": time.time(), "status": "submitting",
               "response_id": None, "usage": {}, "settled": False, "usage_recorded": False,
               "fingerprint": fingerprint, "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest(),
               "sources": [{k: v for k, v in i.items() if k != "data_bytes"} for i in freeze_images(images)]}
        payload = {"model": cfg["model"], "background": True, "store": True,
                   "max_output_tokens": cap, "reasoning": {"effort": cfg["reasoning_effort"]},
                   "text": {"format": {"type": "json_schema", "name": "weather_chart_report", "strict": True,
                                        "schema": report_schema(len(images))}},
                   "input": [{"role": "system", "content": _VISION_SYSTEM_PROMPT},
                     {"role": "user", "content": [{"type": "input_text", "text": prompt}] +
                      [{"type": "input_image", "image_url": image_to_data_url(i["data_bytes"], i["mime"])} for i in images]}]}
        # An existing journal may already represent a paid request. Never refund
        # or resubmit that ID. A failed first write cannot have sent a request.
        created = False
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("x", encoding="utf-8") as f:
                created = True
                json.dump(job, f, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
        except FileExistsError:
            if path.is_file():
                raise
            raise SubmissionNotStarted() from None
        except (OSError, ValueError, TypeError):
            if created:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
            raise SubmissionNotStarted() from None
        try:
            response = requests.post(cfg["base_url"] + "/responses",
                headers={"Authorization": "Bearer " + cfg["api_key"]}, json=payload,
                timeout=(10, WAIT_SECONDS), allow_redirects=False)
            job["request_id"] = response.headers.get("x-request-id", "")[:160]
            if reason := rejection_message(response.status_code):
                # An explicit rejection has no response ID to poll. Usage stays unknown.
                job.update(status="failed", failure_notice=reason, updated_at=time.time())
                self.save(owner, job)
                return job
            data = _read_response(response)
            # Persist the response ID before interpretation of usage or visible output.
            job["response_id"] = data["id"]
            job["status"] = data["status"]
            self.save(owner, job)
            _apply_response(job, data)
        except Exception as exc:
            job["status"] = "unknown" if not job.get("response_id") else job["status"]
            job["last_error"] = type(exc).__name__  # No provider body, credentials or exception text.
        self.save(owner, job)
        return job

    @_guarded
    def stop_tracking(self, owner, call_id):
        """Record the explicit decision before settlement. Never cancel upstream."""
        job = self.load(owner, call_id)
        if not can_stop_tracking(job):
            raise ValueError("任务状态已变更，暂不能结束追踪。")
        job.update(status="tracking_ended", usage={}, updated_at=time.time(),
                   failure_notice="已结束本地追踪。服务商的任务可能仍在运行，工作台不会再取回该任务。")
        self.save(owner, job)
        return job

    @_guarded
    def poll(self, owner, call_id, cfg):
        job = self.load(owner, call_id)
        if job["status"] not in ACTIVE_STATES or job.get("acknowledged") or not job.get("response_id"):
            return job
        try:
            if (not cfg or not RESPONSE_ID.fullmatch(job["response_id"]) or cfg["model"] != job["model"]
                    or cfg["base_url"] != job["base_url"]):
                raise ValueError("任务配置或编号不一致")
            response = requests.get(job["base_url"] + "/responses/" + job["response_id"],
                headers={"Authorization": "Bearer " + cfg["api_key"]}, timeout=(10, 20), allow_redirects=False)
            _apply_response(job, _read_response(response))
        except Exception as exc:
            job["last_error"] = type(exc).__name__
            job["poll_failures"] = job.get("poll_failures", 0) + 1
        self.save(owner, job)
        return job
