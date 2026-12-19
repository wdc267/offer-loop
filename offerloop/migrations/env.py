"""Migration runner with the same per-workspace schema as repositories."""

import os
from alembic import context
from sqlalchemy import engine_from_config, text
from offerloop.infrastructure.postgres import schema_for

config = context.config
engine = engine_from_config(
    config.get_section(config.config_ini_section) or {}, prefix="sqlalchemy."
)
if context.is_offline_mode():
    raise RuntimeError("请连接目标数据库执行迁移，离线 SQL 不作为验收")
schema = (
    schema_for(config.attributes["workspace_db"])
    if os.getenv("OFFERLOOP_DATABASE_URL")
    else None
)
with engine.connect() as connection:
    if schema:
        connection.execute(text('CREATE SCHEMA IF NOT EXISTS "' + schema + '"'))
        connection.commit()
        connection.execute(text('SET search_path TO "' + schema + '"'))
        connection.commit()
    context.configure(connection=connection, version_table_schema=schema)
    with context.begin_transaction():
        context.run_migrations()
