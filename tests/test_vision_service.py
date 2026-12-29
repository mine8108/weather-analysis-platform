"""Offline tests of selected profiles, single-submission jobs and the workbench UI."""
import io
import json
from unittest.mock import Mock

from PIL import Image
import pytest
import requests

from modules import vision_service as svc
from modules import chart_reader, ai_narrative
from modules.ai_report_model import SECTION_TITLES


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "offline-test-key")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-deepseek-key")
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    monkeypatch.setattr(requests.Session, "request", Mock(side_effect=AssertionError("Real HTTP blocked in offline test")))


@pytest.fixture
def images():
    b = io.BytesIO()
    Image.new("RGB", (500, 320), "white").save(b, format="PNG")
    return [chart_reader.process_image(b.getvalue(), "weather.png")]


def visible_text(chars=900, invalid_ref=False):
    return json.dumps({"schema_version": 1,
        "findings": [{"id": "F1", "text": "可见标注", "kind": "visible", "evidence_ids": ["bad" if invalid_ref else "E1"], "limitation_ids": []}],
        "evidence": [{"id": "E1", "image_id": "img_1", "location": "左上", "feature": "标题"}],
        "limitations": [{"id": "L1", "missing": "时效", "impact": "不能预测", "next_input": "时次"}],
        "sections": [{"title": t, "body": "测" * (chars // 6 + (i < chars % 6))} for i, t in enumerate(SECTION_TITLES)]}, ensure_ascii=False)


class Response:
    status_code = 200
    headers = {"x-request-id": "offline-request"}
    def __init__(self, status="queued", text=None, response_id="resp_offline", usage=None):
        self.data = {"id": response_id, "status": status,
            "output": [{"type": "reasoning", "content": [{"text": "INTERNAL_REASONING_NEVER_STORE"}]},
                       {"type": "message", "content": [{"type": "output_text", "text": text or ""}]}],
            "usage": usage}
        self.content = json.dumps(self.data).encode()
    def json(self): return self.data


def completed(chars=900, invalid_ref=False, status="completed"):
    return Response(status, visible_text(chars, invalid_ref), usage={"input_tokens": 100, "output_tokens": 200,
        "total_tokens": 300, "output_tokens_details": {"reasoning_tokens": 120}})


def test_astra_maps_to_exact_model_and_effort():
    cfg = ai_narrative.resolve_vision_config(profile="astra")
    assert (cfg["model"], cfg["reasoning_effort"], cfg["output_cap"]) == ("gpt-6.3-astra", "high", 32768)
    assert cfg["base_url"] == "https://api.openai.com/v1" and cfg["read_timeout_seconds"] == 180


def test_credentials_never_fall_back_to_other_providers(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY")
    monkeypatch.delenv("DEEPSEEK_API_KEY")
    old = {"LLM_VISION_MODEL": "qwen3.8-flash", "LLM_VISION_API_KEY": "old-key",
           "QWEN_VISION_API_KEY": "old-key", "BASELINE_VISION_API_KEY": "old-key", "LLM_API_KEY": "text-only"}
    for profile, other in [("astra", "DEEPSEEK_API_KEY"), ("deepseek", "OPENAI_API_KEY")]:
        assert svc.resolve_config(profile, secret_getter={**old, other: "other-key"}.get, env_path=False) is None
    path = tmp_path / ".env.local"
    path.write_text("OPENAI_API_KEY=local-test-key\nDEEPSEEK_API_KEY=local-deepseek\n")
    assert svc.resolve_config("astra", env_path=path)["api_key"] == "local-test-key"
    assert svc.resolve_config("deepseek", env_path=path)["api_key"] == "local-deepseek"
    assert svc.resolve_config("astra", secret_getter={"OPENAI_API_KEY": "secret-test-key"}.get, env_path=path)["api_key"] == "secret-test-key"


def test_submission_is_reserved_durably_and_never_repeated(tmp_path, monkeypatch, images):
    store, calls = svc.JobStore(tmp_path), []
    cfg = svc.resolve_config("astra")
    def post(url, **kwargs):
        calls.append(kwargs["json"])
        job = store.load("u1", "call1")
        assert job["status"] == "submitting"
        assert "api_key" not in job and "data_bytes" not in json.dumps(job)
        assert kwargs["timeout"] == (10, 180) and kwargs["allow_redirects"] is False
        assert url == "https://api.openai.com/v1/responses"
        return Response()
    monkeypatch.setattr(requests, "post", post)
    store.submit("u1", "call1", cfg, svc.build_prompt(images), images, 60000, "fp")
    with pytest.raises(FileExistsError):
        store.submit("u1", "call1", cfg, svc.build_prompt(images), images, 60000, "fp")
    assert len(calls) == 1
    payload = calls[0]
    assert payload["model"] == cfg["model"] and payload["reasoning"] == {"effort": cfg["reasoning_effort"]}
    assert payload["max_output_tokens"] == 32768 and "temperature" not in payload and "max_tokens" not in payload
    assert payload["text"]["format"]["strict"] and payload["text"]["format"]["type"] == "json_schema"
    assert payload["input"][1]["content"][1]["type"] == "input_image"
    assert "offline-test-key" not in next(tmp_path.rglob("*.json")).read_text(encoding="utf-8")
    assert "INTERNAL_REASONING_NEVER_STORE" not in next(tmp_path.rglob("*.json")).read_text(encoding="utf-8")


def test_restart_retrieves_same_response_after_temporary_get_error(tmp_path, monkeypatch, images):
    post = Mock(return_value=Response())
    monkeypatch.setattr(requests, "post", post)
    store = svc.JobStore(tmp_path)
    cfg = svc.resolve_config("astra")
    store.submit("u1", "call1", cfg, svc.build_prompt(images), images, 2000, "fp")
    restored = svc.JobStore(tmp_path)
    assert restored.waiting("u1")[0]["response_id"] == "resp_offline"
    get = Mock(side_effect=[requests.exceptions.SSLError("offline-test-key must not leak"), completed()])
    monkeypatch.setattr(requests, "get", get)
    assert restored.poll("u1", "call1", cfg)["status"] == "queued"
    job = restored.poll("u1", "call1", cfg)
    assert job["status"] == "completed" and job["output_contract"] == "ok"
    assert job["usage"] == {"prompt": 100, "completion": 200, "reasoning": 120, "total": 300}
    restored.poll("u1", "call1", cfg)
    assert post.call_count == 1 and get.call_count == 2
    assert "INTERNAL_REASONING_NEVER_STORE" not in next(tmp_path.rglob("*.json")).read_text(encoding="utf-8")
    with pytest.raises(FileNotFoundError): restored.load("other-user", "call1")
    with pytest.raises(ValueError): restored.load("u1", "../call1")


def test_unknown_submission_retains_job_without_resubmitting(tmp_path, monkeypatch, images):
    monkeypatch.setattr(requests, "post", Mock(side_effect=requests.Timeout("offline-test-key")))
    store = svc.JobStore(tmp_path)
    job = store.submit("u1", "call1", svc.resolve_config("astra"), svc.build_prompt(images), images, 2000, "fp")
    assert job["status"] == "unknown" and job["usage"] == {} and not job["settled"]
    assert store.waiting("u1") and "offline-test-key" not in next(tmp_path.rglob("*.json")).read_text(encoding="utf-8")
    assert store.poll("u1", "call1", svc.resolve_config("astra"))["response_id"] is None


@pytest.mark.parametrize("chars,invalid_ref,status,contract", [
    (799,False,"completed","body_length_failed"), (800,False,"completed","ok"),
    (2000,False,"completed","ok"), (2001,False,"completed","body_length_failed"),
    (900,True,"completed","invalid_structure"), (900,False,"incomplete","truncated"),
    (900,False,"failed","response_failed")])
def test_output_validation_preserves_known_usage_without_paid_repair(tmp_path, monkeypatch, images, chars, invalid_ref, status, contract):
    post = Mock(return_value=completed(chars, invalid_ref, status))
    monkeypatch.setattr(requests, "post", post)
    job = svc.JobStore(tmp_path).submit("u1", "call1", svc.resolve_config("astra"), svc.build_prompt(images), images, 3000, "fp")
    assert job["output_contract"] == contract and job["usage"]["total"] == 300
    assert post.call_count == 1


@pytest.mark.parametrize("usage", [None, {}, {"input_tokens": 100}, {"input_tokens": True, "output_tokens": 2},
    {"input_tokens": 1, "output_tokens": 2, "total_tokens": 5},
    {"input_tokens": 1, "output_tokens": 2, "output_tokens_details": {"reasoning_tokens": 3}}])
def test_missing_or_inconsistent_usage_stays_unknown(usage):
    assert svc.normalize_usage(usage) == {}


def test_ui_selection_generation_retrieval_and_render_do_not_duplicate_calls(tmp_path, monkeypatch, images):
    import db
    from streamlit.testing.v1 import AppTest
    original_store = svc.JobStore
    monkeypatch.setattr(svc, "JobStore", lambda: original_store(tmp_path))
    monkeypatch.setattr(db, "get_vision_quota", lambda: {"tokens_limit": 80000, "tokens_used": 0, "calls_limit": 10, "calls_used": 0, "calls_remaining": 10, "tokens_remaining": 80000})
    begin = Mock(return_value={"allowed": True, "call_id": "ui-call", "reserved_tokens": 80000})
    settle = Mock(return_value={"ok": True})
    monkeypatch.setattr(db, "begin_vision_call", begin)
    monkeypatch.setattr(db, "record_vision_usage", settle)
    post = Mock(return_value=Response())
    get = Mock(return_value=Response())
    monkeypatch.setattr(requests, "post", post)
    monkeypatch.setattr(requests, "get", get)
    at = AppTest.from_string("from modules.chart_reader import render_chart_reader_tab\nrender_chart_reader_tab()", default_timeout=30)
    at.session_state["auth_user"] = {"id": "u1"}
    at.session_state["chart_reader_images"] = images
    at.run()
    assert not at.exception
    selector = at.selectbox(key="chart_reader_model_profile")
    assert selector.value == "deepseek" and selector.options == ["DeepSeek Flash（默认）", "GPT-6.3 Astra"]
    selector.select("astra").run()
    assert post.call_count == 0 and begin.call_count == 0
    at.button(key="chart_reader_generate").click().run()
    assert not at.exception and post.call_count == 1 and begin.call_count == 1
    assert post.call_args.kwargs["json"]["model"] == svc.PROFILES["astra"]["model"]
    assert at.button(key="chart_reader_generate").disabled
    at.selectbox(key="chart_reader_model_profile").select("deepseek").run()
    get.return_value = completed()
    at.button(key="chart_reader_poll_job").click().run()
    assert not at.exception
    assert svc.PROFILES["astra"]["model"] in at.session_state["chart_reader_meta"]["scope"]
    assert at.session_state["chart_reader_result"]["structured"]
    assert at.session_state["chart_reader_usage_total"]["total"] == 300
    assert at.session_state["chart_reader_report_images"][0]["data_bytes"] == images[0]["data_bytes"]
    gets = get.call_count
    at.run()
    assert post.call_count == 1 and get.call_count == gets and settle.call_count == 1
    assert not at.exception


def test_denied_quota_prevents_any_generation(tmp_path, monkeypatch, images):
    import db
    import streamlit as st
    original_store = svc.JobStore
    monkeypatch.setattr(svc, "JobStore", lambda: original_store(tmp_path))
    monkeypatch.setattr(st, "session_state", {"auth_user": {"id": "u1"}})
    monkeypatch.setattr(st, "error", Mock())
    monkeypatch.setattr(db, "begin_vision_call", lambda min_tokens: None)
    post = Mock(side_effect=AssertionError("No paid request without a reservation"))
    monkeypatch.setattr(requests, "post", post)
    chart_reader._generate(svc.resolve_config("astra"), images, "")
    assert post.call_count == 0


def test_deepseek_is_default_and_uses_independent_credentials():
    cfg = svc.resolve_config()
    assert svc.DEFAULT_PROFILE == "deepseek"
    assert cfg["model"] == "deepseek-flash" and cfg["api_key"] == "offline-deepseek-key"
    assert cfg["base_url"] == "https://api.deepseek.com"
    assert cfg["api_format"] == "chat_completions" and cfg["stream"]
    assert chart_reader.estimate_image_tokens([{"width": 1600, "height": 1600}] * 5, "deepseek") == 5120
    assert svc.resolve_config("astra")["api_key"] == "offline-test-key"


class DeepSeekResponse:
    status_code = 200
    text = ""
    def __init__(self, finish="stop", end=True): self.finish, self.end = finish, end
    def raise_for_status(self): pass
    def close(self): pass
    def iter_lines(self, **kwargs):
        yield b'data: {"choices":[{"delta":{"reasoning_content":"INTERNAL_REASONING_NEVER_STORE"}}]}'
        yield ("data: " + json.dumps({"choices": [{"delta": {"content": visible_text()}}]})).encode()
        final = {"choices": [{"delta": {}, "finish_reason": self.finish}],
                 "usage": {"prompt_tokens": 100, "completion_tokens": 200, "total_tokens": 300,
                           "completion_tokens_details": {"reasoning_tokens": 120}}}
        yield ("data: " + json.dumps(final)).encode()
        if self.end: yield b'data: [DONE]'


def test_deepseek_usage_missing_total_and_malformed_counts():
    counts = {"prompt_tokens": 1120, "completion_tokens": 810, "completion_tokens_details": {"reasoning_tokens": 110}}
    assert ai_narrative._normalize_usage(counts) == {
        "prompt": 1120, "completion": 810, "total": 1930, "reasoning": 110,
    }
    for changes in ({"total_tokens": 0}, {"completion_tokens": -1}, {"prompt_tokens": True},
                    {"total_tokens": "unknown"}, {"completion_tokens_details": {"reasoning_tokens": 811}}):
        assert ai_narrative._normalize_usage({**counts, **changes}) == {}


@pytest.mark.parametrize("finish,end,ok", [("stop",True,True), ("length",True,False), ("stop",False,False)])
def test_deepseek_stream_preserves_usage_and_never_resubmits(monkeypatch, finish, end, ok):
    post = Mock(return_value=DeepSeekResponse(finish, end))
    monkeypatch.setattr(requests, "post", post)
    usage = {}
    def call():
        return ai_narrative.call_vision_llm("JSON", ["data:image/png;base64,AAAA"], "offline-deepseek-key",
            "https://api.deepseek.com", "deepseek-flash", 32768, usage, stream=True, read_timeout=180)
    if ok:
        assert "INTERNAL_REASONING_NEVER_STORE" not in call()
    else:
        with pytest.raises(ValueError): call()
    assert usage["total"] == 300 and usage["reasoning"] == 120
    assert post.call_count == 1 and post.call_args.kwargs["json"]["max_tokens"] == 32768
    assert post.call_args.kwargs["json"]["stream_options"] == {"include_usage": True}


def test_long_stream_reaches_receipt_without_storing_reasoning(monkeypatch):
    from modules import vision_transport as vt

    class LongResponse(DeepSeekResponse):
        def iter_lines(self, **kwargs):
            line = b'data: {"model":"fixture","choices":[{"delta":{"reasoning_content":"' + b'x' * 240 + b'"}}]}'
            assert len(line) * 15000 > 4_000_000
            for _ in range(15000):
                yield line
            yield from super().iter_lines(**kwargs)

    usage, receipt = {}, {}
    result = vt._consume_vision_stream(LongResponse(), usage, receipt=receipt)
    assert result["choices"][0]["message"]["content"] == visible_text()
    assert receipt == {"returned_model": "fixture", "usage": result["usage"]}
    assert usage["total"] == receipt["usage"]["total_tokens"] == 300
    # A rejected body can still have a billable usage receipt.
    monkeypatch.setattr(vt, "_MAX_VISIBLE_BYTES", 8)
    usage.clear()
    with pytest.raises(vt.VisionError, match="可见正文"):
        vt._consume_vision_stream(DeepSeekResponse(), usage)
    assert usage["total"] == 300
    monkeypatch.setattr(vt, "_MAX_STREAM_BYTES", 20)
    with pytest.raises(vt.VisionError, match="流式传输量"):
        vt._consume_vision_stream(DeepSeekResponse(), {})


def test_default_generation_uses_deepseek_without_openai_call(tmp_path, monkeypatch, images):
    import db
    from streamlit.testing.v1 import AppTest
    original_store = svc.JobStore
    monkeypatch.setattr(svc, "JobStore", lambda: original_store(tmp_path))
    monkeypatch.setattr(db, "get_vision_quota", lambda: {"calls_remaining": 10, "tokens_remaining": 80000})
    monkeypatch.setattr(db, "begin_vision_call", lambda min_tokens: {"allowed": True, "call_id": "deepseek-ui", "reserved_tokens": 80000})
    settle = Mock(return_value={"ok": True})
    monkeypatch.setattr(db, "record_vision_usage", settle)
    post = Mock(return_value=DeepSeekResponse())
    monkeypatch.setattr(requests, "post", post)
    at = AppTest.from_string("from modules.chart_reader import render_chart_reader_tab\nrender_chart_reader_tab()", default_timeout=30)
    at.session_state["auth_user"] = {"id": "u1"}
    at.session_state["chart_reader_images"] = images
    at.run()
    at.button(key="chart_reader_generate").click().run()
    assert not at.exception
    assert at.session_state["chart_reader_result_profile"] == "deepseek"
    assert "deepseek-flash" in at.session_state["chart_reader_meta"]["scope"]
    assert at.session_state["chart_reader_result"]["structured"]
    assert post.call_count == 1 and post.call_args.args[0] == "https://api.deepseek.com/chat/completions"
    payload = post.call_args.kwargs["json"]
    assert payload["model"] == "deepseek-flash" and payload["response_format"] == {"type": "json_object"}
    assert "temperature" not in payload and payload["stream"]
    content = payload["messages"][1]["content"]
    assert "800—2000" in content[0]["text"] and content[1]["image_url"]["url"].startswith("data:image/png;base64,")
    assert post.call_args.kwargs["headers"]["Authorization"] == "Bearer offline-deepseek-key"
    assert at.session_state["chart_reader_usage_total"]["total"] == 300
    at.run()
    assert post.call_count == 1 and settle.call_count == 1


def test_progress_success_resets_consecutive_failures(tmp_path, monkeypatch, images):
    store = svc.JobStore(tmp_path)
    cfg = svc.resolve_config("astra")
    post = Mock(return_value=Response())
    get = Mock(side_effect=[requests.Timeout(), requests.Timeout(), Response(), requests.Timeout()])
    monkeypatch.setattr(requests, "post", post)
    monkeypatch.setattr(requests, "get", get)
    store.submit("user", "call", cfg, "prompt", images, 2000, "fp")
    for failures in (1, 2, 0, 1):
        job = store.poll("user", "call", cfg)
        assert job["poll_failures"] == failures and not svc.can_stop_tracking(job)
    assert get.call_count == 4 and post.call_count == 1


def test_legacy_ui_stop_requires_confirmation_and_short_budget_keeps_generation_disabled(tmp_path, monkeypatch, images):
    import db
    from streamlit.testing.v1 import AppTest
    store = svc.JobStore(tmp_path)
    monkeypatch.setattr(svc, "JobStore", lambda: store)
    monkeypatch.setattr(db, "get_vision_quota", lambda: {"calls_remaining": 10, "tokens_remaining": 100})
    settle = Mock(return_value={"ok": True})
    begin = Mock()
    monkeypatch.setattr(db, "record_vision_usage", settle)
    monkeypatch.setattr(db, "begin_vision_call", begin)
    post = Mock(return_value=Response())
    get = Mock()
    monkeypatch.setattr(requests, "post", post)
    monkeypatch.setattr(requests, "get", get)
    job = store.submit("u1", "blocked", svc.resolve_config("astra"), "prompt", images, 2000, "fp")
    job["created_at"] -= svc.WAIT_SECONDS + 1
    store.save("u1", job)
    at = AppTest.from_string("from modules.chart_reader import render_chart_reader_tab\nrender_chart_reader_tab()", default_timeout=30)
    at.session_state["auth_user"] = {"id": "u1"}
    at.session_state["chart_reader_images"] = images
    at.run()
    assert not at.exception and at.button(key="chart_reader_ack_unknown").disabled
    at.checkbox(key="chart_reader_end_confirm_blocked").check().run()
    assert not at.exception and not at.button(key="chart_reader_ack_unknown").disabled
    at.button(key="chart_reader_ack_unknown").click().run()
    assert not at.exception and not store.waiting("u1")
    assert at.button(key="chart_reader_generate").disabled
    assert any("不扣次数" in x.value for x in at.warning)
    assert settle.call_args.args == ({}, "blocked")
    assert post.call_count == settle.call_count == 1 and not get.called and not begin.called


def test_legacy_module_reset_preserves_pending_charges_and_countdown():
    from modules.app_state import reset_tab, TAB_CHART
    state = {"chart_reader_images": ["old"], "chart_reader_gen_count": 7, "chart_reader_last_gen": 40,
             "_pending_vision_usage": {"unpaid": {}}, "chart_reader_usage_total": {"total": 10}}
    reset_tab(state, TAB_CHART)
    assert state == {"chart_reader_gen_count": 7, "chart_reader_last_gen": 40,
                     "_pending_vision_usage": {"unpaid": {}}, "chart_reader_usage_total": {"total": 10}}
