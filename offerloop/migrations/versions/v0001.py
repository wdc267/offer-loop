"""Bootstrap the non-destructive Phase 2 schema, including legacy databases."""

from alembic import op

revision = "0001"
down_revision = None


def upgrade():
    dialect = op.get_bind().dialect.name
    blob = "BYTEA" if dialect == "postgresql" else "BLOB"
    identity = (
        "BIGSERIAL PRIMARY KEY" if dialect == "postgresql" else "INTEGER PRIMARY KEY"
    )
    real = "DOUBLE PRECISION" if dialect == "postgresql" else "REAL"
    statements = [
        "sessions(id TEXT PRIMARY KEY,data TEXT NOT NULL)",
        "submissions(session TEXT,key TEXT,body TEXT,PRIMARY KEY(session,key))",
        f"jobs(id {identity},session TEXT,stage TEXT,lease {real} DEFAULT 0,token TEXT)",
        f"resumes(id TEXT PRIMARY KEY,data TEXT NOT NULL,original {blob} NOT NULL)",
        "resume_versions(id TEXT,revision INTEGER,data TEXT,PRIMARY KEY(id,revision))",
        "analyses(id TEXT PRIMARY KEY,data TEXT NOT NULL)",
        f"documents(id TEXT PRIMARY KEY,name TEXT,text TEXT,version TEXT,original {blob})",
        "targets(id TEXT PRIMARY KEY,name TEXT,jd TEXT,revision INTEGER NOT NULL)",
        "template_targets(key TEXT PRIMARY KEY,target_id TEXT NOT NULL UNIQUE)",
        "disabled_roles(key TEXT PRIMARY KEY)",
        "collections(id TEXT PRIMARY KEY,name TEXT NOT NULL)",
        "document_collections(id TEXT PRIMARY KEY,collection_id TEXT)",
        f"document_versions(id TEXT,version TEXT,name TEXT,text TEXT,original {blob},PRIMARY KEY(id,version))",
        "deleted_documents(id TEXT PRIMARY KEY,active INTEGER NOT NULL)",
        "archived_sessions(id TEXT PRIMARY KEY,active INTEGER NOT NULL)",
        "source_drafts(id TEXT PRIMARY KEY,data TEXT NOT NULL)",
        f"source_jobs(id TEXT PRIMARY KEY,data TEXT NOT NULL,lease {real} NOT NULL)",
    ]
    for definition in statements:
        op.execute("CREATE TABLE IF NOT EXISTS " + definition)


def downgrade():
    raise RuntimeError("不自动删除业务表；降级需单独设计和授权")
