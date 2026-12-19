"""Content-free observability: metrics, correlation IDs, redaction and trace seam."""

import json
import logging

import httpx
import pytest
from fastapi.testclient import TestClient

from offerloop.app import create_app
from offerloop.domains.interviews.engine import run_job
from offerloop.domains.interviews.speech import SpeechProvider
from offerloop.runtime.models import DemoModel, LiveModel
from offerloop.runtime.observability import (
    METRICS,
    log_event,
    safe_fields,
    set_trace_sink,
)
from offerloop.tests.test_p0_platform import PAYLOAD


@pytest.fixture(autouse=True)
def reset_observability():
    """Keep global metrics and the optional trace sink isolated per test."""
    METRICS.reset()
    set_trace_sink(None)
    yield
    set_trace_sink(None)
    METRICS.reset()


def _fake_response(payload):
    """Build a fake successful model response without network access."""
    return httpx.Response(
        200,
        request=httpx.Request("POST", "https://api.deepseek.com/chat/completions"),
        json=payload,
    )


def test_llm_metrics_tokens_and_no_content_logs(tmp_path, monkeypatch, caplog):
    """A live model call records duration and tokens while logs exclude secret content."""
    monkeypatch.setenv("OFFERLOOP_API_KEY", "synthetic-model-secret")
    seen = {}

    def fake_post(url, headers, json, timeout):
        """Capture the outgoing request and return token usage."""
        seen["url"] = url
        seen["headers"] = headers
        seen["body"] = json
        seen["timeout"] = timeout
        return _fake_response(
            {
                "usage": {
                    "prompt_tokens": 12,
                    "completion_tokens": 7,
                    "prompt_cache_hit_tokens": 3,
                },
                "choices": [{"message": {"content": '{"question":"可以举例吗？"}'}}],
            }
        )

    monkeypatch.setattr(httpx, "post", fake_post)
    model = LiveModel(tmp_path / "ledger.db", privacy_db=tmp_path / "privacy.db")
    caplog.set_level(logging.INFO, logger="offerloop.events")
    result = model.call(
        "follow",
        {
            "answer": "机密正文：我用手机 13800138000 验证过。",
            "fact": "张三负责接口开发",
        },
    )
    assert result == {"question": "可以举例吗？"}
    snapshot = METRICS.snapshot()
    assert snapshot["calls"]["llm"]["total"] == 1
    assert snapshot["calls"]["llm"]["ok"] == 1
    assert snapshot["calls"]["llm"]["by_stage"] == {"follow": 1}
    assert snapshot["durations_ms"]["llm.follow"]["count"] == 1
    assert snapshot["tokens"] == {"prompt": 12, "completion": 7, "cached": 3}
    rendered = json.dumps(snapshot, ensure_ascii=False)
    logs = caplog.text
    assert "机密正文" not in rendered and "机密正文" not in logs
    assert "13800138000" not in seen["body"]["messages"][1]["content"]
    assert "synthetic-model-secret" not in logs
    assert "synthetic-model-secret" not in rendered


def test_llm_failure_records_error_type_only(tmp_path, monkeypatch, caplog):
    """Failed model calls increment error metrics and never log raw exception text."""
    monkeypatch.setenv("OFFERLOOP_API_KEY", "synthetic-model-secret")

    def fail_post(url, headers, json, timeout):
        """Raise a transport error carrying a sensitive synthetic message."""
        raise httpx.ConnectTimeout("raw response secret 13800138000")

    monkeypatch.setattr(httpx, "post", fail_post)
    model = LiveModel(tmp_path / "ledger.db")
    caplog.set_level(logging.INFO, logger="offerloop.events")
    with pytest.raises(httpx.ConnectTimeout):
        model.call("follow", {"answer": "机密回答"})
    snapshot = METRICS.snapshot()
    assert snapshot["calls"]["llm"]["total"] == 1
    assert snapshot["calls"]["llm"]["errors"] == 1
    assert snapshot["calls"]["llm"]["by_error"] == {"ConnectTimeout": 1}
    assert "ConnectTimeout" in caplog.text
    assert "raw response secret" not in caplog.text
    assert "机密回答" not in caplog.text


def test_llm_missing_key_refuses_without_network(tmp_path, monkeypatch, caplog):
    """Unconfigured live mode fails before sending anything and records one error."""
    monkeypatch.setenv("OFFERLOOP_API_KEY", "")
    monkeypatch.setattr("offerloop.runtime.models.model_key", lambda: "")
    model = LiveModel(tmp_path / "ledger.db")
    with pytest.raises(RuntimeError):
        model.call("follow", {"answer": "不予外发"})
    snapshot = METRICS.snapshot()
    assert snapshot["calls"]["llm"]["errors"] == 1
    assert snapshot["tokens"] == {"prompt": 0, "completion": 0, "cached": 0}
    assert "不予外发" not in caplog.text


def test_speech_metrics_success_and_failure_without_content(monkeypatch, caplog):
    """STT and TTS record latency and errors while logs omit audio and text content."""
    monkeypatch.setenv("OFFERLOOP_SPEECH_ENABLED", "true")
    monkeypatch.setenv("OFFERLOOP_SPEECH_KEY", "speech-secret")
    monkeypatch.setenv("OFFERLOOP_SPEECH_BASE_URL", "https://speech.example/v1")
    calls = []

    def fake_post(url, **kwargs):
        """Return synthetic transcription and audio payloads."""
        calls.append((url, kwargs))
        if url.endswith("/audio/transcriptions"):
            return httpx.Response(
                200,
                request=httpx.Request("POST", url),
                json={"text": "转写机密文本"},
            )
        return httpx.Response(
            200, request=httpx.Request("POST", url), content=b"synthetic-mp3"
        )

    monkeypatch.setattr(httpx, "post", fake_post)
    provider = SpeechProvider()
    caplog.set_level(logging.INFO, logger="offerloop.events")
    assert provider.call("stt", b"synthetic-audio-bytes") == "转写机密文本"
    assert provider.call("tts", "朗读机密正文") == b"synthetic-mp3"
    snapshot = METRICS.snapshot()
    assert snapshot["calls"]["stt"]["ok"] == 1
    assert snapshot["calls"]["tts"]["ok"] == 1
    assert snapshot["durations_ms"]["stt.audio"]["count"] == 1
    assert snapshot["durations_ms"]["tts.audio"]["count"] == 1
    assert calls[0][0].endswith("/audio/transcriptions")
    assert calls[1][0].endswith("/audio/speech")
    rendered = json.dumps(snapshot, ensure_ascii=False) + caplog.text
    for secret in (
        "转写机密文本",
        "朗读机密正文",
        "synthetic-audio-bytes",
        "speech-secret",
    ):
        assert secret not in rendered

    def fail_post(url, **kwargs):
        """Raise a network timeout containing sensitive synthetic text."""
        raise httpx.ReadTimeout("raw audio provider detail 机密")

    monkeypatch.setattr(httpx, "post", fail_post)
    with pytest.raises(httpx.ReadTimeout):
        provider.call("tts", "另一段朗读正文")
    snapshot = METRICS.snapshot()
    assert snapshot["calls"]["tts"]["errors"] == 1
    assert snapshot["calls"]["tts"]["by_error"] == {"ReadTimeout": 1}
    assert "raw audio provider detail" not in caplog.text
    assert "另一段朗读正文" not in caplog.text


def test_request_correlation_state_transitions_and_metrics_route(tmp_path, caplog):
    """Requests log trace/interview IDs, transitions are recorded and metrics stay content-free."""
    db = tmp_path / "observe.db"
    client = TestClient(create_app(db))
    caplog.set_level(logging.INFO, logger="offerloop.events")
    response = client.post("/api/sessions", json=PAYLOAD)
    assert response.status_code == 201
    trace_id = response.headers["X-Trace-Id"]
    state = response.json()
    sid = state["id"]
    assert client.get("/api/sessions/" + sid).is_success
    assert run_job(db, DemoModel())
    state = client.get("/api/sessions/" + sid).json()
    import uuid

    assert client.post(
        "/api/sessions/" + sid + "/answers",
        json={
            "revision": state["revision"],
            "key": str(uuid.uuid4()),
            "answer": "我通过测试验证接口。",
        },
    ).is_success
    records = []
    for line in caplog.text.splitlines():
        start = line.find("{")
        if start >= 0:
            try:
                records.append(json.loads(line[start:]))
            except ValueError:
                continue
    requests = [r for r in records if r.get("event") == "http_request"]
    assert any(r.get("trace_id") == trace_id for r in requests)
    assert any(
        r.get("interview_id") == sid and r.get("operation") == "/api/sessions/{sid}"
        for r in requests
    )
    transitions = [r for r in records if r.get("event") == "state_transition"]
    assert {
        (r["from_phase"], r["to_phase"])
        for r in transitions
        if r.get("interview_id") == sid
    } >= {("", "preparing"), ("preparing", "asking"), ("asking", "deciding")}
    assert "我通过测试验证接口" not in caplog.text
    assert PAYLOAD["fact"] not in caplog.text
    metrics = client.get("/api/metrics")
    assert metrics.status_code == 200
    assert metrics.json() == METRICS.snapshot()
    assert "我通过测试验证接口" not in metrics.text


def test_trace_sink_opt_in_and_field_redaction(monkeypatch, caplog):
    """Optional trace sinks receive sanitized metadata only when explicitly enabled."""
    events = []
    set_trace_sink(events.append)
    monkeypatch.delenv("OFFERLOOP_TRACING_ENABLED", raising=False)
    caplog.set_level(logging.INFO, logger="offerloop.events")
    log_event(
        "probe",
        interview_id="interview-1",
        trace_id="trace-1",
        answer="机密回答",
        api_key="sk-secret",
        ms=12,
    )
    assert events == []
    assert "机密回答" not in caplog.text and "sk-secret" not in caplog.text
    monkeypatch.setenv("OFFERLOOP_TRACING_ENABLED", "true")
    log_event(
        "probe",
        interview_id="interview-1",
        trace_id="trace-1",
        answer="机密回答",
        api_key="sk-secret",
        ms=12,
    )
    assert events == [
        {
            "event": "probe",
            "interview_id": "interview-1",
            "trace_id": "trace-1",
            "ms": 12,
        }
    ]
    assert safe_fields(
        {
            "interview_id": "Bearer hidden",
            "operation": "line\nbreak",
            "answer": "secret",
            "ms": 3,
            "stage": {"nested": "secret"},
        }
    ) == {
        "interview_id": "[redacted]",
        "operation": "[redacted]",
        "ms": 3,
        "stage": "[redacted]",
    }


def test_trace_sink_failure_is_isolated_and_content_free(monkeypatch, caplog):
    """A failing optional sink logs only its exception class and never breaks callers."""
    monkeypatch.setenv("OFFERLOOP_TRACING_ENABLED", "true")

    def broken(payload):
        """Raise a synthetic error containing sensitive message text."""
        raise RuntimeError("sink secret body")

    set_trace_sink(broken)
    caplog.set_level(logging.WARNING, logger="offerloop.events")
    record = log_event("probe", interview_id="i-1", answer="机密")
    assert record["interview_id"] == "i-1"
    assert "trace_sink_error" in caplog.text
    assert "RuntimeError" in caplog.text
    assert "sink secret body" not in caplog.text
