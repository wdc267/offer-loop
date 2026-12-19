"""Explicit, repeatable schema migration entry point for SQLite/PostgreSQL."""

import argparse
import os
from pathlib import Path

from alembic import command
from alembic.config import Config


def upgrade(db):
    config = Config()
    config.set_main_option(
        "script_location", str(Path(__file__).with_name("migrations"))
    )
    config.attributes["workspace_db"] = str(db)
    url = os.getenv("OFFERLOOP_DATABASE_URL")
    if url:
        config.set_main_option(
            "sqlalchemy.url",
            url.replace("postgresql://", "postgresql+psycopg://", 1).replace("%", "%%"),
        )
    else:
        from sqlalchemy import URL

        config.set_main_option(
            "sqlalchemy.url",
            URL.create("sqlite", database=str(db))
            .render_as_string(hide_password=False)
            .replace("%", "%%"),
        )
    command.upgrade(config, "head")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default=str(Path(__file__).with_name("interviews.db")))
    upgrade(parser.parse_args().db)
