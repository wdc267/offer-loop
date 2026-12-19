"""Real worker fencing and provider output rejection under controlled faults."""

from uuid import uuid4
import pytest
from fastapi.testclient import TestClient
from offerloop.app import create_app
from offerloop.domains.interviews.engine import run_job, validate
from offerloop.runtime.models import DemoModel
from offerloop.infrastructure.storage import connect
from offerloop.tests.test_p0_platform import PAYLOAD


@pytest.mark.parametrize("stage", ["plan", "score"])
def test_late_worker_cannot_overwrite_after_lease_transfer(tmp_path, stage):
    db = tmp_path / "lease.db"
    client = TestClient(create_app(db))
    initial = client.post("/api/sessions", json=PAYLOAD).json()
    sid = initial["id"]
    if stage == "score":
        run_job(db, DemoModel(), lambda: 100)
        current = client.get("/api/sessions/" + sid).json()
        client.post(
            "/api/sessions/" + sid + "/answers",
            json={
                "revision": current["revision"],
                "key": str(uuid4()),
                "answer": "我通过测试验证。",
            },
        )
        run_job(db, DemoModel(), lambda: 100)
        current = client.get("/api/sessions/" + sid).json()
        client.post(
            "/api/sessions/" + sid + "/finish", json={"revision": current["revision"]}
        )
    before = client.get("/api/sessions/" + sid).json()

    class Late(DemoModel):
        def call(self, kind, data):
            with connect(db, True) as con:
                con.execute(
                    "UPDATE jobs SET token='new-owner',lease=9999 WHERE session=?",
                    (sid,),
                )
            return super().call(kind, data)

    assert run_job(db, Late(), lambda: 100)
    after = client.get("/api/sessions/" + sid).json()
    assert after == before
    with connect(db) as con:
        assert (
            con.execute("SELECT token FROM jobs WHERE session=?", (sid,)).fetchone()[0]
            == "new-owner"
        )


@pytest.mark.parametrize(
    "citation",
    [
        {"7": {"id": "unknown", "quote": "原文"}},
        {"0": {"id": "r", "quote": "虚构"}},
        {"99": {"id": "r", "quote": "原文"}},
        [],
    ],
)
def test_plan_citations_cannot_escape_source_or_question(citation):
    with pytest.raises((ValueError, TypeError)):
        validate(
            "plan",
            {"questions": [f"question {i}" for i in range(8)], "citations": citation},
            {"references": [{"id": "r", "version": "v", "content": "原文"}]},
        )


def test_uninitialized_database_is_not_claimed(tmp_path):
    assert not run_job(tmp_path / "unready.db", DemoModel(), lambda: 100)


def test_skipped_question_is_event_not_invented_answer_or_zero(tmp_path):
    db = tmp_path / "skip.db"
    client = TestClient(create_app(db))
    initial = client.post("/api/sessions", json=PAYLOAD).json()
    sid = initial["id"]
    run_job(db, DemoModel())
    state = client.get("/api/sessions/" + sid).json()
    path = "/api/sessions/" + sid
    result = client.post(path + "/skip", json={"revision": state["revision"]})
    assert result.status_code == 200
    assert (
        client.post(path + "/skip", json={"revision": state["revision"]}).status_code
        == 409
    )

    class NoFollow(DemoModel):
        def call(self, stage, data):
            assert stage != "follow"
            return super().call(stage, data)

    run_job(db, NoFollow())
    state = client.get(path).json()
    assert (
        state["phase"] == "asking"
        and state["question"] != result.json()["history"][0]["question"]
    )
    client.post(path + "/finish", json={"revision": state["revision"]})
    run_job(db, DemoModel())
    report = client.get(path).json()
    assert report["report"] == [{"status": "skipped", "score": None}]
    assert report["summary"]["score"] is None
    assert (
        client.post(
            path + "/practice", json={"revision": report["revision"]}
        ).status_code
        == 409
    )
    assert client.get("/api/progress").json()["tasks"] == []
