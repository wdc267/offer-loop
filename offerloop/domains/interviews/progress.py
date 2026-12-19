"""Rebuild skill observations from immutable answer evidence, without counters."""

import json
from uuid import UUID

from fastapi import APIRouter, HTTPException
from offerloop.infrastructure.storage import connect
from offerloop.runtime.observability import log_transition


def progress_routes(db):
    with connect(db) as con:
        con.execute(
            "CREATE TABLE IF NOT EXISTS archived_sessions(id TEXT PRIMARY KEY,active INTEGER NOT NULL)"
        )
    router = APIRouter(prefix="/api")

    @router.get("/progress")
    def progress(role: str | None = None):
        with connect(db) as con:
            sessions = [
                json.loads(r[0])
                for r in con.execute(
                    "SELECT data FROM sessions WHERE id NOT IN (SELECT id FROM archived_sessions WHERE active=1)"
                )
            ]
        groups, tasks = {}, []
        for state in sessions:
            if role and state.get("role") != role:
                continue
            snapshot = state.get("skill", {})
            group_key = (state.get("role", "未分类"), snapshot.get("hash", "legacy"))
            group = groups.setdefault(
                group_key,
                {
                    "role": group_key[0],
                    "skill_version": snapshot.get("version"),
                    "topics": {},
                },
            )
            topics = snapshot.get("topics") or [{"key": "legacy", "name": "历史记录"}]
            for topic in topics:
                group["topics"].setdefault(
                    topic["key"],
                    {
                        "name": topic["name"],
                        "observations": [],
                        "pending": 0,
                        "status": "未考察",
                    },
                )
            for i, entry in enumerate(state.get("history", [])):
                topic = topics[entry.get("main_index", i) % len(topics)]
                item = group["topics"][topic["key"]]
                score = (
                    state.get("report", [])[i]
                    if i < len(state.get("report", []))
                    else {"status": "pending"}
                )
                if score.get("status") == "skipped":
                    continue
                if score.get("status") in ("new", "pending"):
                    item["pending"] += 1
                    continue
                observation = {
                    "id": state["id"] + ":" + entry.get("id", str(i)),
                    "session_id": state["id"],
                    "quote": score.get("quote"),
                    "verdict": score.get("verdict"),
                    "mode": score.get("status"),
                }
                item["observations"].append(observation)
                if score.get("verdict") != "达标":
                    practice = state.get("practice") or {}
                    result = practice.get("result") or {}
                    resolved = (
                        practice.get("original") == i
                        and result.get("status") == "live"
                        and result.get("verdict") == "达标"
                    )
                    tasks.append(
                        {
                            **observation,
                            "role": state.get("role"),
                            "topic": topic["name"],
                            "action": score.get("feedback"),
                            "status": "复测达标"
                            if resolved
                            else "示例任务"
                            if score.get("status") == "demo"
                            else "待复练",
                        }
                    )
        for group in groups.values():
            for topic in group["topics"].values():
                actual = [e for e in topic["observations"] if e["mode"] == "live"]
                topic["status"] = (
                    "有实践证据"
                    if any(e["verdict"] == "达标" for e in actual)
                    else "证据待补充"
                    if actual
                    else "待评"
                    if topic["pending"]
                    else "仅示例"
                    if topic["observations"]
                    else "未考察"
                )
        return {"profiles": list(groups.values()), "tasks": tasks}

    @router.get("/sessions-archive")
    def archived():
        with connect(db) as con:
            return [
                {"id": r["id"], "role": json.loads(r["data"]).get("role")}
                for r in con.execute(
                    "SELECT s.* FROM sessions s JOIN archived_sessions a ON a.id=s.id WHERE a.active=1"
                )
            ]

    @router.post("/sessions/{sid}/archive")
    def archive(sid: UUID):
        with connect(db, True) as con:
            if not con.execute(
                "SELECT 1 FROM sessions WHERE id=?", (str(sid),)
            ).fetchone():
                raise HTTPException(404, "面试不存在")
            con.execute(
                "INSERT OR REPLACE INTO archived_sessions VALUES(?,1)", (str(sid),)
            )
            con.execute(
                "UPDATE jobs SET lease=1e20,token=? WHERE session=?",
                ("archived", str(sid)),
            )
        log_transition(str(sid), "active", "archived")
        return {"archived": True, "recoverable": True}

    @router.post("/sessions/{sid}/restore")
    def restore(sid: UUID):
        with connect(db, True) as con:
            con.execute("UPDATE archived_sessions SET active=0 WHERE id=?", (str(sid),))
            con.execute(
                "UPDATE jobs SET lease=0 WHERE session=? AND token='archived'",
                (str(sid),),
            )
        log_transition(str(sid), "archived", "active")
        return {"restored": True}

    return router
