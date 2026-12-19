"""Additional product, engine, account, app factory and quota edge regressions."""

import hashlib
import sqlite3
import time
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from offerloop import app as app_module
from offerloop.api.accounts import account_app
from offerloop.app import create_app
from offerloop.domains.interviews.engine import prepare_plan, process, run_job
from offerloop.domains.roles.product import (
    Analysis,
    classify,
    clause_spans,
    locate,
    rewrite_provenance,
    selected_refs,
)
from offerloop.infrastructure.storage import connect
from offerloop.runtime.models import DemoModel, LiveModel
from offerloop.runtime.privacy import anonymize
from offerloop.tests.test_p0_platform import PAYLOAD


class ScriptedModel:
    """Return a fixed sequence of outputs for model calls."""

    mode = "live"

    def __init__(self, outcomes):
        """Store scripted outputs and call records."""
        self.outcomes = list(outcomes)
        self.calls = []

    def call(self, stage, data):
        """Pop and return the next output or raise it."""
        self.calls.append((stage, data))
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def test_product_provenance_helpers_cover_edge_ranges(tmp_path):
    """Helper offsets, missing quotes and duplicate rewrite clauses stay bounded."""
    assert clause_spans("   ") == []
    spans = clause_spans("  A。")
    assert spans == [{"start": 2, "end": 3, "quote": "A"}]
    assert locate("missing", "abc") is None
    unlocated = locate("A", "A", [{"title": "其他", "text": "B"}])
    assert unlocated == {"start": 0, "end": 1, "quote": "A"}
    base = {
        "fact_id": "pasted:abc",
        "fact_version": "v",
        "resume_id": None,
        "resume_revision": None,
    }
    mapped = rewrite_provenance("A。", "A。A。", base)
    assert len(mapped["clauses"]) == 1
    assert mapped["clauses"][0]["original"]["quote"] == "A"
    db = tmp_path / "refs.db"
    TestClient(create_app(db))
    with connect(db) as con:
        assert selected_refs(con, [], "query") == []


def test_product_model_media_repairs_invalid_rewrite_and_missing_key():
    """Invalid rewrites and missing response keys trigger repair without losing provenance."""

    class BadRewrite:
        """First response rewrites original clauses, second is valid."""

        def __init__(self):
            """Track attempted calls."""
            self.calls = []

        def call(self, stage, data):
            """Return valid partitions with one invalid then valid rewrite."""
            self.calls.append(stage)
            rewrite = (
                "伪造改写"
                if len(self.calls) == 1
                else "负责接口开发。使用 Redis 缓存。"
            )
            return {
                "duties": ["负责接口开发"],
                "required": ["要求 Redis"],
                "bonus": [],
                "rewrite": rewrite,
            }

    class MissingField:
        """Omit rewrite on the first attempt and return a valid draft later."""

        def __init__(self):
            """Track attempted calls."""
            self.calls = []

        def call(self, stage, data):
            """Return a response missing the rewrite key first."""
            self.calls.append(stage)
            if len(self.calls) == 1:
                return {
                    "duties": ["负责接口开发"],
                    "required": ["要求 Redis"],
                    "bonus": [],
                }
            return {
                "duties": ["负责接口开发"],
                "required": ["要求 Redis"],
                "bonus": [],
                "rewrite": "负责接口开发。使用 Redis 缓存。",
            }

    data = Analysis(
        fact="负责接口开发。使用 Redis 缓存。",
        jd="负责接口开发；要求 Redis",
        role="后端开发",
        confirmed=True,
    )
    rewrite_model = BadRewrite()
    result = classify(data, rewrite_model)
    assert len(rewrite_model.calls) == 2
    assert result["method"] == "模型分类 · 原文已核验"
    assert result["rewrite"] == data.fact
    missing_model = MissingField()
    repaired = classify(data, missing_model)
    assert len(missing_model.calls) == 2
    assert repaired["method"] == "模型分类 · 原文已核验"


def test_role_profile_update_existing_target_and_remove_linked(tmp_path):
    """Repeated profile edits update one target and deletion removes its template link."""
    client = TestClient(create_app(tmp_path / "roles-edge.db"))
    key = "AI 应用开发"
    first = client.put(
        "/api/role-profiles/" + key,
        json={"name": "自定义岗位", "jd": "第一版 JD", "revision": 0},
    )
    assert first.status_code == 200
    target_id = first.json()["id"]
    assert target_id
    listed = next(
        item for item in client.get("/api/role-profiles").json() if item["key"] == key
    )
    assert listed["id"] == target_id
    second = client.put(
        "/api/role-profiles/" + key,
        json={
            "name": "更新岗位",
            "jd": "第二版 JD",
            "revision": listed["revision"],
        },
    )
    assert second.status_code == 200
    assert second.json()["id"] == target_id
    assert second.json()["revision"] == listed["revision"] + 1
    assert client.delete("/api/role-profiles/" + key).is_success
    assert client.get("/api/targets/" + target_id).status_code == 404
    assert all(item["key"] != key for item in client.get("/api/role-profiles").json())


def test_engine_question_cap_template_duplicate_and_unknown_stages(tmp_path):
    """Plan parser stops at twelve model questions and skips duplicate templates."""
    data = {"fact": "我实现接口", "jd": "要求 Python", "references": []}
    twelve = [f"问题{i}？" for i in range(12)]
    plan = prepare_plan(
        ScriptedModel([{"questions": twelve, "citations": {}}]), data, False
    )
    assert plan["fallback"] is False
    assert plan["questions"] == twelve

    template = DemoModel().call("plan", data)["questions"]
    partial = [template[0]] + [f"其他{i}？" for i in range(6)]
    duplicate = prepare_plan(
        ScriptedModel(
            [
                {"questions": partial, "citations": {}},
                {"questions": partial, "citations": {}},
            ]
        ),
        data,
        False,
    )
    assert duplicate["fallback"] is True
    assert duplicate["template_indices"] == [7]
    assert duplicate["questions"][7] == template[1]

    state = {
        "id": "no-focus",
        "phase": "preparing",
        "fact": "我实现接口",
        "jd": "要求 Python",
        "role": "后端开发",
        "history": [],
        "report": [],
        "index": 0,
        "followed": False,
        "refs": [],
    }
    process(state, "plan", DemoModel(), False, lambda current: None)
    assert state["phase"] == "asking"
    assert len(state["plan"]) == 8
    assert (
        process(state, "unknown-stage", DemoModel(), False, lambda current: None)
        is None
    )

    db = tmp_path / "unknown-stage.db"
    client = TestClient(create_app(db))
    started = client.post("/api/sessions", json=PAYLOAD).json()
    assert run_job(db, DemoModel())
    with connect(db, True) as con:
        con.execute(
            "INSERT INTO jobs(session,stage) VALUES(?,?)",
            (started["id"], "unknown-stage"),
        )
    assert run_job(db, DemoModel())
    saved = client.get("/api/sessions/" + started["id"]).json()
    assert saved["phase"] == "asking"


def test_account_gateway_static_body_limit_and_user_cap(tmp_path):
    """Gateway passes static paths, rejects oversized bodies and caps registrations."""
    root = tmp_path / "users"
    client = TestClient(account_app(root))
    assert client.get("/").status_code in (200, 404)
    assert client.post("/api/auth/register", content=b"x" * 5000).status_code == 422
    with sqlite3.connect(root / "accounts.db") as con:
        con.executemany(
            "INSERT INTO users VALUES(?,?,?,?)",
            [(str(uuid4()), f"user{index}", b"salt", b"hash") for index in range(50)],
        )
    full = client.post(
        "/api/auth/register",
        json={"username": "newuser", "password": "synthetic-password"},
    )
    assert full.status_code == 429


def test_app_factories_and_model_daily_quota(tmp_path, monkeypatch):
    """Live/multi-user app factories construct, and exhausted daily quota refuses calls."""
    monkeypatch.setattr(app_module, "DEFAULT_DB", tmp_path / "interviews.db")
    live = app_module.live_app()
    assert TestClient(live).get("/api/health").status_code == 200
    monkeypatch.setenv("OFFERLOOP_DATA_DIR", str(tmp_path / "users"))
    multi = app_module.multi_user_app()
    me = TestClient(multi).get("/api/auth/me")
    assert me.status_code == 200 and me.json()["authenticated"] is False

    ledger = tmp_path / "ledger.db"
    privacy = tmp_path / "privacy.db"
    monkeypatch.setattr("offerloop.runtime.models.model_key", lambda: "synthetic-key")
    model = LiveModel(ledger, privacy_db=privacy)
    owner = hashlib.sha256(str(privacy).encode()).hexdigest()
    day = time.strftime("%Y-%m-%d", time.gmtime())
    with sqlite3.connect(ledger) as con:
        con.execute("INSERT INTO user_reservations VALUES(?,?,?)", (owner, day, 1.0))
    sent = []

    def fail_post(*args, **kwargs):
        """Record unexpected outbound network attempts."""
        sent.append((args, kwargs))
        raise AssertionError("quota guard must run before network")

    monkeypatch.setattr("offerloop.runtime.models.httpx.post", fail_post)
    with pytest.raises(RuntimeError, match="今日体验额度已用完"):
        model.call("follow", {"answer": "不应外发"})
    assert sent == []
    assert anonymize({"answer": "A"}, {""})[0] == {"answer": "A"}
