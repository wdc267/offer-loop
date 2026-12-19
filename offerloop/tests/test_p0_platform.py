"""P0 external-boundary regressions; synthetic inputs and no real provider calls."""

import io
import json
import wave

from fastapi.testclient import TestClient

from offerloop.api.accounts import account_app
from offerloop.app import create_app
from offerloop.domains.interviews.engine import run_job
from offerloop.runtime.models import DemoModel
from offerloop.domains.sources.sources import approved_address, run_source_job
from offerloop.infrastructure.storage import connect

PAYLOAD = {
    "fact": "我负责 Python 接口开发，通过测试验证超时处理。",
    "role": "后端开发",
    "jd": "要求 Python、数据库及测试",
    "confirmed": True,
}


def test_platform_no_public_key_writes(tmp_path, monkeypatch):
    monkeypatch.setenv("OFFERLOOP_API_KEY", "synthetic-platform-secret")
    client = TestClient(create_app(tmp_path / "platform.db"))
    result = client.get("/api/settings/model")
    assert result.json()["managed_by"] == "platform"
    assert "synthetic-platform-secret" not in result.text
    assert (
        client.put("/api/settings/model", json={"api_key": "user-secret"}).status_code
        == 405
    )
    assert client.delete("/api/settings/model").status_code == 405
    assert client.post("/api/settings/model/test").status_code in (404, 405)


def test_account_isolation_logout_and_expiry(tmp_path):
    now = [1000]
    app = account_app(tmp_path / "users", clock=lambda: now[0])
    a, b = TestClient(app), TestClient(app)
    assert a.get("/api/resumes").status_code == 401
    for client, user in ((a, "alice"), (b, "bob")):
        response = client.post(
            "/api/auth/register",
            json={"username": user, "password": "synthetic-password"},
        )
        assert response.status_code == 200
        assert "HttpOnly" in response.headers["set-cookie"]
    first = a.post("/api/sessions", json=PAYLOAD).json()
    assert a.get("/api/sessions/" + first["id"]).status_code == 200
    assert b.get("/api/sessions").json() == []
    assert b.get("/api/sessions/" + first["id"]).status_code == 404
    assert b.post("/api/sessions/" + first["id"] + "/archive").status_code == 404
    assert a.post("/api/auth/logout").is_success
    assert a.get("/api/sessions").status_code == 401
    assert (
        a.post(
            "/api/auth/login", json={"username": "alice", "password": "wrong-password"}
        ).status_code
        == 401
    )
    assert a.post(
        "/api/auth/login", json={"username": "alice", "password": "synthetic-password"}
    ).is_success
    now[0] += 86401
    assert a.get("/api/sessions").status_code == 401
    assert (
        b.post(
            "/api/auth/login",
            json={"username": "bob", "password": "synthetic-password"},
            headers={"Origin": "https://evil.example"},
        ).status_code
        == 403
    )


def test_skill_snapshot_and_no_answer_leak(tmp_path):
    db = tmp_path / "skills.db"
    client = TestClient(create_app(db))
    assert len(client.get("/api/skills").json()) >= 7
    state = client.post("/api/sessions", json=PAYLOAD).json()
    assert state["skill"]["id"] == "backend"
    assert "anchors" not in json.dumps(state)
    assert "plan_metadata" not in state
    run_job(db, DemoModel())
    current = client.get("/api/sessions/" + state["id"]).json()
    assert "plan" not in current
    with connect(db) as con:
        saved = json.loads(
            con.execute(
                "SELECT data FROM sessions WHERE id=?", (state["id"],)
            ).fetchone()[0]
        )
    assert len(saved["plan"]) == 8
    assert len(saved["plan_metadata"]) == 8
    assert len(saved["skill"]["hash"]) == 64


def test_library_update_restore_and_recover(tmp_path):
    db = tmp_path / "library.db"
    client = TestClient(create_app(db))
    collection = client.post("/api/collections", json={"name": "后端"}).json()
    first = client.post(
        "/api/documents?filename=notes.txt", content="Redis 缓存与过期".encode()
    ).json()
    key = first["id"]
    session = client.post(
        "/api/sessions", json={**PAYLOAD, "documents": [key], "jd": "Redis 缓存"}
    ).json()
    assert client.put(
        f"/api/documents/{key}/collection", json={"collection_id": collection["id"]}
    ).is_success
    second = client.put(
        f"/api/documents/{key}?filename=notes.txt&expected_version={first['version']}",
        content="Redis 缓存测试与失败恢复".encode(),
    ).json()
    assert second["version"] != first["version"]
    with connect(db) as con:
        frozen = json.loads(
            con.execute(
                "SELECT data FROM sessions WHERE id=?", (session["id"],)
            ).fetchone()[0]
        )
    assert frozen["refs"] and frozen["refs"][0]["version"] == first["version"]
    assert len(client.get(f"/api/documents/{key}/versions").json()) == 2
    assert (
        client.put(
            f"/api/documents/{key}?filename=x.txt&expected_version={first['version']}",
            content=b"old write",
        ).status_code
        == 409
    )
    assert client.post(
        f"/api/documents/{key}/restore",
        json={"version": first["version"], "expected_version": second["version"]},
    ).is_success
    assert client.get(f"/api/documents/{key}").content == "Redis 缓存与过期".encode()
    assert client.delete(f"/api/documents/{key}").is_success
    with connect(db) as con:
        removed = json.loads(
            con.execute(
                "SELECT data FROM sessions WHERE id=?", (session["id"],)
            ).fetchone()[0]
        )
    assert not removed["refs"]
    assert client.get("/api/documents").json() == []
    assert client.get(f"/api/documents/{key}").status_code == 404
    assert client.get("/api/documents-trash").json()[0]["id"] == key
    assert client.post(f"/api/documents/{key}/recover").is_success
    assert client.get(f"/api/documents/{key}").content == "Redis 缓存与过期".encode()
    assert client.delete("/api/collections/" + collection["id"]).json()[
        "documents_preserved"
    ]
    assert len(client.get("/api/documents").json()) == 1


def test_progress_rebuild_archive_and_restore(tmp_path):
    db = tmp_path / "progress.db"
    client = TestClient(create_app(db))
    state = client.post("/api/sessions", json=PAYLOAD).json()
    sid = state["id"]
    run_job(db, DemoModel())
    state = client.get("/api/sessions/" + sid).json()
    import uuid

    client.post(
        "/api/sessions/" + sid + "/answers",
        json={
            "revision": state["revision"],
            "key": str(uuid.uuid4()),
            "answer": "我通过固定样例测试验证异常处理。",
        },
    )
    run_job(db, DemoModel())
    state = client.get("/api/sessions/" + sid).json()
    client.post(
        "/api/sessions/" + sid + "/finish", json={"revision": state["revision"]}
    )
    run_job(db, DemoModel())
    first = client.get("/api/progress").json()
    assert first == client.get("/api/progress").json()
    assert first["tasks"][0]["status"] == "示例任务"
    assert client.post("/api/sessions/" + sid + "/archive").json()["recoverable"]
    assert client.get("/api/sessions").json() == []
    assert client.get("/api/progress").json() == {"profiles": [], "tasks": []}
    assert client.get("/api/sessions/" + sid).status_code == 410
    assert client.post("/api/sessions/" + sid + "/restore").is_success
    assert client.get("/api/progress").json() == first


def test_sources_review_and_block_private(tmp_path, monkeypatch):
    db = tmp_path / "sources.db"
    client = TestClient(create_app(db))
    assert (
        client.post(
            "/api/sources/import", json={"role": "后端", "content": "Python"}
        ).status_code
        == 422
    )
    draft = client.post(
        "/api/sources/import",
        json={"role": "后端", "content": "Python 接口与事务", "permission": True},
    ).json()
    assert client.get("/api/targets").json() == []
    approved = client.post("/api/sources/" + draft["id"] + "/approve", json={}).json()
    assert approved["status"] == "已启用"
    assert (
        client.post("/api/sources/" + draft["id"] + "/approve", json={}).json()
        == approved
    )
    assert len(client.get("/api/targets").json()) == 1
    assert (
        client.post(
            "/api/sources/collect",
            json={"role": "后端", "url": "http://127.0.0.1/admin"},
        ).status_code
        == 422
    )
    monkeypatch.setenv("OFFERLOOP_SOURCE_HOSTS", "allowed.example")
    monkeypatch.setattr(
        "offerloop.domains.sources.sources.socket.getaddrinfo",
        lambda *a, **k: [(2, 1, 6, "", ("127.0.0.1", 443))],
    )
    try:
        approved_address("https://allowed.example")
    except ValueError:
        pass
    else:
        raise AssertionError("Private DNS must be blocked")
    monkeypatch.setattr(
        "offerloop.domains.sources.sources.socket.getaddrinfo",
        lambda *a, **k: [(2, 1, 6, "", ("1.1.1.1", 443))],
    )
    monkeypatch.setattr(
        "offerloop.domains.sources.sources.collect", lambda url: "Python 与数据库开发"
    )
    job = client.post(
        "/api/sources/collect",
        json={"role": "后端", "url": "https://allowed.example/jobs"},
    ).json()
    assert run_source_job(db)
    assert (
        next(
            j for j in client.get("/api/sources").json()["jobs"] if j["id"] == job["id"]
        )["status"]
        == "done"
    )


def test_speech_confirmed_text_only_and_failures(tmp_path):
    class FakeSpeech:
        configured = True

        def call(self, stage, content):
            return "我通过测试验证接口。" if stage == "stt" else b"synthetic-mp3"

    db = tmp_path / "speech.db"
    client = TestClient(create_app(db, speech=FakeSpeech()))
    state = client.post("/api/sessions", json=PAYLOAD).json()
    run_job(db, DemoModel())
    state = client.get("/api/sessions/" + state["id"]).json()
    audio = io.BytesIO()
    with wave.open(audio, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(16000)
        wav.writeframes(b"\x00\x00" * 1600)
    path = (
        f"/api/speech/transcribe?session_id={state['id']}&revision={state['revision']}"
    )
    result = client.post(path, content=audio.getvalue()).json()
    assert result["requires_confirmation"] and result["text"] == "我通过测试验证接口。"
    assert client.get("/api/sessions/" + state["id"]).json()["history"] == []
    assert client.post(path, content=b"not-audio").status_code == 422
    assert (
        client.post(
            "/api/speech/synthesize",
            json={"session_id": state["id"], "revision": state["revision"]},
        ).content
        == b"synthetic-mp3"
    )
    assert (
        client.post(
            path.replace("revision=" + str(state["revision"]), "revision=999"),
            content=audio.getvalue(),
        ).status_code
        == 409
    )
