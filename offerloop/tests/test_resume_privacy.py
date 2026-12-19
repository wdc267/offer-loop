"""Test resume management and outgoing payload privacy at external boundaries."""

import json

import httpx
import pytest
from fastapi.testclient import TestClient

from offerloop.app import create_app
from offerloop.runtime.models import LiveModel
from offerloop.infrastructure.storage import connect, load


def test_multiple_resume_management(tmp_path):
    """Rename, switch and delete independently while retaining interview snapshots."""
    db = tmp_path / "resumes.db"
    client = TestClient(create_app(db))
    first = client.post(
        "/api/resumes?filename=first.txt",
        content="姓名：张三\n项目经历\n项目甲".encode(),
    ).json()
    second = client.post(
        "/api/resumes?filename=second.txt", content="项目经历\n项目乙".encode()
    ).json()
    assert len(client.get("/api/resumes").json()) == 2
    url = "/api/resumes/" + first["id"]
    renamed = client.patch(url, json={"name": "后端投递版"}).json()
    assert renamed["name"] == "后端投递版"
    assert client.get(url).json()["filename"] == "first.txt"
    confirmed = client.post(
        url + "/confirm", json={"fact": "项目甲", "revision": 0, "confirmed": True}
    ).json()
    session = client.post(
        "/api/sessions",
        json={
            "fact": "项目甲",
            "jd": "后端开发",
            "confirmed": True,
            "resume_id": first["id"],
            "resume_revision": confirmed["revision"],
        },
    ).json()
    assert client.delete(url).is_success
    assert client.get(url).status_code == 404
    assert client.get(url + "/versions").status_code == 404
    assert client.get("/api/resumes/" + second["id"]).status_code == 200
    preview = client.post(
        "/api/privacy/preview",
        json={"answer": "张三负责项目甲", "_preview_session": session["id"]},
    ).json()
    assert "张三" not in json.dumps(preview, ensure_ascii=False)
    with connect(db) as con:
        state = load(con, session["id"])
        assert state["fact"] == "项目甲"
        assert (
            con.execute(
                "SELECT count(*) FROM resume_versions WHERE id=?", (first["id"],)
            ).fetchone()[0]
            == 0
        )
    assert (
        client.patch("/api/resumes/" + second["id"], json={"name": " "}).status_code
        == 422
    )


@pytest.mark.parametrize("stage", ["analysis", "plan", "follow", "baseline", "score"])
def test_live_payload_privacy(tmp_path, monkeypatch, stage):
    """Inspect the real HTTP body without accessing a remote service."""
    db = tmp_path / "live.db"
    client = TestClient(create_app(db))
    client.post(
        "/api/resumes?filename=resume.txt",
        content="姓名：张三\n电话：13800138000\n邮箱：zs@example.com\n项目经历\n我用 Python 开发接口。".encode(),
    )
    monkeypatch.setattr(
        "offerloop.api.platform.dotenv_values",
        lambda _: {
            "MINI_AGENT_BASE_URL": "https://api.deepseek.com",
            "MINI_AGENT_MODEL": "deepseek-flash",
            "MINI_AGENT_API_KEY": "fixture",
        },
    )
    captured = []

    def respond(*args, **kwargs):
        """Echo anonymous answer text to exercise local citation restoration."""
        captured.append(kwargs["json"])
        payload = json.loads(kwargs["json"]["messages"][1]["content"])
        return httpx.Response(
            200,
            request=httpx.Request("POST", "https://example.org"),
            json={
                "usage": {"prompt_tokens": 10, "completion_tokens": 12},
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {"quote": payload["answer"]}, ensure_ascii=False
                            )
                        }
                    }
                ],
            },
        )

    monkeypatch.setattr(httpx, "post", respond)
    model = LiveModel(tmp_path / "cost.db", privacy_db=db)
    text = "张三负责 Python，电话 13800138000，邮箱 zs@example.com，身份证 110105199001011234，详细地址：北京市海淀区中关村路1号"
    result = model.call(stage, {"answer": text, "references": [{"content": text}]})
    outgoing = json.dumps(captured, ensure_ascii=False)
    for private in (
        "张三",
        "13800138000",
        "zs@example.com",
        "110105199001011234",
        "中关村路1号",
    ):
        assert private not in outgoing
    assert "Python" in outgoing
    assert result["quote"] == text
    preview = client.post("/api/privacy/preview", json={"answer": text}).json()[
        "payload"
    ]
    assert "张三" not in json.dumps(preview, ensure_ascii=False)
    assert (
        preview["answer"] == json.loads(captured[0]["messages"][1]["content"])["answer"]
    )


def test_saved_job_edit(tmp_path):
    """Persist editable role and JD without changing old session facts."""
    db = tmp_path / "jobs.db"
    client = TestClient(create_app(db))
    assert "AI 应用开发" in client.get("/api/roles").json()
    body = {"name": "AI 应用开发", "jd": "负责 Python 接口"}
    job = client.post("/api/targets", json=body).json()
    assert client.get("/api/targets/" + job["id"]).json()["jd"] == body["jd"]
    job = client.put(
        "/api/targets/" + job["id"], json={"name": "后端工程师", "jd": "使用 Go"}
    ).json()
    assert job["revision"] == 1
    assert job["name"] == "后端工程师"
    assert (
        client.put(
            "/api/targets/" + job["id"], json={"name": " ", "jd": "a"}
        ).status_code
        == 422
    )
