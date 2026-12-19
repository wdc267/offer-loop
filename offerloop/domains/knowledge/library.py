"""Knowledge collections, immutable versions, and explicit version restoration."""

import json
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from offerloop.infrastructure.storage import connect


class Collection(BaseModel):
    name: str = Field(min_length=1, max_length=80)


class Placement(BaseModel):
    collection_id: UUID | None = None


class Restore(BaseModel):
    version: str = Field(pattern=r"^[a-f0-9]{64}$")
    expected_version: str = Field(pattern=r"^[a-f0-9]{64}$")


def initialize_library(con):
    con.executescript("""
    CREATE TABLE IF NOT EXISTS collections(id TEXT PRIMARY KEY,name TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS document_collections(id TEXT PRIMARY KEY,collection_id TEXT);
    CREATE TABLE IF NOT EXISTS document_versions(id TEXT,version TEXT,name TEXT,text TEXT,original BLOB,PRIMARY KEY(id,version));
    CREATE TABLE IF NOT EXISTS deleted_documents(id TEXT PRIMARY KEY,active INTEGER NOT NULL);
    """)


def invalidate(con, key):
    """Keep historic citation bindings but invalidate removed/changed reference text."""
    for row in con.execute(
        "SELECT id,data FROM sessions WHERE instr(data,?)>0", (str(key),)
    ).fetchall():
        state = json.loads(row["data"])
        state["refs"] = [r for r in state["refs"] if r.get("document_id") != str(key)]
        con.execute(
            "UPDATE sessions SET data=? WHERE id=?", (json.dumps(state), row["id"])
        )


def library_routes(db):
    with connect(db) as con:
        initialize_library(con)
    routes = APIRouter(prefix="/api")

    @routes.get("/documents-trash")
    def trash():
        with connect(db) as con:
            return [
                dict(r)
                for r in con.execute(
                    "SELECT d.id,d.name,d.version FROM documents d JOIN deleted_documents x ON x.id=d.id WHERE x.active=1"
                )
            ]

    @routes.post("/documents/{key}/recover")
    def recover(key: UUID):
        with connect(db, True) as con:
            if not con.execute(
                "SELECT 1 FROM deleted_documents WHERE id=? AND active=1", (str(key),)
            ).fetchone():
                raise HTTPException(404, "回收站中没有此资料")
            con.execute("UPDATE deleted_documents SET active=0 WHERE id=?", (str(key),))
        return {"recovered": True}

    @routes.get("/collections")
    def collections():
        with connect(db) as con:
            return [
                dict(r)
                for r in con.execute(
                    "SELECT c.id,c.name,(SELECT count(*) FROM document_collections d WHERE d.collection_id=c.id) AS documents FROM collections c ORDER BY c.name"
                )
            ]

    @routes.post("/collections", status_code=201)
    def create(request: Collection):
        key = str(uuid4())
        with connect(db, True) as con:
            if con.execute("SELECT count(*) FROM collections").fetchone()[0] >= 30:
                raise HTTPException(409, "最多 30 个集合")
            con.execute("INSERT INTO collections VALUES(?,?)", (key, request.name))
        return {"id": key, "name": request.name}

    @routes.delete("/collections/{key}")
    def remove_collection(key: UUID):
        with connect(db, True) as con:
            con.execute("DELETE FROM collections WHERE id=?", (str(key),))
            con.execute(
                "DELETE FROM document_collections WHERE collection_id=?", (str(key),)
            )
        return {"removed": True, "documents_preserved": True}

    @routes.put("/documents/{key}/collection")
    def assign(key: UUID, request: Placement):
        with connect(db, True) as con:
            if not con.execute(
                "SELECT 1 FROM documents WHERE id=?", (str(key),)
            ).fetchone():
                raise HTTPException(404, "资料不存在")
            cid = str(request.collection_id) if request.collection_id else None
            if (
                cid
                and not con.execute(
                    "SELECT 1 FROM collections WHERE id=?", (cid,)
                ).fetchone()
            ):
                raise HTTPException(404, "集合不存在")
            con.execute(
                "INSERT OR REPLACE INTO document_collections VALUES(?,?)",
                (str(key), cid),
            )
        return {"collection_id": cid}

    @routes.get("/documents/{key}/versions")
    def versions(key: UUID):
        with connect(db) as con:
            if not con.execute(
                "SELECT 1 FROM documents WHERE id=?", (str(key),)
            ).fetchone():
                raise HTTPException(404, "资料不存在")
            return [
                dict(r)
                for r in con.execute(
                    "SELECT version,name,length(text) AS chars FROM document_versions WHERE id=?",
                    (str(key),),
                )
            ]

    @routes.post("/documents/{key}/restore")
    def restore(key: UUID, request: Restore):
        with connect(db, True) as con:
            current = con.execute(
                "SELECT * FROM documents WHERE id=?", (str(key),)
            ).fetchone()
            if not current:
                raise HTTPException(404, "资料不存在")
            if current["version"] != request.expected_version:
                raise HTTPException(409, "资料已更新，请刷新")
            old = con.execute(
                "SELECT * FROM document_versions WHERE id=? AND version=?",
                (str(key), request.version),
            ).fetchone()
            if not old:
                raise HTTPException(404, "版本不存在")
            con.execute(
                "UPDATE documents SET name=?,text=?,version=?,original=? WHERE id=?",
                (old["name"], old["text"], old["version"], old["original"], str(key)),
            )
        return {"id": str(key), "version": request.version}

    return routes
