"""Stable start keys prevent duplicate interview creation after transport loss."""

from alembic import op

revision = "0003"
down_revision = "0002"


def upgrade():
    op.execute(
        "CREATE TABLE IF NOT EXISTS starts(key TEXT PRIMARY KEY,session TEXT NOT NULL,body TEXT NOT NULL)"
    )


def downgrade():
    raise RuntimeError("不自动删除开始请求记录")
