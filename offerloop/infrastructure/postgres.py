"""SQLAlchemy PostgreSQL adapter for the bounded existing repository contract."""

import hashlib
import re
from functools import lru_cache

from sqlalchemy import create_engine

SEQUENCED_TABLES = {
    "sessions": ["id", "data"],
    "documents": ["id", "name", "text", "version", "original"],
    "targets": ["id", "name", "jd", "revision"],
    "resumes": ["id", "data", "original"],
}


@lru_cache(maxsize=1)
def engine(url):
    return create_engine(
        url.replace("postgresql://", "postgresql+psycopg://", 1),
        pool_pre_ping=True,
        pool_size=5,
        max_overflow=5,
        connect_args={
            "connect_timeout": 8,
            "options": "-c statement_timeout=15000 -c lock_timeout=8000",
        },
    )


class Row(dict):
    def __getitem__(self, key):
        return (
            list(self.values())[key]
            if isinstance(key, int)
            else super().__getitem__(key)
        )


class Result:
    def __init__(self, result):
        self.result = result
        self.rowcount = result.rowcount

    def fetchone(self):
        value = self.result.mappings().fetchone()
        return Row(value) if value is not None else None

    def fetchall(self):
        return [Row(row) for row in self.result.mappings().fetchall()]

    def __iter__(self):
        return iter(self.fetchall())


class Connection:
    def __init__(self, connection):
        self.connection = connection

    def execute(self, sql, args=()):
        from sqlalchemy import text

        sql = sql.strip()
        ignored = sql.startswith("INSERT OR IGNORE")
        replaced = sql.startswith("INSERT OR REPLACE")
        sql = sql.replace("INSERT OR IGNORE", "INSERT").replace(
            "INSERT OR REPLACE", "INSERT"
        )
        if ignored:
            sql += " ON CONFLICT DO NOTHING"
        if replaced:
            table = re.search(r"INTO\s+(\w+)", sql).group(1)
            columns = {
                "sessions": ["id", "data"],
                "documents": ["id", "name", "text", "version", "original"],
                "document_collections": ["id", "collection_id"],
                "archived_sessions": ["id", "active"],
                "deleted_documents": ["id", "active"],
            }[table]
            sql += " ON CONFLICT(id) DO UPDATE SET " + ",".join(
                c + "=excluded." + c for c in columns[1:]
            )
        sql = re.sub(
            r"INSERT\s+INTO\s+(\w+)\s+VALUES",
            lambda m: (
                f"INSERT INTO {m.group(1)}({','.join(SEQUENCED_TABLES[m.group(1)])}) VALUES"
                if m.group(1) in SEQUENCED_TABLES
                else m.group(0)
            ),
            sql,
        )
        sql = (
            re.sub(r"INTEGER PRIMARY KEY", "BIGSERIAL PRIMARY KEY", sql)
            if "CREATE TABLE" in sql
            else sql
        )
        sql = re.sub(r"\bBLOB\b", "BYTEA", sql)
        sql = re.sub(r"\bREAL\b", "DOUBLE PRECISION", sql)
        if "CREATE TABLE" in sql:
            match = re.match(r"CREATE TABLE(?:\s+IF NOT EXISTS)?\s+(\w+)", sql)
            if (
                match
                and match.group(1) in SEQUENCED_TABLES
                and sql.rstrip().endswith(")")
            ):
                sql = sql.rstrip()
                sql = sql[:-1] + ",_ol_seq BIGSERIAL)"
        sql = re.sub(r"\bd\.rowid\b", "d._ol_seq", sql)
        sql = re.sub(r"\browid\b", "_ol_seq", sql)
        sql = sql.replace("instr(data,?)>0", "position(? in data)>0")
        sql = sql.replace(
            "json_extract(data,'$.resume_id')", "(data::jsonb->>'resume_id')"
        )
        if "sqlite_master" in sql:
            sql = sql.replace("sqlite_master", "information_schema.tables").replace(
                "name=", "table_name="
            )
            sql += " AND table_schema=current_schema()"
        if isinstance(args, dict):
            return Result(self.connection.execute(text(sql), args))
        parts = sql.split("?")
        if len(parts) != len(args) + 1:
            raise ValueError("invalid_sql_parameters")
        translated = parts[0] + "".join(
            f":p{i}" + part for i, part in enumerate(parts[1:])
        )
        return Result(
            self.connection.execute(
                text(translated),
                {
                    f"p{i}": bytes(v) if isinstance(v, bytearray) else v
                    for i, v in enumerate(args)
                },
            )
        )

    def executescript(self, sql):
        for statement in sql.split(";"):
            if statement.strip():
                self.execute(statement)


def schema_for(db):
    return "ol_" + hashlib.sha256(str(db).encode()).hexdigest()[:24]


def ensure_sequences(connection, schema):
    """Add stable insertion-order columns to pre-existing sequenced tables.

    参数：
        connection: 已开启事务并设置 search_path 的 SQLAlchemy 连接。
        schema: 当前工作区使用的 PostgreSQL schema 名称。

    返回值：
        无。
    """
    from sqlalchemy import text

    for table in SEQUENCED_TABLES:
        connection.execute(
            text(
                f'ALTER TABLE IF EXISTS "{schema}".{table} '
                "ADD COLUMN IF NOT EXISTS _ol_seq BIGSERIAL"
            )
        )
