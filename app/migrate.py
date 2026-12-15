"""Run Alembic migrations once, safely, at container start.

Every replica calls migrate_on_startup() before it starts serving. The upgrade
runs inside one transaction that first takes a Postgres advisory lock
(pg_advisory_xact_lock), so when several pods start together only one applies
the migrations; the others wait, then find the schema already at head. The lock
is released when the transaction commits or rolls back, also if the pod dies.

Run by hand with:  python -m app.migrate
"""
import logging
import os
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.pool import NullPool

from app.db import CONNECT_TIMEOUT_SECONDS, sqlalchemy_url

logger = logging.getLogger("app.migrate")

# Arbitrary fixed key that identifies "this app's migrations" among advisory locks.
MIGRATION_LOCK_KEY = 413_025_001
MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"


def alembic_config() -> Config:
    """Alembic config built in code; the database URL is never written into it."""
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS_DIR))
    return config


def run_migrations(raw_url: str) -> None:
    """Upgrade the database at raw_url to the latest revision, under the lock."""
    # A separate, unpooled engine without the app's 10 s statement timeout,
    # so a longer migration is not cut off.
    engine = create_engine(
        sqlalchemy_url(raw_url),
        poolclass=NullPool,
        connect_args={"connect_timeout": CONNECT_TIMEOUT_SECONDS},
    )
    try:
        with engine.begin() as conn:
            conn.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": MIGRATION_LOCK_KEY})
            config = alembic_config()
            config.attributes["connection"] = conn
            command.upgrade(config, "head")
    finally:
        engine.dispose()


def migrate_on_startup() -> None:
    """Apply pending migrations, or skip (with a warning) when no database is linked."""
    raw_url = os.environ.get("DATABASE_URL")
    if not raw_url:
        logger.warning("DATABASE_URL is not set; skipping database migrations")
        return
    logger.info("Applying database migrations")
    run_migrations(raw_url)
    logger.info("Database migrations are up to date")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)-9s %(name)s: %(message)s")
    migrate_on_startup()
