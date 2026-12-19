"""HTTP regression cases for the expanded local workflow."""

from fastapi.testclient import TestClient
from offerloop.app import create_app
from offerloop.domains.interviews.engine import run_job
from offerloop.runtime.models import DemoModel


def test_role_analysis(tmp_path):
    """Use only confirmed evidence and keep a reproducible analysis."""
    client = TestClient(create_app(tmp_path / "jobs.db"))
    assert len(client.get("/api/roles").json()) >= 5
    payload = {
        "fact": "我负责 Python 接口开发。",
        "jd": "负责接口开发；要求 Python、Redis；Docker 优先",
        "role": "银行测试开发",
        "confirmed": True,
    }
    result = client.post("/api/analysis", json=payload).json()
    assert "Python" in result["matched"]
    assert "Redis" in result["missing"]
    assert result["bonus"] == ["Docker 优先"]
    assert client.get("/api/analysis/" + result["id"]).json() == result
    assert (
        client.post("/api/analysis", json={**payload, "confirmed": False}).status_code
        == 422
    )


def test_documents_and_session(tmp_path):
    """Exercise selected knowledge, deletion, pause and history."""
    db = tmp_path / "product.db"
    client = TestClient(create_app(db))
    doc = client.post(
        "/api/documents?filename=demo.txt", content="Redis 缓存使用过期时间".encode()
    ).json()
    assert doc["id"] in [d["id"] for d in client.get("/api/documents").json()]
    payload = {
        "fact": "我做过 Redis 缓存",
        "jd": "Redis",
        "role": "后端开发",
        "confirmed": True,
        "documents": [doc["id"]],
    }
    state = client.post("/api/sessions", json=payload).json()
    url = "/api/sessions/" + state["id"]
    run_job(db, DemoModel())
    current = client.get(url).json()
    paused = client.post(url + "/pause", json={"revision": current["revision"]}).json()
    assert paused["phase"] == "paused"
    assert (
        client.post(url + "/resume", json={"revision": paused["revision"]}).json()[
            "question"
        ]
        == current["question"]
    )
    assert client.get("/api/sessions").json()[0]["role"] == "后端开发"
    assert client.delete("/api/documents/" + doc["id"]).is_success
    assert client.post("/api/sessions", json=payload).status_code == 409


def test_rewrite_guard():
    """A rewritten resume may only reorder intact source clauses."""
    from offerloop.domains.roles.product import safe_rewrite

    assert not safe_rewrite("负责检索", "主导检索，提升 50%")
    assert not safe_rewrite("负责检索", "使用 Redis 负责检索")


def test_source_validation():
    """Reject invented reference IDs and non-verbatim text."""
    from offerloop.domains.interviews.engine import validate
    import pytest

    data = {"references": [{"id": "real", "version": "v1", "content": "缓存有效期"}]}
    plan = {
        "questions": [str(i) for i in range(8)],
        "citations": {"0": {"id": "fake", "quote": "缓存"}},
    }
    with pytest.raises(ValueError):
        validate("plan", plan, data)
    plan["citations"]["0"] = {"id": "real", "quote": "伪造引文"}
    with pytest.raises(ValueError):
        validate("plan", plan, data)
    plan["citations"]["0"]["quote"] = "缓存"
    assert validate("plan", plan, data)["citations"]["0"]["version"] == "v1"


def test_profile_versions(tmp_path):
    """Keep separate confirmed sections and retrieve historical revisions."""
    client = TestClient(create_app(tmp_path / "archive.db"))
    resume = client.post(
        "/api/resumes?filename=resume.md",
        content="教育背景：示例大学\n项目经历：检索工具\n实习经历：开发\n专业技能：Python".encode(),
    ).json()
    assert len(resume["sections"]) == 4
    url = "/api/resumes/" + resume["id"]
    for index in (1, 2):
        assert client.post(
            url + "/confirm",
            json={
                "confirmed": True,
                "fact": "经历" + str(index),
                "section": index,
                "revision": index - 1,
            },
        ).is_success
    assert client.get(url).json()["confirmed_sections"] == {"1": "经历1", "2": "经历2"}
    assert client.get(url + "/versions").json()[0]["fact"] == "经历2"
