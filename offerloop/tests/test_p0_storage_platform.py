"""Infrastructure adapter, Postgres connectivity and platform settings edge cases."""

import pytest
from fastapi.testclient import TestClient

from offerloop.api.platform import model_key
from offerloop.app import create_app
from offerloop.infrastructure import postgres
from offerloop.infrastructure.postgres import Connection, Result, Row, schema_for
from offerloop.infrastructure.storage import connect


class FakeMappings:
    """Provide SQLAlchemy-style mapping result rows for adapter tests."""

    def __init__(self, rows):
        """Store row mappings returned by fetchone/fetchall."""
        self.rows = rows

    def fetchone(self):
        """Return the first mapping or None."""
        return self.rows[0] if self.rows else None

    def fetchall(self):
        """Return all mappings."""
        return list(self.rows)


class FakeResult:
    """Minimal SQLAlchemy result exposing rowcount and mappings."""

    def __init__(self, rows=None, rowcount=1):
        """Configure returned rows and affected row count."""
        self.rows = rows or []
        self.rowcount = rowcount

    def mappings(self):
        """Return mapping accessor."""
        return FakeMappings(self.rows)


class FakeConnection:
    """Record translated SQL and parameters without a database."""

    def __init__(self, rows=None):
        """Initialize call recorder and scripted rows."""
        self.calls = []
        self.rows = rows or []

    def execute(self, statement, params=None):
        """Capture one executed statement and return scripted rows."""
        self.calls.append((str(statement), params))
        return FakeResult(self.rows)


def test_postgres_row_result_and_connection_translation():
    """Adapter rows, iterators and SQL rewrites preserve SQLite repository semantics."""
    row = Row(first=1, second=2)
    assert row[0] == 1 and row[1] == 2 and row["first"] == 1
    result = Result(FakeResult([{"a": 1}, {"a": 2}]))
    assert result.fetchone() == {"a": 1}
    assert result.fetchall() == [{"a": 1}, {"a": 2}]
    assert list(result) == [{"a": 1}, {"a": 2}]
    assert Result(FakeResult([])).fetchone() is None

    fake = FakeConnection([{"a": 1}])
    connection = Connection(fake)
    connection.execute("SELECT * FROM sessions WHERE id=:id", {"id": "s1"})
    assert fake.calls[-1][1] == {"id": "s1"}

    connection.execute("SELECT * FROM sessions WHERE id=?", ("s1",))
    sql, params = fake.calls[-1]
    assert sql == "SELECT * FROM sessions WHERE id=:p0"
    assert params == {"p0": "s1"}
    connection.execute("SELECT * FROM documents WHERE original=?", (bytearray(b"x"),))
    assert fake.calls[-1][1] == {"p0": b"x"}
    with pytest.raises(ValueError, match="invalid_sql_parameters"):
        connection.execute("SELECT ? ?", ("only-one",))

    connection.execute("INSERT OR IGNORE INTO disabled_roles VALUES(?)", ("k",))
    assert "ON CONFLICT DO NOTHING" in fake.calls[-1][0]
    for table in (
        "sessions",
        "documents",
        "document_collections",
        "archived_sessions",
        "deleted_documents",
    ):
        connection.execute(
            f"INSERT OR REPLACE INTO {table} VALUES(?,?)", ("id", "value")
        )
        assert "ON CONFLICT(id) DO UPDATE SET" in fake.calls[-1][0]

    connection.execute(
        "CREATE TABLE IF NOT EXISTS x(id INTEGER PRIMARY KEY, data BLOB, score REAL)"
    )
    ddl = fake.calls[-1][0]
    assert "BIGSERIAL PRIMARY KEY" in ddl
    assert "BYTEA" in ddl and "DOUBLE PRECISION" in ddl
    connection.execute("SELECT rowid FROM documents d WHERE d.id=?", ("x",))
    assert "_ol_seq" in fake.calls[-1][0] and "rowid" not in fake.calls[-1][0]
    connection.execute("SELECT rowid FROM sessions")
    assert "_ol_seq" in fake.calls[-1][0] and "rowid" not in fake.calls[-1][0]
    connection.execute(
        "CREATE TABLE IF NOT EXISTS documents(id TEXT PRIMARY KEY,name TEXT,text TEXT,version TEXT,original BLOB)"
    )
    ddl = fake.calls[-1][0]
    assert "_ol_seq BIGSERIAL" in ddl
    connection.execute(
        "INSERT OR REPLACE INTO documents VALUES(?,?,?,?,?)", ("i", "n", "t", "v", b"x")
    )
    assert (
        "INSERT INTO documents(id,name,text,version,original) VALUES"
        in fake.calls[-1][0]
    )
    connection.execute(
        "INSERT INTO targets VALUES(:id,:name,:jd,:revision)", {"id": "t"}
    )
    assert "INSERT INTO targets(id,name,jd,revision) VALUES" in fake.calls[-1][0]
    connection.execute("SELECT * FROM sessions WHERE instr(data,?)>0", ("x",))
    assert "position(:p0 in data)>0" in fake.calls[-1][0]
    connection.execute("SELECT json_extract(data,'$.resume_id') FROM sessions")
    assert "data::jsonb->>'resume_id'" in fake.calls[-1][0]
    connection.execute("SELECT 1 FROM sqlite_master WHERE name='jobs'")
    migrated = fake.calls[-1][0]
    assert "information_schema.tables" in migrated
    assert (
        "table_name='jobs'" in migrated and "table_schema=current_schema()" in migrated
    )

    connection.executescript("SELECT 1; ;SELECT 2;")
    assert [call[0] for call in fake.calls[-2:]] == ["SELECT 1", "SELECT 2"]
    assert schema_for("demo.db").startswith("ol_")
    assert schema_for("demo.db") == schema_for("demo.db")


def test_postgres_engine_url_and_storage_branch(monkeypatch):
    """Postgres engine rewrites the URL and connect uses schema-scoped transactions."""
    captured = {}
    sentinel = object()

    def fake_create_engine(url, **kwargs):
        """Capture engine configuration and return a sentinel."""
        captured.update(url=url, **kwargs)
        return sentinel

    monkeypatch.setattr(postgres, "create_engine", fake_create_engine)
    postgres.engine.cache_clear()
    assert postgres.engine("postgresql://user:pass@db.example/offers") is sentinel
    assert captured["url"] == "postgresql+psycopg://user:pass@db.example/offers"
    assert captured["pool_pre_ping"] is True
    assert "statement_timeout" in captured["connect_args"]["options"]
    postgres.engine.cache_clear()

    raw = FakeConnection([{"a": 1}])
    statements = []
    original_execute = raw.execute

    def tracking_execute(statement, params=None):
        """Record raw SQLAlchemy statements before delegating."""
        statements.append(str(statement))
        return original_execute(statement, params)

    raw.execute = tracking_execute

    class FakeBegin:
        """Context manager surface matching SQLAlchemy engine.begin()."""

        def __enter__(self):
            """Return the fake raw connection."""
            return raw

        def __exit__(self, *args):
            """Do not suppress exceptions."""
            return False

    class FakeEngine:
        """Engine stub returning one FakeBegin transaction context."""

        def begin(self):
            """Enter transaction context."""
            return FakeBegin()

    fake_engine = FakeEngine()
    monkeypatch.setenv("OFFERLOOP_DATABASE_URL", "postgresql://user:pass@db/offers")
    monkeypatch.setattr(postgres, "engine", lambda url: fake_engine)
    with connect("offers.db", write=True) as connection:
        assert isinstance(connection, Connection)
        connection.execute("SELECT 1")
    assert any("pg_advisory_xact_lock" in stmt for stmt in statements)
    assert any("CREATE SCHEMA" in stmt for stmt in statements)
    assert any("SET LOCAL search_path" in stmt for stmt in statements)
    statements.clear()
    with connect("offers.db") as connection:
        assert isinstance(connection, Connection)
    assert not any("pg_advisory_xact_lock" in stmt for stmt in statements)


def test_platform_model_key_fallback_and_settings_mode(tmp_path, monkeypatch):
    """Platform settings hide availability when live mode has no configured key."""
    monkeypatch.delenv("OFFERLOOP_API_KEY", raising=False)
    monkeypatch.setattr(
        "offerloop.api.platform.dotenv_values",
        lambda path: {"MINI_AGENT_BASE_URL": "https://other.example"},
    )
    assert model_key() == ""
    monkeypatch.setattr(
        "offerloop.api.platform.dotenv_values",
        lambda path: {
            "MINI_AGENT_BASE_URL": "https://api.deepseek.com",
            "MINI_AGENT_MODEL": "deepseek-flash",
            "MINI_AGENT_API_KEY": "legacy-key",
        },
    )
    assert model_key() == "legacy-key"
    live = TestClient(create_app(tmp_path / "live-settings.db", mode="live"))
    monkeypatch.setattr("offerloop.api.platform.model_key", lambda: "")
    settings = live.get("/api/settings/model").json()
    assert settings["available"] is False
    assert settings["mode"] == "live"
    demo = TestClient(create_app(tmp_path / "demo-settings.db"))
    assert demo.get("/api/settings/model").json()["available"] is True
