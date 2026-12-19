"""P0 coverage and state/fault matrix across product, library, app and engine."""

import json
import os
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from offerloop.app import create_app
from offerloop.domains.interviews.engine import generate, prepare_plan, run_job
from offerloop.domains.knowledge.library import invalidate
from offerloop.infrastructure.files import LocalFiles
from offerloop.infrastructure.storage import connect, load, save
from offerloop.runtime.models import DemoModel
from offerloop.runtime.privacy import anonymize, private_terms, restore
from offerloop.tests.test_p0_platform import PAYLOAD


def _drive_to_report(client, db, model=None):
    """Advance an asking session through answers until its report phase."""
    model = model or DemoModel()
    state = client.post("/api/sessions", json=PAYLOAD).json()
    sid = state["id"]
    url = "/api/sessions/" + sid
    for _ in range(40):
        state = client.get(url).json()
        if state["phase"] == "report":
            return state
        if state["phase"] == "asking":
            response = client.post(
                url + "/answers",
                json={
                    "revision": state["revision"],
                    "key": str(uuid4()),
                    "answer": "我用样例验证了接口开发。",
                },
            )
            assert response.is_success
        assert run_job(db, model)
    raise AssertionError("session did not reach report")


def test_preview_limits_document_and_session_redaction(tmp_path):
    """Preview enforces byte/shape bounds, validates references and merges session terms."""
    db = tmp_path / "preview.db"
    client = TestClient(create_app(db))
    assert client.post("/api/privacy/preview", content=b"x" * 64001).status_code == 413
    assert client.post("/api/privacy/preview", content=b"not-json").status_code == 422
    assert (
        client.post(
            "/api/privacy/preview", json={"_preview_documents": "bad"}
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/privacy/preview",
            json={"_preview_documents": [str(uuid4())] * 11},
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/privacy/preview",
            json={"_preview_documents": ["not-a-uuid"]},
        ).status_code
        == 422
    )
    default_preview = client.post(
        "/api/privacy/preview",
        json={"_preview_documents": [], "fact": "我负责接口", "jd": "Python"},
    )
    assert default_preview.status_code == 200
    assert (
        client.post(
            "/api/privacy/preview",
            json={"_preview_query": "x" * 2001},
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/privacy/preview",
            json={"_preview_query": ["bad"]},
        ).status_code
        == 422
    )
    analysis_preview = client.post(
        "/api/privacy/preview",
        json={"fact": "我负责接口"},
    )
    assert analysis_preview.status_code == 200
    assert set(analysis_preview.json()["payload"]) == {"fact"}
    doc = client.post(
        "/api/documents",
        params={"filename": "notes.txt"},
        content="Redis 缓存使用过期时间".encode(),
    ).json()
    selected = client.post(
        "/api/privacy/preview",
        json={
            "_preview_documents": [doc["id"]],
            "fact": "我使用 Redis 缓存",
            "jd": "要求 Redis",
        },
    )
    assert selected.status_code == 200
    assert selected.json()["payload"]["references"]
    query_selected = client.post(
        "/api/privacy/preview",
        json={
            "_preview_documents": [doc["id"]],
            "fact": "我使用 Redis 缓存",
            "_preview_query": "要求 Redis",
        },
    )
    assert query_selected.status_code == 200
    assert query_selected.json()["payload"]["references"]
    assert "jd" not in query_selected.json()["payload"]
    assert "role" not in query_selected.json()["payload"]
    assert client.delete("/api/documents/" + doc["id"]).is_success
    assert (
        client.post(
            "/api/privacy/preview",
            json={
                "_preview_documents": [doc["id"]],
                "fact": "我使用 Redis 缓存",
                "jd": "要求 Redis",
            },
        ).status_code
        == 409
    )
    resume = client.post(
        "/api/resumes",
        params={"filename": "resume.md"},
        content="张三\n项目经历：负责接口开发".encode(),
    ).json()
    state = client.post(
        "/api/sessions",
        json={**PAYLOAD, "resume_id": resume["id"], "resume_revision": 0},
    )
    assert state.status_code == 409
    confirmed = client.post(
        "/api/resumes/" + resume["id"] + "/confirm",
        json={"revision": 0, "fact": "张三负责接口开发", "confirmed": True},
    ).json()
    state = client.post(
        "/api/sessions",
        json={
            **PAYLOAD,
            "fact": "张三负责接口开发",
            "resume_id": resume["id"],
            "resume_revision": confirmed["revision"],
        },
    ).json()
    assert (
        client.post(
            "/api/privacy/preview", json={"_preview_session": str(uuid4())}
        ).status_code
        == 422
    )
    preview = client.post(
        "/api/privacy/preview",
        json={"_preview_session": state["id"], "answer": "张三负责接口开发"},
    )
    assert preview.status_code == 200
    assert preview.json()["payload"]["answer"] == "[个人信息1]负责接口开发"


def test_role_target_and_document_validation_branches(tmp_path, monkeypatch):
    """Role/target conflicts, upload validation and missing-file errors stay explicit."""
    db = tmp_path / "admin.db"
    client = TestClient(create_app(db))
    assert (
        client.put(
            "/api/role-profiles/不存在", json={"name": "n", "jd": "", "revision": 0}
        ).status_code
        == 404
    )
    assert client.delete("/api/role-profiles/AI 应用开发").is_success
    assert (
        client.put(
            "/api/role-profiles/AI 应用开发",
            json={"name": "n", "jd": "", "revision": 0},
        ).status_code
        == 404
    )
    missing = str(uuid4())
    assert client.delete("/api/targets/" + missing).status_code == 404
    assert client.get("/api/targets/" + missing).status_code == 404
    assert (
        client.put("/api/targets/" + missing, json={"name": "n", "jd": ""}).status_code
        == 404
    )
    target = client.post("/api/targets", json={"name": "岗位", "jd": "JD"}).json()
    assert (
        client.put(
            "/api/targets/" + target["id"],
            json={"name": "冲突", "jd": "JD", "revision": 7},
        ).status_code
        == 409
    )
    updated = client.put(
        "/api/targets/" + target["id"],
        json={"name": "新名称", "jd": "新 JD", "revision": 0},
    ).json()
    assert updated["revision"] == 1
    unguarded = client.put(
        "/api/targets/" + target["id"],
        json={"name": "再改", "jd": "JD"},
    )
    assert unguarded.status_code == 200
    assert unguarded.json()["revision"] == 2

    for name in ("bad.exe", "a/b.txt", "x" * 151 + ".txt"):
        assert (
            client.post(
                "/api/documents", params={"filename": name}, content=b"text"
            ).status_code
            == 422
        )
    with monkeypatch.context() as patch:

        def fail_extract(*args):
            """Simulate a parser failure."""
            raise ValueError("解析失败")

        patch.setattr("offerloop.domains.roles.product.extract", fail_extract)
        assert (
            client.post(
                "/api/documents",
                params={"filename": "a.txt"},
                content=b"text",
            ).status_code
            == 422
        )
    assert (
        client.put(
            "/api/documents/" + str(uuid4()),
            params={"filename": "a.txt", "expected_version": "old"},
            content=b"replacement",
        ).status_code
        == 404
    )
    doc = client.post(
        "/api/documents",
        params={"filename": "a.txt"},
        content=b"original text",
    ).json()
    assert (
        client.put(
            "/api/documents/" + doc["id"],
            params={"filename": "a.txt", "expected_version": "stale"},
            content=b"replacement",
        ).status_code
        == 409
    )
    replaced = client.put(
        "/api/documents/" + doc["id"],
        params={"filename": "a.txt", "expected_version": doc["version"]},
        content=b"replacement text",
    )
    assert replaced.status_code == 200
    assert client.get("/api/documents/" + str(uuid4())).status_code == 404
    assert client.get("/api/documents/" + doc["id"]).content == b"replacement text"
    with connect(db, True) as con:
        con.execute(
            "UPDATE documents SET original=? WHERE id=?",
            (b"offerloop-file:" + b"0" * 32, doc["id"]),
        )
    assert client.get("/api/documents/" + doc["id"]).status_code == 410

    full_db = tmp_path / "full.db"
    full_client = TestClient(create_app(full_db))
    with connect(full_db, True) as con:
        for index in range(100):
            con.execute(
                "INSERT INTO documents VALUES(?,?,?,?,?)",
                (str(uuid4()), f"d{index}.txt", "text", "v" * 64, b"x"),
            )
    assert (
        full_client.post(
            "/api/documents", params={"filename": "new.txt"}, content=b"text"
        ).status_code
        == 409
    )


def test_analysis_live_model_factory_and_missing_lookup(tmp_path, monkeypatch):
    """Live analysis uses the configured ledger/workspace privacy database."""
    monkeypatch.setenv("OFFERLOOP_LEDGER", str(tmp_path / "ledger.db"))
    created = []

    class FakeLiveModel:
        """Model double returning a valid partition without external calls."""

        mode = "live"

        def __init__(self, ledger, privacy_db=None):
            """Store constructor arguments for boundary assertions."""
            self.ledger = ledger
            self.privacy_db = privacy_db
            created.append(self)

        def call(self, stage, data):
            """Partition JD clauses into duties and requirements."""
            parts = data["jd"]
            return {
                "duties": [p for p in parts if "负责" in p],
                "required": [p for p in parts if "负责" not in p],
                "bonus": [],
                "rewrite": data["fact"],
            }

    monkeypatch.setattr("offerloop.domains.roles.product.LiveModel", FakeLiveModel)
    db = tmp_path / "live-analysis.db"
    client = TestClient(create_app(db, mode="live"))
    result = client.post(
        "/api/analysis",
        json={
            "fact": "负责接口开发",
            "jd": "负责接口开发；要求 Redis",
            "role": "后端开发",
            "confirmed": True,
        },
    )
    assert result.status_code == 200
    assert result.json()["method"] == "模型分类 · 原文已核验"
    assert len(created) == 1
    assert created[0].ledger == Path(os.environ["OFFERLOOP_LEDGER"])
    assert created[0].privacy_db == db
    assert client.get("/api/analysis/" + str(uuid4())).status_code == 404


def test_start_idempotency_job_limit_and_analysis_association(tmp_path):
    """Start keys deduplicate by content, queue caps reject and analyses pass gaps."""
    db = tmp_path / "start.db"
    client = TestClient(create_app(db))
    key = str(uuid4())
    payload = {**PAYLOAD, "start_key": key}
    first = client.post("/api/sessions", json=payload)
    assert first.status_code == 201
    again = client.post("/api/sessions", json=payload)
    assert again.status_code == 201
    assert again.json()["id"] == first.json()["id"]
    assert (
        client.post(
            "/api/sessions",
            json={**payload, "fact": "另一份不同的已确认事实内容"},
        ).status_code
        == 409
    )
    second = client.post("/api/sessions", json={**PAYLOAD, "start_key": str(uuid4())})
    assert second.status_code == 201
    assert (
        client.post(
            "/api/sessions", json={**PAYLOAD, "start_key": str(uuid4())}
        ).status_code
        == 429
    )

    assoc_db = tmp_path / "assoc.db"
    assoc = TestClient(create_app(assoc_db))
    analysis = assoc.post(
        "/api/analysis",
        json={
            "fact": "我负责接口开发",
            "jd": "要求 Python",
            "role": "后端开发",
            "confirmed": True,
        },
    ).json()
    assert "Python" in analysis["missing"]
    assert (
        assoc.post(
            "/api/sessions",
            json={
                **PAYLOAD,
                "fact": "我负责接口开发",
                "jd": "要求 Python",
                "role": "后端开发",
                "analysis_id": str(uuid4()),
            },
        ).status_code
        == 409
    )
    assert (
        assoc.post(
            "/api/sessions",
            json={
                **PAYLOAD,
                "fact": "不同的经历",
                "jd": "要求 Python",
                "role": "后端开发",
                "analysis_id": analysis["id"],
            },
        ).status_code
        == 409
    )
    started = assoc.post(
        "/api/sessions",
        json={
            **PAYLOAD,
            "fact": "我负责接口开发",
            "jd": "要求 Python",
            "role": "后端开发",
            "analysis_id": analysis["id"],
        },
    )
    assert started.status_code == 201
    sid = started.json()["id"]
    assert run_job(assoc_db, DemoModel())
    with connect(assoc_db) as con:
        saved = load(con, sid)
    assert saved["gaps"] == analysis["missing"] + analysis["weak"]
    assert saved["plan"][3].startswith("岗位要求提到Python")

    doc = assoc.post(
        "/api/documents",
        params={"filename": "ref.txt"},
        content="Python 接口测试资料".encode(),
    ).json()
    selected = assoc.post(
        "/api/preparation",
        json={
            **PAYLOAD,
            "fact": "我负责接口开发",
            "jd": "要求 Python",
            "role": "后端开发",
            "documents": [doc["id"]],
        },
    )
    assert selected.status_code == 200
    assert selected.json()["source_status"] == "已选授权资料"
    assert selected.json()["sources"]
    builtin = assoc.post(
        "/api/preparation",
        json={
            **PAYLOAD,
            "fact": "我负责接口开发",
            "jd": "要求 Python",
            "role": "后端开发",
        },
    )
    assert builtin.json()["source_status"] == "内置参考资料"
    general = assoc.post(
        "/api/preparation",
        json={
            **PAYLOAD,
            "fact": "我负责接口开发",
            "jd": "要求 Python",
            "role": "后端开发",
            "practice_mode": "general",
            "analysis_id": analysis["id"],
        },
    )
    assert general.status_code == 200
    assert general.json()["notice"] == "通用练习不计算 JD 匹配分"


def test_session_state_transition_rejection_matrix(tmp_path):
    """Out-of-order, stale, duplicate, archived and empty actions return guarded errors."""
    db = tmp_path / "matrix.db"
    client = TestClient(create_app(db))
    state = client.post("/api/sessions", json=PAYLOAD).json()
    sid = state["id"]
    url = "/api/sessions/" + sid
    early = client.post(
        url + "/answers",
        json={"revision": 0, "key": str(uuid4()), "answer": "太早"},
    )
    assert early.status_code == 409
    assert client.post(url + "/finish", json={"revision": 0}).status_code == 409
    assert run_job(db, DemoModel())
    state = client.get(url).json()
    assert state["phase"] == "asking"
    assert (
        client.post(url + "/finish", json={"revision": state["revision"]}).status_code
        == 409
    )
    assert (
        client.post(
            url + "/answers",
            json={"revision": 99, "key": str(uuid4()), "answer": "旧版本"},
        ).status_code
        == 409
    )
    key = str(uuid4())
    first = client.post(
        url + "/answers",
        json={"revision": state["revision"], "key": key, "answer": "第一答"},
    )
    assert first.is_success and first.json()["phase"] == "deciding"
    duplicate = client.post(
        url + "/answers",
        json={"revision": state["revision"], "key": key, "answer": "第一答"},
    )
    assert duplicate.status_code == 200
    assert duplicate.json()["phase"] == "deciding"
    assert (
        client.post(
            url + "/answers",
            json={"revision": state["revision"], "key": key, "answer": "不同答案"},
        ).status_code
        == 409
    )
    deciding = first.json()
    for action, payload in (
        ("practice", {"revision": deciding["revision"]}),
        ("skip", {"revision": deciding["revision"]}),
        ("pause", {"revision": deciding["revision"]}),
        ("resume", {"revision": deciding["revision"]}),
        ("finish", {"revision": deciding["revision"]}),
        ("retry", {"revision": deciding["revision"]}),
    ):
        assert client.post(url + "/" + action, json=payload).status_code == 409
    assert (
        client.post(
            url + "/answers",
            json={
                "revision": deciding["revision"],
                "key": str(uuid4()),
                "answer": "阶段不对",
            },
        ).status_code
        == 409
    )
    assert run_job(db, DemoModel())
    state = client.get(url).json()
    assert state["phase"] == "asking"
    skipped = client.post(url + "/skip", json={"revision": state["revision"]})
    assert skipped.is_success and skipped.json()["phase"] == "deciding"
    assert run_job(db, DemoModel())
    state = client.get(url).json()
    assert state["phase"] == "asking"
    paused = client.post(url + "/pause", json={"revision": state["revision"]})
    assert paused.json()["phase"] == "paused"
    assert (
        client.post(
            url + "/answers",
            json={
                "revision": paused.json()["revision"],
                "key": str(uuid4()),
                "answer": "暂停时提交",
            },
        ).status_code
        == 409
    )
    assert (
        client.post(
            url + "/skip", json={"revision": paused.json()["revision"]}
        ).status_code
        == 409
    )
    resumed = client.post(url + "/resume", json={"revision": paused.json()["revision"]})
    assert resumed.json()["phase"] == "asking"
    assert (
        client.post(
            url + "/resume", json={"revision": resumed.json()["revision"]}
        ).status_code
        == 409
    )
    assert client.post("/api/sessions/" + str(uuid4()) + "/archive").status_code == 404
    archived = client.post(url + "/archive")
    assert archived.json() == {"archived": True, "recoverable": True}
    assert client.get(url).status_code == 410
    assert (
        client.post(
            url + "/answers",
            json={
                "revision": resumed.json()["revision"],
                "key": str(uuid4()),
                "answer": "归档后提交",
            },
        ).status_code
        == 410
    )
    archive_list = client.get("/api/sessions-archive").json()
    assert any(item["id"] == sid for item in archive_list)
    assert client.post(url + "/restore").is_success
    assert client.get(url).json()["phase"] == "asking"
    assert client.post(url + "/restore").is_success
    finished = client.post(
        url + "/finish", json={"revision": resumed.json()["revision"]}
    )
    assert finished.is_success and finished.json()["phase"] == "scoring"
    assert run_job(db, DemoModel())
    report = client.get(url).json()
    assert report["phase"] == "report"
    assert [row["status"] for row in report["report"]] == ["demo", "skipped"]


def test_practice_retry_pending_and_no_candidate(tmp_path):
    """Practice retry only requeues pending assessments and rejects complete reports."""
    db = tmp_path / "practice.db"
    client = TestClient(create_app(db))
    state = _drive_to_report(client, db)
    assert state["phase"] == "report"
    url = "/api/sessions/" + state["id"]

    class TimeoutModel(DemoModel):
        """Simulate a failed practice scoring request."""

        def call(self, stage, data):
            """Raise timeout for every scoring call to force pending retry state."""
            raise TimeoutError()

    assert (
        client.post(url + "/retry", json={"revision": state["revision"]}).status_code
        == 409
    )
    with connect(db, True) as con:
        current = load(con, state["id"])
        original = [dict(row) for row in current["report"]]
        current["report"] = [
            {**row, "verdict": "达标", "status": "demo"} for row in original
        ]
        save(con, current)
    state = client.get(url).json()
    assert (
        client.post(url + "/practice", json={"revision": state["revision"]}).status_code
        == 409
    )
    with connect(db, True) as con:
        current = load(con, state["id"])
        current["report"] = original
        save(con, current)
    state = client.get(url).json()
    started = client.post(url + "/practice", json={"revision": state["revision"]})
    assert started.is_success and started.json()["phase"] == "practice"
    state = started.json()
    answered = client.post(
        url + "/answers",
        json={
            "revision": state["revision"],
            "key": str(uuid4()),
            "answer": "我会固定样例并统计命中率。",
        },
    )
    assert answered.is_success and answered.json()["phase"] == "review"
    assert run_job(db, TimeoutModel())
    state = client.get(url).json()
    assert state["phase"] == "done"
    assert state["practice"]["result"]["status"] == "pending"
    retried = client.post(url + "/retry", json={"revision": state["revision"]})
    assert retried.is_success and retried.json()["phase"] == "review"
    assert run_job(db, DemoModel())
    state = client.get(url).json()
    assert state["practice"]["result"]["status"] == "demo"
    assert (
        client.post(url + "/retry", json={"revision": state["revision"]}).status_code
        == 409
    )


def test_engine_plan_repair_citations_and_expiry():
    """Plan preparation keeps valid questions, verifies citations and falls back bounded."""

    class Scripted:
        """Return scripted responses or raise scripted exceptions."""

        mode = "live"

        def __init__(self, outcomes):
            """Store response/exception sequence and call inputs."""
            self.outcomes = list(outcomes)
            self.calls = []

        def call(self, stage, data):
            """Pop the next scripted outcome for the requested stage."""
            self.calls.append((stage, data))
            outcome = self.outcomes.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

    refs = [{"id": "r", "version": "v1", "content": "缓存有效期与失效策略"}]
    data = {"fact": "我实现接口", "jd": "Python", "references": refs}
    valid = {
        "questions": [f"有效问题{i}？" for i in range(8)],
        "citations": {
            "0": {"id": "r", "quote": "缓存有效期"},
            "1": {"id": "missing", "quote": "缓存"},
            "2": {"id": "r", "quote": "不存在的引文"},
        },
    }
    model = Scripted([None, valid])
    plan = prepare_plan(model, data, False)
    assert model.calls[0][1]["repair"] is False
    assert model.calls[1][1]["repair"] is True
    assert plan["fallback"] is False
    assert plan["questions"] == valid["questions"]
    assert list(plan["citations"]) == ["0"]
    citation = plan["citations"]["0"]
    assert citation == {
        "id": "r",
        "version": "v1",
        "start": refs[0]["content"].index("缓存有效期"),
        "length": len("缓存有效期"),
    }

    partial = {"questions": [f"部分问题{i}？" for i in range(7)]}
    fallback = prepare_plan(Scripted([partial, partial]), data, False)
    assert fallback["fallback"] is True
    assert fallback["questions"][:7] == partial["questions"]
    assert fallback["template_indices"] == [7]
    assert len(fallback["questions"]) == 8

    repaired = prepare_plan(Scripted([ValueError("bad"), valid]), data, False)
    assert repaired["fallback"] is False
    assert len(repaired["questions"]) == 8

    class NeverCalled:
        """Model that must not be invoked for an expired operation."""

        mode = "live"

        def call(self, stage, data):
            """Fail if unexpectedly invoked."""
            raise AssertionError("expired operations must not call the model")

    expired = prepare_plan(NeverCalled(), data, True)
    assert expired["fallback"] is True
    assert len(expired["questions"]) == 8
    assert expired["template_indices"] == list(range(8))
    assert generate(NeverCalled(), "plan", data, expired=True) is None


def test_library_collections_limits_restore_and_invalidate(tmp_path):
    """Collections cap at thirty, restoration validates versions and invalidation clears refs."""
    db = tmp_path / "library-edges.db"
    client = TestClient(create_app(db))
    assert client.post("/api/documents/" + str(uuid4()) + "/recover").status_code == 404
    doc = client.post(
        "/api/documents",
        params={"filename": "doc.txt"},
        content="Redis 缓存与事务".encode(),
    ).json()
    key = doc["id"]
    assert client.get("/api/documents/" + str(uuid4()) + "/versions").status_code == 404
    assert (
        client.post(
            "/api/documents/" + str(uuid4()) + "/restore",
            json={"version": "0" * 64, "expected_version": "1" * 64},
        ).status_code
        == 404
    )
    assert (
        client.put(
            "/api/documents/" + str(uuid4()) + "/collection",
            json={"collection_id": None},
        ).status_code
        == 404
    )
    collection = client.post("/api/collections", json={"name": "集合"}).json()
    assert (
        client.put(
            "/api/documents/" + key + "/collection",
            json={"collection_id": str(uuid4())},
        ).status_code
        == 404
    )
    assert client.get("/api/collections").json()[0]["documents"] == 0
    assert client.put(
        "/api/documents/" + key + "/collection",
        json={"collection_id": collection["id"]},
    ).is_success
    assert client.get("/api/collections").json()[0]["documents"] == 1
    assert (
        client.post(
            "/api/documents/" + key + "/restore",
            json={"version": "0" * 64, "expected_version": "1" * 64},
        ).status_code
        == 409
    )
    assert (
        client.post(
            "/api/documents/" + key + "/restore",
            json={"version": "0" * 64, "expected_version": doc["version"]},
        ).status_code
        == 404
    )
    for index in range(29):
        assert (
            client.post("/api/collections", json={"name": f"集合{index}"}).status_code
            == 201
        )
    assert client.post("/api/collections", json={"name": "超限"}).status_code == 409
    state = client.post(
        "/api/sessions",
        json={
            **PAYLOAD,
            "fact": "我做过 Redis 缓存",
            "jd": "Redis",
            "documents": [key],
        },
    ).json()
    with connect(db, True) as con:
        invalidate(con, key)
    with connect(db) as con:
        saved = load(con, state["id"])
    assert all(ref.get("document_id") != key for ref in saved["refs"])
    assert client.delete("/api/collections/" + collection["id"]).json()[
        "documents_preserved"
    ]
    assert client.get("/api/documents").json()[0]["id"] == key


def test_local_files_and_privacy_nested_values(tmp_path):
    """Local file adapter enforces opaque IDs and nested privacy values round-trip."""
    db = tmp_path / "files.db"
    files = LocalFiles(db)
    with pytest.raises(ValueError):
        files.path("../escape")
    reference = files.put(b"stored bytes")
    assert files.get(reference) == b"stored bytes"
    assert files.get(b"legacy raw bytes") == b"legacy raw bytes"
    with pytest.raises(ValueError):
        files.get(b"offerloop-file:invalid")
    with pytest.raises(FileNotFoundError):
        files.get(b"offerloop-file:" + b"0" * 32)
    with pytest.raises(RuntimeError):
        files.remove(reference)

    assert private_terms(None) == set()
    assert private_terms(tmp_path / "no-resume-table.db") == set()
    payload = {
        "answer": "张三负责接口，电话 13800138000。",
        "items": [{"contact": "张三", "note": "无敏感"}],
        "count": 2,
        "empty": None,
    }
    clean, mapping = anonymize(payload, {"张三"})
    assert "张三" not in json.dumps(clean, ensure_ascii=False)
    assert "13800138000" not in json.dumps(clean, ensure_ascii=False)
    assert restore(clean, mapping) == {
        "answer": "张三负责接口，电话 13800138000。",
        "items": [{"contact": "张三", "note": "无敏感"}],
        "count": 2,
        "empty": None,
    }
    assert restore("[个人信息缺少]", {}) == "[个人信息缺少]"
    assert restore(["[个人信息1]"], {"[个人信息1]": "李四"}) == ["李四"]
    assert restore({"x": "[个人信息1]"}, {"[个人信息1]": "李四"}) == {"x": "李四"}


def test_progress_projection_filters_and_statuses(tmp_path):
    """Progress rebuilds pending, resolved and role-filtered observations with documented states."""
    db = tmp_path / "progress-edges.db"
    client = TestClient(create_app(db))

    def insert(state):
        """Persist a synthetic session row directly for projection checks."""
        with connect(db, True) as con:
            con.execute(
                "INSERT INTO sessions VALUES(?,?)", (state["id"], json.dumps(state))
            )

    insert(
        {
            "id": "legacy-resolved",
            "role": "开发",
            "phase": "done",
            "history": [
                {"question": "q0", "answer": "a0"},
                {"question": "q1", "answer": ""},
                {"question": "q2", "answer": "a2"},
                {"question": "q3", "answer": "a3"},
                {"question": "q4", "answer": "a4"},
            ],
            "report": [
                {"status": "pending"},
                {"status": "skipped"},
                {
                    "status": "live",
                    "verdict": "待改进",
                    "quote": "a2",
                    "feedback": "补充验证",
                },
                {"status": "live", "verdict": "达标", "quote": "a3"},
            ],
            "practice": {
                "original": 2,
                "result": {"status": "live", "verdict": "达标"},
            },
        }
    )
    skill = {
        "hash": "h",
        "version": "v1",
        "topics": [
            {"key": "t-live", "name": "实践"},
            {"key": "t-demo", "name": "示例"},
            {"key": "t-pending", "name": "待评"},
        ],
    }
    insert(
        {
            "id": "live-weak",
            "role": "测试",
            "phase": "report",
            "skill": skill,
            "history": [{"question": "q", "answer": "a", "main_index": 0}],
            "report": [
                {"status": "live", "verdict": "待改进", "quote": "a", "feedback": "x"}
            ],
        }
    )
    insert(
        {
            "id": "demo-only",
            "role": "测试",
            "phase": "report",
            "skill": skill,
            "history": [{"question": "q", "answer": "a", "main_index": 1}],
            "report": [{"status": "demo", "verdict": "证据不足"}],
        }
    )
    insert(
        {
            "id": "pending-only",
            "role": "测试",
            "phase": "deciding",
            "skill": skill,
            "history": [{"question": "q", "answer": "a", "main_index": 2}],
            "report": [{"status": "new"}],
        }
    )
    result = client.get("/api/progress", params={"role": "开发"}).json()
    assert len(result["profiles"]) == 1
    profile = result["profiles"][0]
    assert profile["role"] == "开发"
    topic = profile["topics"]["legacy"]
    assert topic["pending"] == 2
    assert topic["status"] == "有实践证据"
    assert [task["status"] for task in result["tasks"]] == ["复测达标"]
    all_profiles = client.get("/api/progress").json()["profiles"]
    statuses = {
        p["role"] + ":" + (p["skill_version"] or "none"): p["topics"]
        for p in all_profiles
    }
    assert statuses
    testing_profiles = [p for p in all_profiles if p["role"] == "测试"]
    assert len(testing_profiles) == 1
    by_key = {
        key: topic["status"] for key, topic in testing_profiles[0]["topics"].items()
    }
    assert by_key["t-live"] == "证据待补充"
    assert by_key["t-demo"] == "仅示例"
    assert by_key["t-pending"] == "待评"
    assert [
        task["status"]
        for task in client.get("/api/progress", params={"role": "测试"}).json()["tasks"]
    ] == ["待复练", "示例任务"]
