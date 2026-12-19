"""Add confirmed fact dossiers without modifying original resumes."""

from alembic import op

revision = "0002"
down_revision = "0001"


def upgrade():
    op.execute(
        "CREATE TABLE IF NOT EXISTS dossiers(id TEXT PRIMARY KEY,data TEXT NOT NULL)"
    )


def downgrade():
    raise RuntimeError("不自动删除个人档案；降级需单独授权")
