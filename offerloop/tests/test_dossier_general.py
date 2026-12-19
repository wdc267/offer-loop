"""Confirmed dossier records and JD-free practice at external API boundaries."""

from fastapi.testclient import TestClient
from offerloop.app import create_app
from offerloop.domains.interviews.engine import run_job
from offerloop.runtime.models import DemoModel
from offerloop.infrastructure.storage import connect
from offerloop.tests.test_p0_platform import PAYLOAD
import json
from uuid import uuid4


def test_general_practice_ignores_old_jd_and_analysis(tmp_path):
    """通用练习会忽略旧 JD 与分析，且不返回题目或锚点。"""
    db = tmp_path / "general.db"
    client = TestClient(create_app(db))
    preview = client.post(
        "/api/preparation", json={**PAYLOAD, "practice_mode": "general"}
    ).json()
    assert preview["practice_mode"] == "general"
    assert preview["budget"]["platform_total_limit_cny"] == 5
    assert preview["budget"]["analysis_max_reservation_cny"] == 0.1
    assert "questions" not in preview and "anchors" not in json.dumps(preview)
    assert client.post("/api/sessions", json={**PAYLOAD, "jd": ""}).status_code == 422
    state = client.post(
        "/api/sessions",
        json={
            **PAYLOAD,
            "practice_mode": "general",
            "analysis_id": "00000000-0000-0000-0000-000000000000",
        },
    ).json()
    with connect(db) as con:
        stored = json.loads(
            con.execute(
                "SELECT data FROM sessions WHERE id=?", (state["id"],)
            ).fetchone()[0]
        )
    assert stored["jd"] == "" and not stored.get("gaps")
    run_job(db, DemoModel())
    result = client.get("/api/sessions/" + state["id"]).json()
    assert result["phase"] == "asking" and result["practice_mode"] == "general"


def test_start_retransmit_is_idempotent_and_changed_body_conflicts(tmp_path):
    """同一开始标识重传返回原会话，资料变化后复用标识返回冲突。"""
    db = tmp_path / "starts.db"
    client = TestClient(create_app(db))
    payload = {**PAYLOAD, "start_key": str(uuid4())}
    first = client.post("/api/sessions", json=payload).json()
    assert client.post("/api/sessions", json=payload).json()["id"] == first["id"]
    assert (
        client.post("/api/sessions", json={**payload, "fact": "不同经历"}).status_code
        == 409
    )
    run_job(db, DemoModel())
    assert client.post("/api/sessions", json=payload).json()["phase"] == "asking"
    with connect(db) as con:
        assert con.execute("SELECT count(*) FROM sessions").fetchone()[0] == 1
        assert con.execute("SELECT count(*) FROM jobs").fetchone()[0] == 0


def test_dossier_save_confirms_all_records_and_updates_resume_fact(tmp_path):
    """整档保存会一次确认全部记录、合并经历并推进简历版本，同时保持旧会话快照与过期守卫。"""
    db = tmp_path / "dossier.db"
    client = TestClient(create_app(db))
    resume = client.post(
        "/api/resumes?filename=facts.txt",
        content=(
            "个人信息\n姓名：李四\n联系电话：13800138000\n"
            "教育经历\n计算机专业\n"
            "项目经历\n我负责 Python 接口。\n"
            "专业技能\nPython"
        ).encode(),
    ).json()
    base = "/api/resumes/" + resume["id"]
    assert [item["title"] for item in resume["sections"]] == [
        "个人信息",
        "教育经历",
        "项目经历",
        "专业技能",
    ]
    value = client.get(base + "/dossier").json()
    assert {r["kind"] for r in value["records"]} == {
        "other",
        "education",
        "project",
        "skills",
    }
    assert client.get(base + "/facts").json()["records"] == []
    value["records"][2]["organization"] = "课程项目小组"
    value["records"][2]["role"] = "接口开发"
    value["records"][2]["start_date"] = "2026.06"
    value["records"][2]["confirmed"] = False
    saved = client.put(base + "/dossier", json=value).json()
    assert saved["revision"] == 1
    assert saved["resume_revision"] == resume["revision"] + 1
    assert saved["stale"] is False
    assert all(record["confirmed"] for record in saved["records"])
    assert len(client.get(base + "/facts").json()["records"]) == 4
    updated = client.get(base).json()
    assert updated["confirmed"] is True
    assert updated["revision"] == saved["resume_revision"]
    assert "【个人信息】" in updated["fact"] and "【项目经历】" in updated["fact"]
    assert "组织：课程项目小组；角色：接口开发；时间：2026.06" in updated["fact"]
    assert "我负责 Python 接口。" in updated["fact"] and "Python" in updated["fact"]
    versions = client.get(base + "/versions").json()
    assert len(versions) == 1 and versions[0]["fact"] == updated["fact"]
    assert client.put(base + "/dossier", json=value).status_code == 409

    started = client.post(
        "/api/sessions",
        json={
            **PAYLOAD,
            "resume_id": resume["id"],
            "resume_revision": updated["revision"],
        },
    )
    assert started.status_code == 201
    session_id = started.json()["id"]
    first_fact = updated["fact"]
    saved["records"][2]["text"] = "我负责 Python 接口，并通过测试验证超时处理。"
    second = client.put(base + "/dossier", json=saved).json()
    assert second["revision"] == 2
    assert second["resume_revision"] == updated["revision"] + 1
    revised = client.get(base).json()
    assert revised["fact"] != first_fact
    assert "超时处理" in revised["fact"]
    with connect(db) as con:
        stored = json.loads(
            con.execute(
                "SELECT data FROM sessions WHERE id=?", (session_id,)
            ).fetchone()[0]
        )
    assert stored["fact"] == first_fact

    legacy = client.post(
        base + "/confirm",
        json={
            "revision": revised["revision"],
            "fact": "我负责接口。",
            "confirmed": True,
        },
    ).json()
    assert client.get(base + "/dossier").json()["stale"] is True
    assert client.get(base + "/facts").json()["records"] == []
    assert client.put(base + "/dossier", json=second).status_code == 409
    second["resume_revision"] = legacy["revision"]
    assert client.put(base + "/dossier", json=second).is_success
    assert len(client.get(base + "/facts").json()["records"]) == 4
    assert client.get(base).json()["text"] == resume["text"]


def test_dossier_unknown_duplicate_empty_and_bad_source_are_rejected(tmp_path):
    """不存在简历、重复 ID、空记录、缺失内容、超限字段和非法来源都会被拒绝。"""
    client = TestClient(create_app(tmp_path / "guards.db"))
    assert client.get("/api/resumes/" + str(uuid4()) + "/dossier").status_code == 404
    resume = client.post(
        "/api/resumes?filename=unknown.txt", content="自我介绍\n我做过课程练习".encode()
    ).json()
    path = "/api/resumes/" + resume["id"] + "/dossier"
    value = client.get(path).json()
    record = value["records"][0]
    assert record["title"] == "个人信息"
    assert record["kind"] == "other"
    assert (
        client.put(path, json={**value, "records": [record, record]}).status_code == 422
    )
    assert (
        client.put(
            path, json={**value, "records": [{**record, "source_section": 999}]}
        ).status_code
        == 422
    )
    assert client.put(path, json={**value, "records": []}).status_code == 422
    for invalid in (
        {**record, "title": "   "},
        {**record, "text": "   "},
        {**record, "text": "x" * 20000},
    ):
        rejected = client.put(path, json={**value, "records": [invalid]})
        assert rejected.status_code == 422
    assert (
        "20000"
        in client.put(
            path, json={**value, "records": [{**record, "text": "x" * 20000}]}
        ).json()["detail"]
    )
    assert client.get("/api/resumes/" + resume["id"]).json()["revision"] == 0
    kept = client.put(path, json={**value, "records": [record]}).json()
    assert len(kept["records"]) == 1 and kept["records"][0]["confirmed"] is True
    assert len(client.get(path.replace("/dossier", "/facts")).json()["records"]) == 1


def test_long_archive_fact_is_accepted_by_analysis_and_interview(tmp_path):
    """超过旧 2000 字上限的整份档案经历可保存并用于分析与面试。"""
    client = TestClient(create_app(tmp_path / "long-fact.db"))
    resume = client.post(
        "/api/resumes?filename=long.txt",
        content=("项目经历\n" + "我负责接口实现。" * 400).encode(),
    ).json()
    base = "/api/resumes/" + resume["id"]
    value = client.get(base + "/dossier").json()
    saved = client.put(base + "/dossier", json=value)
    assert saved.status_code == 200
    updated = client.get(base).json()
    assert len(updated["fact"]) > 2000 and updated["confirmed"] is True
    analysis = client.post(
        "/api/analysis",
        json={
            "fact": updated["fact"],
            "jd": "要求 Python 接口开发",
            "role": "后端开发",
            "confirmed": True,
            "resume_id": resume["id"],
            "resume_revision": updated["revision"],
        },
    )
    assert analysis.status_code == 200
    started = client.post(
        "/api/sessions",
        json={
            **PAYLOAD,
            "resume_id": resume["id"],
            "resume_revision": updated["revision"],
        },
    )
    assert started.status_code == 201
