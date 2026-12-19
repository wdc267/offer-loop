"""Regression coverage for the 2026-12-16 code review fixes."""

import json
from uuid import uuid4

from fastapi.testclient import TestClient

from offerloop.app import create_app
from offerloop.domains.interviews.engine import run_job
from offerloop.infrastructure.storage import connect, load, public
from offerloop.runtime.models import DemoModel
from offerloop.tests.test_p0_platform import PAYLOAD


def test_summary_keeps_main_score_when_followup_skipped():
    """跳过的追问不参与分组评分，主问题有效分数仍被保留。"""
    state = {
        "id": "session",
        "phase": "report",
        "revision": 1,
        "history": [{"main_index": 0}, {"main_index": 0}],
        "notice": "",
        "mode": "live",
        "question": "",
        "refs": [],
        "report": [
            {"status": "live", "score": 80},
            {"status": "skipped", "score": None},
        ],
    }
    summary = public(state)["summary"]
    assert summary["score"] == 80
    assert summary["assessed_main"] == 1
    assert summary["complete"] is True


def test_practice_answer_records_original_main_index(tmp_path):
    """复练回答记录原主问题下标，而不是当前主问题游标。"""
    db = tmp_path / "practice-index.db"
    client = TestClient(create_app(db))
    state = client.post("/api/sessions", json=PAYLOAD).json()
    sid = state["id"]
    url = "/api/sessions/" + sid
    for _ in range(40):
        if state["phase"] == "report":
            break
        if state["phase"] == "asking":
            response = client.post(
                url + "/answers",
                json={
                    "revision": state["revision"],
                    "key": str(uuid4()),
                    "answer": "我用固定样例验证了接口。",
                },
            )
            assert response.is_success
        assert run_job(db, DemoModel())
        state = client.get(url).json()
    started = client.post(url + "/practice", json={"revision": state["revision"]})
    assert started.is_success
    original = started.json()["practice"]["original"]
    answered = client.post(
        url + "/answers",
        json={
            "revision": started.json()["revision"],
            "key": str(uuid4()),
            "answer": "我补充了验证步骤。",
        },
    )
    assert answered.is_success
    with connect(db) as con:
        saved = load(con, sid)
    assert saved["practice"]["main_index"] == original


def test_skip_binds_question_source_projection(tmp_path):
    """跳过计划题时同步写入引用投影，不误标为历史未绑定来源。"""
    db = tmp_path / "skip-source.db"
    client = TestClient(create_app(db))
    state = client.post("/api/sessions", json=PAYLOAD).json()
    sid = state["id"]
    with connect(db, True) as con:
        saved = load(con, sid)
        saved.update(
            phase="asking",
            question="题一",
            plan=["题一", "题二"],
            index=0,
            citations={"0": {"id": "r", "version": "v1", "start": 0, "length": 2}},
        )
        saved["refs"] = [
            {"id": "r", "version": "v1", "source": "资料", "content": "原文内容"}
        ]
        con.execute(
            "UPDATE sessions SET data=? WHERE id=?",
            (json.dumps(saved, ensure_ascii=False), sid),
        )
    skipped = client.post("/api/sessions/" + sid + "/skip", json={"revision": 0})
    assert skipped.is_success
    with connect(db) as con:
        saved = load(con, sid)
    assert saved["question_sources"]["0"]["id"] == "r"
    saved.update(phase="report", report=[{"status": "skipped", "score": None}])
    assert public(saved)["sources"][0] == "资料 · 原文"


def test_deleted_document_replacement_is_rejected(tmp_path):
    """回收站中的资料不能被 PUT 覆盖更新并假装成功。"""
    client = TestClient(create_app(tmp_path / "deleted-doc.db"))
    doc = client.post(
        "/api/documents", params={"filename": "a.txt"}, content=b"original"
    ).json()
    assert client.delete("/api/documents/" + doc["id"]).is_success
    replaced = client.put(
        "/api/documents/" + doc["id"],
        params={"filename": "a.txt", "expected_version": doc["version"]},
        content=b"updated",
    )
    assert replaced.status_code == 404


def test_source_approval_binds_builtin_template(tmp_path):
    """内置岗位审核草稿时绑定模板目标并刷新当前岗位内容。"""
    client = TestClient(create_app(tmp_path / "template-source.db"))
    draft = client.post(
        "/api/sources/import",
        json={
            "role": "AI 应用开发",
            "content": "新的内置岗位 JD",
            "permission": True,
        },
    ).json()
    approved = client.post(
        "/api/sources/" + draft["id"] + "/approve",
        json={"target_id": None, "revision": 0, "template_key": None},
    )
    assert approved.status_code == 200
    profiles = client.get("/api/role-profiles").json()
    profile = next(p for p in profiles if p["name"] == "AI 应用开发")
    assert profile["id"] == approved.json()["target_id"]
    assert profile["jd"] == "新的内置岗位 JD"


def test_archived_session_blocks_speech(tmp_path):
    """归档会话调用语音接口返回 410，不触达外部语音服务。"""
    db = tmp_path / "archived-speech.db"
    client = TestClient(create_app(db))
    state = client.post("/api/sessions", json=PAYLOAD).json()
    run_job(db, DemoModel())
    assert client.post("/api/sessions/" + state["id"] + "/archive").is_success
    current = client.get("/api/sessions/" + state["id"])
    assert current.status_code == 410
    blocked = client.post(
        "/api/speech/synthesize",
        json={"session_id": state["id"], "revision": 1},
    )
    assert blocked.status_code == 410


def test_retry_and_start_tolerate_legacy_missing_fields(tmp_path):
    """旧记录缺少 practice 或分析字段时返回明确错误或安全默认值，而不是 500。"""
    db = tmp_path / "legacy-fields.db"
    client = TestClient(create_app(db))
    legacy = {
        "id": str(uuid4()),
        "fact": PAYLOAD["fact"],
        "jd": PAYLOAD["jd"],
        "phase": "done",
        "revision": 0,
        "history": [],
        "report": [],
    }
    with connect(db, True) as con:
        con.execute(
            "INSERT INTO sessions VALUES(?,?)",
            (legacy["id"], json.dumps(legacy, ensure_ascii=False)),
        )
        aid = str(uuid4())
        con.execute(
            "INSERT INTO analyses VALUES(?,?)",
            (
                aid,
                json.dumps(
                    {
                        "role": PAYLOAD["role"],
                        "jd": PAYLOAD["jd"],
                        "fact": PAYLOAD["fact"],
                    },
                    ensure_ascii=False,
                ),
            ),
        )
    retried = client.post(
        "/api/sessions/" + legacy["id"] + "/retry", json={"revision": 0}
    )
    assert retried.status_code == 409
    started = client.post("/api/sessions", json={**PAYLOAD, "analysis_id": aid})
    assert started.status_code == 201


def test_demo_session_never_uses_live_model(tmp_path):
    """demo 会话即使交给 live worker 也只用示例模型且不改变模式。"""
    db = tmp_path / "mode-guard.db"
    client = TestClient(create_app(db))
    state = client.post("/api/sessions", json=PAYLOAD).json()

    class Live:
        """Live model double that fails if a demo session calls it."""

        mode = "live"

        def call(self, stage, data):
            """Reject any external-model invocation for demo sessions."""
            raise AssertionError("demo session must not call live model")

    assert run_job(db, Live())
    current = client.get("/api/sessions/" + state["id"]).json()
    assert current["phase"] == "asking"
    assert current["mode"] == "demo"


def test_live_session_waits_for_authorized_live_worker(tmp_path):
    """live 会话交给 demo worker 时保留队列，不降级为示例结果。"""
    db = tmp_path / "live-wait.db"
    client = TestClient(create_app(db, mode="live"))
    state = client.post("/api/sessions", json=PAYLOAD).json()
    assert not run_job(db, DemoModel())
    current = client.get("/api/sessions/" + state["id"]).json()
    assert current["phase"] == "preparing"
    assert current["mode"] == "live"


def test_worker_isolates_unexpected_job_exceptions(tmp_path, monkeypatch):
    """单个任务抛出未预期异常时 worker 记账并继续处理，不终止进程。"""
    from offerloop import worker

    monkeypatch.setattr(worker, "DEFAULT_DB", tmp_path / "worker.db")

    def explode(db, model):
        """Simulate an unexpected processing failure from one job."""
        raise KeyError("bad legacy state")

    monkeypatch.setattr(worker, "run_job", explode)
    monkeypatch.setattr("sys.argv", ["worker", "--once"])
    worker.main()
