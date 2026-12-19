"""SQLite transactions for local sessions and durable tasks."""

import json
import sqlite3
import os
from contextlib import contextmanager

_SEQUENCED_SCHEMAS = set()


@contextmanager
def connect(db, write=False):
    """Close every connection and serialize state mutations."""
    url = os.getenv("OFFERLOOP_DATABASE_URL")
    if url:
        from sqlalchemy import text
        from offerloop.infrastructure.postgres import (
            Connection,
            engine,
            ensure_sequences,
            schema_for,
        )

        schema = schema_for(db)
        with engine(url).begin() as connection:
            if write:
                connection.execute(
                    text("SELECT pg_advisory_xact_lock(hashtext(:schema))"),
                    {"schema": schema},
                )
            connection.execute(text('CREATE SCHEMA IF NOT EXISTS "' + schema + '"'))
            connection.execute(text('SET LOCAL search_path TO "' + schema + '"'))
            if schema not in _SEQUENCED_SCHEMAS:
                ensure_sequences(connection, schema)
                _SEQUENCED_SCHEMAS.add(schema)
            yield Connection(connection)
        return
    con = sqlite3.connect(db, timeout=8)
    con.row_factory = sqlite3.Row
    try:
        if write:
            con.execute("BEGIN IMMEDIATE")
        yield con
        con.commit()
    finally:
        con.close()


def initialize(db):
    """Create the local schema on first use."""
    with connect(db) as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS sessions(id TEXT PRIMARY KEY, data TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS submissions(session TEXT, key TEXT, body TEXT, PRIMARY KEY(session,key));
        CREATE TABLE IF NOT EXISTS jobs(id INTEGER PRIMARY KEY, session TEXT, stage TEXT, lease REAL DEFAULT 0, token TEXT);
        CREATE TABLE IF NOT EXISTS resumes(id TEXT PRIMARY KEY, data TEXT NOT NULL, original BLOB NOT NULL);
        CREATE TABLE IF NOT EXISTS starts(key TEXT PRIMARY KEY,session TEXT NOT NULL,body TEXT NOT NULL);
        """)


def load(con, sid):
    """Load one session or raise KeyError."""
    row = con.execute("SELECT data FROM sessions WHERE id=?", (sid,)).fetchone()
    if not row:
        raise KeyError(sid)
    return json.loads(row[0])


def save(con, state):
    """Persist the entire bounded local session atomically."""
    state["refs"] = [
        r
        for r in state.get("refs", [])
        if not r.get("document_id")
        or con.execute(
            "SELECT 1 FROM documents WHERE id=? AND id NOT IN (SELECT id FROM deleted_documents WHERE active=1)",
            (r["document_id"],),
        ).fetchone()
    ]
    con.execute(
        "INSERT OR REPLACE INTO sessions VALUES(?,?)",
        (state["id"], json.dumps(state, ensure_ascii=False)),
    )


def enqueue(con, state, stage):
    """Create a task in the same transaction as its visible state."""
    con.execute("INSERT INTO jobs(session,stage) VALUES(?,?)", (state["id"], stage))


def public(state):
    """Only return current question and published assessment."""
    result = {
        key: state[key]
        for key in ("id", "phase", "revision", "history", "notice", "mode", "question")
    }
    result["role"] = state.get("role", "AI 应用开发实习生")
    result["practice_mode"] = state.get("practice_mode", "jd")
    if state.get("skill"):
        result["skill"] = {
            "id": state["skill"]["id"],
            "name": state["skill"]["name"],
            "version": state["skill"]["version"],
            "topics": [t["name"] for t in state["skill"]["topics"]],
        }
    if state["phase"] in ("report", "practice", "review", "done"):
        sources = []
        for i in range(len(state["history"])):
            source = state.get("question_sources", {}).get(str(i))
            label = (
                "无外部引用"
                if str(i) in state.get("question_sources", {})
                else "历史记录未绑定来源"
            )
            if source:
                label = "来源已失效"
                for ref in state["refs"]:
                    if (
                        ref["id"] == source["id"]
                        and ref["version"] == source["version"]
                    ):
                        start = source["start"]
                        label = (
                            ref["source"]
                            + " · "
                            + ref["content"][start : start + source["length"]]
                        )
            sources.append(label)
        result.update(
            sources=sources,
            report=state["report"],
            references=state["refs"],
            practice=state.get("practice"),
        )
        groups = {}
        for index, entry in enumerate(state["history"]):
            groups.setdefault(entry.get("main_index", index), []).append(
                state["report"][index]
            )
        scored = []
        for rows in groups.values():
            graded = [r for r in rows if r.get("status") != "skipped"]
            if graded and all(
                r.get("status") == "live" and type(r.get("score")) is int
                for r in graded
            ):
                scored.append(sum(r["score"] for r in graded) / len(graded))
        result["summary"] = {
            "score": round(sum(scored) / len(scored)) if scored else None,
            "assessed_main": len(scored),
            "answered_main": len(groups),
            "pending": sum(
                r.get("status") in ("new", "pending") for r in state["report"]
            ),
            "complete": bool(groups) and len(scored) == len(groups),
        }
    return result
