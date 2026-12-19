from uuid import uuid4

from fastapi.testclient import TestClient

from offerloop.app import create_app
from offerloop.domains.interviews.engine import run_job
from offerloop.runtime.models import DemoModel


def test_interview_and_recovery(tmp_path):
    """Drive a whole session through HTTP and restart between answer and decision."""
    db = tmp_path / "demo.db"
    client = TestClient(create_app(db))
    profile = {
        "fact": "我用 BM25 检索资料",
        "jd": "AI 应用开发，评测检索效果",
        "confirmed": True,
    }
    assert (
        client.post("/api/sessions", json={**profile, "confirmed": False}).status_code
        == 422
    )
    state = client.post("/api/sessions", json=profile).json()
    url = "/api/sessions/" + state["id"]
    model = DemoModel()
    while state["phase"] != "report":
        if state["phase"] == "asking":
            payload = {
                "key": str(uuid4()),
                "revision": state["revision"],
                "answer": "我只看了几个样例，没有记录指标。",
            }
            assert client.post(url + "/answers", json=payload).is_success
            assert client.post(url + "/answers", json=payload).is_success
            assert (
                client.post(
                    url + "/answers", json={**payload, "answer": "不同的回答"}
                ).status_code
                == 409
            )
            client = TestClient(create_app(db))
        assert run_job(db, model)
        state = client.get(url).json()
    assert len(state["history"]) >= 5
    assert state["report"][0]["quote"] in state["history"][0]["answer"]
    assert state["references"][0]["version"]
    state = client.post(url + "/practice", json={"revision": state["revision"]}).json()
    assert state["phase"] == "practice"
    client.post(
        url + "/answers",
        json={
            "revision": state["revision"],
            "key": str(uuid4()),
            "answer": "我会固定查询集并统计命中率。",
        },
    )
    assert run_job(db, model)
    assert client.get(url).json()["phase"] == "done"


def test_model_failure(tmp_path):
    """Timeout must preserve the saved answer and leave scores pending."""

    class TimeoutModel(DemoModel):
        def call(self, stage, data):
            """Inject a failed remote operation."""
            raise TimeoutError()

    db = tmp_path / "timeout.db"
    client = TestClient(create_app(db))
    state = client.post(
        "/api/sessions", json={"confirmed": True, "fact": "项目检索", "jd": "检索评测"}
    ).json()
    url = "/api/sessions/" + state["id"]
    for _ in range(20):
        if state["phase"] == "report":
            break
        if state["phase"] == "asking":
            client.post(
                url + "/answers",
                json={
                    "revision": state["revision"],
                    "key": str(uuid4()),
                    "answer": "已保存",
                },
            )
        assert run_job(db, TimeoutModel())
        state = client.get(url).json()
    assert len(state["report"]) == len(state["history"])
    assert all(row["status"] == "pending" for row in state["report"])
    assert client.post(url + "/retry", json={"revision": state["revision"]}).is_success
    assert run_job(db, DemoModel())
    assert all(row["status"] == "demo" for row in client.get(url).json()["report"])
