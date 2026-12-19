"""Fault injection at real HTTP/runtime boundaries, not implementation mirrors."""

import io
import json
import wave
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from offerloop.app import create_app
from offerloop.domains.interviews.engine import generate, prepare_plan, run_job
from offerloop.runtime.models import DemoModel
from offerloop.domains.sources.sources import collect, run_source_job
from offerloop.infrastructure.storage import connect, public
from offerloop.tests.test_p0_platform import PAYLOAD


def test_partial_plan_keeps_valid_questions_and_bounded_repairs():
    class Partial:
        mode = "live"
        calls = 0

        def call(self, stage, data):
            self.calls += 1
            return (
                {"questions": ["已经核验的问题？", "重复题？", None]}
                if self.calls == 1
                else {"questions": ["重复题？", "修复后的第三题？"]}
            )

    model = Partial()
    result = prepare_plan(model, {"fact": "我实现接口", "jd": "Python"}, False)
    assert model.calls == 2
    assert result["questions"][:3] == [
        "已经核验的问题？",
        "重复题？",
        "修复后的第三题？",
    ]
    assert len(result["questions"]) == 8 and result["fallback"]
    assert result["template_indices"] == list(range(3, 8))


@pytest.mark.parametrize(
    "patch",
    [
        {"question_id": "foreign"},
        {"score": 101},
        {"score": True},
        {"quote": "原答没有出现的内容"},
    ],
)
def test_score_identity_range_and_quote_guard(patch):
    class Model:
        calls = 0

        def call(self, stage, data):
            self.calls += 1
            return {
                **{
                    "question_id": "q1",
                    "score": 80,
                    "quote": "我实现接口",
                    "feedback": "请补充测试过程",
                    "variant": "如何测试？",
                    "verdict": "达标",
                },
                **patch,
            }

    model = Model()
    assert (
        generate(
            model,
            "score",
            {"question_id": "q1", "answer": "我实现接口", "_evaluation_mode": "live"},
        )
        is None
    )
    assert model.calls == 2


def test_partial_report_groups_followups_and_excludes_pending():
    state = {
        "id": "session",
        "phase": "report",
        "revision": 1,
        "history": [{"main_index": 0}, {"main_index": 0}, {"main_index": 1}],
        "notice": "",
        "mode": "live",
        "question": "",
        "refs": [],
        "report": [
            {"status": "live", "score": 80},
            {"status": "live", "score": 60},
            {"status": "pending"},
        ],
    }
    summary = public(state)["summary"]
    assert summary == {
        "score": 70,
        "assessed_main": 1,
        "answered_main": 2,
        "pending": 1,
        "complete": False,
    }
    state["report"][0]["status"] = "demo"
    assert public(state)["summary"]["score"] is None


@pytest.mark.parametrize(
    "status,content_type,body",
    [
        (302, "text/html", b"redirect"),
        (403, "text/html", b"blocked"),
        (200, "application/octet-stream", b"binary"),
        (200, "text/plain", b"x" * 200001),
        (200, "text/html", "验证码".encode()),
    ],
)
def test_source_restrictions_and_dns_pinning(monkeypatch, status, content_type, body):
    monkeypatch.setenv("OFFERLOOP_SOURCE_HOSTS", "allowed.example")
    monkeypatch.setattr(
        "offerloop.domains.sources.sources.socket.getaddrinfo",
        lambda *a, **k: [(2, 1, 6, "", ("1.1.1.1", 443))],
    )
    original = httpx.Client

    def handle(request):
        assert request.url.host == "1.1.1.1"
        assert request.headers["host"] == "allowed.example"
        assert request.extensions["sni_hostname"] == b"allowed.example"
        assert request.method == "GET" and request.content == b""
        return httpx.Response(
            status, headers={"content-type": content_type}, content=body
        )

    monkeypatch.setattr(
        "offerloop.domains.sources.sources.httpx.Client",
        lambda **kw: original(transport=httpx.MockTransport(handle), **kw),
    )
    with pytest.raises(ValueError):
        collect("https://allowed.example/jobs")


def test_source_visible_text_and_interrupted_job(tmp_path, monkeypatch):
    db = tmp_path / "jobs.db"
    client = TestClient(create_app(db))
    monkeypatch.setenv("OFFERLOOP_SOURCE_HOSTS", "allowed.example")
    monkeypatch.setattr(
        "offerloop.domains.sources.sources.socket.getaddrinfo",
        lambda *a, **k: [(2, 1, 6, "", ("1.1.1.1", 443))],
    )
    original = httpx.Client
    monkeypatch.setattr(
        "offerloop.domains.sources.sources.httpx.Client",
        lambda **kw: original(
            transport=httpx.MockTransport(
                lambda r: httpx.Response(
                    200,
                    headers={"content-type": "text/html"},
                    content=b"<script>hidden</script><p>Python API</p>",
                )
            ),
            **kw,
        ),
    )
    assert collect("https://allowed.example/jobs") == "Python API"
    job = client.post(
        "/api/sources/collect",
        json={"role": "backend", "url": "https://allowed.example/jobs"},
    ).json()
    with connect(db, True) as con:
        con.execute(
            "UPDATE source_jobs SET data=?,lease=0 WHERE id=?",
            (json.dumps({**job, "status": "running"}), job["id"]),
        )
    monkeypatch.setattr(
        "offerloop.domains.sources.sources.collect",
        lambda url: pytest.fail("Uncertain HTTP must not be replayed"),
    )
    assert run_source_job(db)
    assert client.get("/api/sources").json()["jobs"][0]["status"] == "failed"
    assert (
        client.post("/api/sources/jobs/" + job["id"] + "/cancel").json()["status"]
        == "cancelled"
    )
    assert not run_source_job(db)


def test_source_failure_and_cancelled_late_response(tmp_path, monkeypatch):
    db = tmp_path / "late.db"
    client = TestClient(create_app(db))
    monkeypatch.setattr(
        "offerloop.domains.sources.sources.approved_address", lambda u: (None, None)
    )
    first = client.post(
        "/api/sources/collect",
        json={"role": "backend", "url": "https://allowed.example"},
    ).json()

    def fail(url):
        raise httpx.ConnectError("synthetic network error")

    monkeypatch.setattr("offerloop.domains.sources.sources.collect", fail)
    assert run_source_job(db)
    assert client.get("/api/sources").json()["jobs"][0]["status"] == "failed"
    second = client.post(
        "/api/sources/collect",
        json={"role": "backend", "url": "https://allowed.example"},
    ).json()

    def cancel_then_reply(url):
        client.post("/api/sources/jobs/" + second["id"] + "/cancel")
        return "A late result"

    monkeypatch.setattr("offerloop.domains.sources.sources.collect", cancel_then_reply)
    assert run_source_job(db)
    assert client.get("/api/sources").json()["drafts"] == []
    assert (
        client.post("/api/sources/jobs/" + str(uuid4()) + "/cancel").status_code == 404
    )
    assert first["id"] != second["id"]


def test_speech_unavailable_limits_and_no_state_change(tmp_path):
    db = tmp_path / "voice.db"
    client = TestClient(create_app(db))
    state = client.post("/api/sessions", json=PAYLOAD).json()
    run_job(db, DemoModel())
    state = client.get("/api/sessions/" + state["id"]).json()
    path = (
        f"/api/speech/transcribe?session_id={state['id']}&revision={state['revision']}"
    )
    assert client.post(path, content=b"anything").status_code == 503
    assert not client.get("/api/speech").json()["available"]

    class Broken:
        configured = True

        def call(self, stage, data):
            raise httpx.ConnectError("synthetic")

    client = TestClient(create_app(db, speech=Broken()))
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(8000)
        audio.writeframes(b"\x00\x00" * 8000)
    assert client.post(path, content=buffer.getvalue()).status_code == 502
    assert client.post(path, content=b"x" * (6 * 1024**2 + 1)).status_code == 413
    assert (
        client.post(
            "/api/speech/synthesize",
            json={"session_id": state["id"], "revision": state["revision"]},
        ).status_code
        == 502
    )
    assert client.get("/api/sessions/" + state["id"]).json()["history"] == []


def test_library_conflicts_missing_and_trace(tmp_path):
    client = TestClient(create_app(tmp_path / "library.db"))
    missing = str(uuid4())
    assert client.get("/api/health").headers["x-trace-id"]
    assert client.post("/api/documents/" + missing + "/recover").status_code == 404
    assert client.get("/api/documents/" + missing + "/versions").status_code == 404
    assert (
        client.put("/api/documents/" + missing + "/collection", json={}).status_code
        == 404
    )
    doc = client.post("/api/documents?filename=a.txt", content=b"API").json()
    assert (
        client.put(
            "/api/documents/" + doc["id"] + "/collection",
            json={"collection_id": missing},
        ).status_code
        == 404
    )
    assert (
        client.post(
            "/api/documents/" + doc["id"] + "/restore",
            json={"version": "0" * 64, "expected_version": "1" * 64},
        ).status_code
        == 409
    )
    assert (
        client.post(
            "/api/documents/" + doc["id"] + "/restore",
            json={"version": "0" * 64, "expected_version": doc["version"]},
        ).status_code
        == 404
    )
