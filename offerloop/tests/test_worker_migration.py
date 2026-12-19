"""Exercise actual command orchestration and non-destructive upgrade behavior."""

import json
from uuid import uuid4
from fastapi.testclient import TestClient
from offerloop.app import create_app
from offerloop.migrate import upgrade
from offerloop.infrastructure.storage import connect
from offerloop.tests.test_p0_platform import PAYLOAD
from offerloop import worker


def test_worker_once_and_repeatable_migration(tmp_path, monkeypatch):
    db = tmp_path / "interviews.db"
    upgrade(db)
    upgrade(db)
    client = TestClient(create_app(db))
    state = client.post("/api/sessions", json=PAYLOAD).json()
    monkeypatch.setattr(worker, "DEFAULT_DB", db)
    monkeypatch.setattr("sys.argv", ["worker", "--once"])
    worker.main()
    assert client.get("/api/sessions/" + state["id"]).json()["phase"] == "asking"
    upgrade(db)
    with connect(db) as con:
        assert (
            con.execute("SELECT version_num FROM alembic_version").fetchone()[0]
            == "0003"
        )
        assert (
            json.loads(con.execute("SELECT data FROM sessions").fetchone()[0])[
                "history"
            ]
            == []
        )


def test_account_worker_once_only_processes_user_database(tmp_path, monkeypatch):
    root = tmp_path / "users"
    root.mkdir()
    db = root / (str(uuid4()) + ".db")
    client = TestClient(create_app(db))
    state = client.post("/api/sessions", json=PAYLOAD).json()
    db.touch(
        exist_ok=True
    )  # Account gateway publishes this discovery marker after migration.
    (root / "accounts.db").touch()
    (root / (str(uuid4()) + ".db")).touch()
    monkeypatch.setenv("OFFERLOOP_DATA_DIR", str(root))
    monkeypatch.setattr("sys.argv", ["worker", "--accounts", "--once"])
    worker.main()
    assert client.get("/api/sessions/" + state["id"]).json()["phase"] == "asking"
