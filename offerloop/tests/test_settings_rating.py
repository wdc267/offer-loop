"""Credential lifecycle and transparent rating regressions, no paid calls."""

import sqlite3

import httpx
from fastapi.testclient import TestClient

from offerloop.app import create_app
from fastapi import FastAPI
from offerloop.infrastructure.credentials import credential_routes


from offerloop.infrastructure.credentials import read_key
from offerloop.runtime.models import LiveModel
from offerloop.domains.resumes.resume_scores import evaluate_writing


def legacy_settings_app(db):
    app = FastAPI()
    app.include_router(credential_routes(db))
    return app


def test_credentials_encrypted_replace_clear(tmp_path, monkeypatch):
    db = tmp_path / "settings.db"
    client = TestClient(legacy_settings_app(db))
    path = "/api/settings/model"
    secret = "synthetic-test-secret-not-real"
    assert not client.get(path).json()["configured"]
    result = client.put(path, json={"api_key": secret})
    assert result.status_code == 200
    assert secret not in result.text
    assert result.headers["cache-control"] == "no-store"
    assert read_key(db) == secret
    settings_db = tmp_path / "model-settings.db"
    with sqlite3.connect(settings_db) as con:
        encrypted = con.execute("SELECT encrypted FROM model_credentials").fetchone()[0]
    assert secret.encode() not in encrypted
    assert secret.encode() not in settings_db.read_bytes()
    assert read_key(tmp_path / "live.db") == secret
    assert TestClient(legacy_settings_app(db)).get(path).json()["configured"]

    def models(url, **options):
        assert url == "https://api.deepseek.com/models"
        assert options["headers"]["Authorization"] == "Bearer " + secret
        return httpx.Response(200, json={"data": []})

    monkeypatch.setattr("offerloop.infrastructure.credentials.httpx.get", models)
    assert client.post(path + "/test").status_code == 200
    monkeypatch.setenv("OFFERLOOP_API_KEY", secret)
    model = LiveModel(tmp_path / "cost.db", privacy_db=db)
    assert model.key == secret
    assert client.put(path, json={"api_key": "replacement-synthetic-secret"}).is_success
    assert read_key(db) == "replacement-synthetic-secret"
    monkeypatch.setenv("OFFERLOOP_API_KEY", "replacement-synthetic-secret")

    def generate(url, **options):
        assert (
            options["headers"]["Authorization"] == "Bearer replacement-synthetic-secret"
        )
        return httpx.Response(
            200,
            request=httpx.Request("POST", url),
            json={
                "usage": {"prompt_tokens": 10, "completion_tokens": 5},
                "choices": [{"message": {"content": '{"ok":true}'}}],
            },
        )

    monkeypatch.setattr("offerloop.runtime.models.httpx.post", generate)
    assert model.call("analysis", {}) == {"ok": True}
    assert client.delete(path).is_success
    assert read_key(db) == ""
    monkeypatch.setenv("OFFERLOOP_API_KEY", "")
    assert not client.get(path).json()["configured"]
    assert client.post(path + "/test").status_code == 400
    try:
        model.call("analysis", {})
    except RuntimeError as exc:
        assert "平台" in str(exc)
    else:
        raise AssertionError("Cleared credential must block transmission")
    with sqlite3.connect(tmp_path / "cost.db") as con:
        assert con.execute("SELECT count(*) FROM calls").fetchone()[0] == 1


def test_credentials_errors_do_not_echo_secret(tmp_path, monkeypatch):
    client = TestClient(legacy_settings_app(tmp_path / "settings.db"))
    path = "/api/settings/model"
    bad = "secret with spaces"
    result = client.put(path, json={"api_key": bad})
    assert result.status_code == 422 and bad not in result.text
    assert (
        client.put(
            path,
            json={"api_key": "synthetic-test-secret"},
            headers={"Origin": "https://evil.example"},
        ).status_code
        == 403
    )
    assert client.put(path, content="api_key=test").status_code == 415
    assert client.put(path, json={"api_key": "synthetic-test-secret"}).is_success
    monkeypatch.setattr(
        "offerloop.infrastructure.credentials.httpx.get",
        lambda *a, **kw: httpx.Response(401, text="synthetic-test-secret"),
    )
    result = client.post(path + "/test")
    assert result.status_code == 400 and "synthetic-test-secret" not in result.text
    assert (
        client.post(
            path + "/test", headers={"Origin": "https://evil.example"}
        ).status_code
        == 403
    )


def test_rating_evidence_and_missing_requirements(tmp_path):
    short = evaluate_writing("熟悉 Python", [], ["Python"], ["Redis"])
    fact = "我负责面向学生的 Python 接口开发。为了降低等待时间选择缓存，通过测试验证，结果减少超时。"
    detailed = evaluate_writing(fact, ["Python"], [], ["Redis"])
    assert detailed["total"] > short["total"]
    assert sum(d["max"] for d in detailed["dimensions"]) == 100
    assert 0 <= detailed["total"] <= 100
    for dimension in detailed["dimensions"]:
        assert 0 <= dimension["score"] <= dimension["max"]
        if dimension["key"] != "skills":
            assert all(e["quote"] in fact for e in dimension["evidence"])
    assert evaluate_writing(fact, [], [], [])["total"] is None
    client = TestClient(create_app(tmp_path / "scores.db"))
    result = client.post(
        "/api/analysis",
        json={"fact": fact, "role": "后端", "jd": "Python Redis", "confirmed": True},
    ).json()
    assert result["rating"]["dimensions"][1]["score"] == 10
    assert (
        client.get("/api/analysis/" + result["id"]).json()["rating"] == result["rating"]
    )
