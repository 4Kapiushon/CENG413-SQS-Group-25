"""Tests for the database layer and migrations (phase 1).

Unit tests need no database. The integration tests at the bottom run only when
TEST_DATABASE_URL points at a disposable Postgres, for example:

    docker run --rm -d --name tracker-pg -e POSTGRES_PASSWORD=test -p 55432:5432 postgres:16
    TEST_DATABASE_URL=postgresql://postgres:test@localhost:55432/postgres pytest
"""
import threading
import time

import pytest
from alembic.script import ScriptDirectory
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

import main
from app import db, migrate
from conftest import TEST_DATABASE_URL, empty_test_database, needs_postgres

client = TestClient(main.app)


# --- URL and settings ----------------------------------------------------------

@pytest.mark.parametrize(
    "raw",
    [
        "postgres://u:p@db:5432/app",
        "postgresql://u:p@db:5432/app",
        "postgresql+psycopg://u:p@db:5432/app",
    ],
)
def test_sqlalchemy_url_uses_psycopg3(raw):
    url = db.sqlalchemy_url(raw)
    assert url.drivername == "postgresql+psycopg"
    assert (url.host, url.port, url.database, url.username) == ("db", 5432, "app", "u")


def test_sqlalchemy_url_keeps_query_options():
    url = db.sqlalchemy_url("postgres://u:p@db/app?sslmode=require")
    assert url.query["sslmode"] == "require"


@pytest.mark.parametrize(
    "value, expected",
    [(None, 5), ("8", 8), ("0", 5), ("-3", 5), ("many", 5), ("", 5)],
)
def test_pool_max_from_env(value, expected):
    env = {} if value is None else {"DB_POOL_MAX": value}
    assert db.pool_max(env) == expected


def test_engine_settings(monkeypatch):
    # create_engine does not connect, so no database is needed here.
    monkeypatch.setenv("DATABASE_URL", "postgres://u:p@localhost:1/app")
    monkeypatch.setenv("DB_POOL_MAX", "3")
    db.dispose_engine()
    try:
        engine = db.get_engine()
        assert engine.url.drivername == "postgresql+psycopg"
        assert engine.pool.size() == 3
        assert engine.pool._pre_ping is True
        assert db.get_engine() is engine  # one shared engine
    finally:
        db.dispose_engine()


# --- Probes -------------------------------------------------------------------

def test_readyz_ok_when_database_answers(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgres://u:p@db/app")
    monkeypatch.setattr(db, "check_database", lambda: None)
    response = client.get("/readyz")
    assert response.status_code == 200
    assert response.json() == {"status": "ready", "database": "ok"}


def test_readyz_503_when_database_fails_and_leaks_nothing(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgres://u:topsecret@db/app")

    def failing_check():
        raise RuntimeError("connection to postgres://u:topsecret@db/app failed")

    monkeypatch.setattr(db, "check_database", failing_check)
    response = client.get("/readyz")
    assert response.status_code == 503
    assert response.json() == {"status": "not ready", "database": "unavailable"}
    assert "topsecret" not in response.text


def test_healthz_never_touches_the_database(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgres://u:p@db/app")

    def must_not_be_called():
        raise AssertionError("/healthz called the database")

    monkeypatch.setattr(db, "check_database", must_not_be_called)
    monkeypatch.setattr(db, "get_engine", must_not_be_called)
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_shutdown_closes_database_connections(monkeypatch):
    calls = []
    monkeypatch.setattr(db, "dispose_engine", lambda: calls.append("disposed"))
    with TestClient(main.app):
        assert calls == []
    assert calls == ["disposed"]


# --- Migrations (no database) -------------------------------------------------

def test_migration_history_is_one_straight_line():
    scripts = ScriptDirectory.from_config(migrate.alembic_config())
    assert scripts.get_heads() == ["0006"]
    assert scripts.get_revision("0006").down_revision == "0005"
    assert scripts.get_revision("0005").down_revision == "0004"
    assert scripts.get_revision("0003").down_revision == "0002"
    assert scripts.get_revision("0002").down_revision == "0001"
    assert scripts.get_revision("0001").down_revision is None


def test_migrate_on_startup_skips_without_database(monkeypatch, caplog):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(migrate, "run_migrations", lambda url: pytest.fail("should not run"))
    migrate.migrate_on_startup()
    assert "skipping database migrations" in caplog.text


def test_migrate_on_startup_runs_with_database(monkeypatch):
    seen = []
    monkeypatch.setenv("DATABASE_URL", "postgres://u:p@db/app")
    monkeypatch.setattr(migrate, "run_migrations", seen.append)
    migrate.migrate_on_startup()
    assert seen == ["postgres://u:p@db/app"]


# --- Integration (real Postgres) ----------------------------------------------

HEAD = "0006"


@pytest.fixture
def pg():
    """A plain engine on an emptied test database (no tables, no migration history)."""
    empty_test_database()
    engine = create_engine(db.sqlalchemy_url(TEST_DATABASE_URL))
    yield engine
    engine.dispose()


def current_revision(engine):
    with engine.connect() as conn:
        return conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()


@needs_postgres
def test_migrations_apply_and_rerun_is_a_no_op(pg):
    migrate.run_migrations(TEST_DATABASE_URL)
    assert current_revision(pg) == HEAD
    migrate.run_migrations(TEST_DATABASE_URL)
    assert current_revision(pg) == HEAD


@needs_postgres
def test_second_migrator_waits_for_the_advisory_lock(pg):
    finished = threading.Event()
    errors = []

    def migrator():
        try:
            migrate.run_migrations(TEST_DATABASE_URL)
        except Exception as exc:  # surfaced by the assertion below
            errors.append(exc)
        finally:
            finished.set()

    with pg.begin() as holder:  # another "pod" holds the lock
        holder.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": migrate.MIGRATION_LOCK_KEY})
        thread = threading.Thread(target=migrator)
        thread.start()
        time.sleep(1.5)
        assert not finished.is_set(), "migrator did not wait for the lock"
    # Lock released on commit: the migrator proceeds.
    assert finished.wait(15)
    thread.join()
    assert errors == []
    assert current_revision(pg) == HEAD


@needs_postgres
def test_replicas_starting_together_both_succeed(pg):
    errors = []

    def migrator():
        try:
            migrate.run_migrations(TEST_DATABASE_URL)
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=migrator) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert errors == []
    assert current_revision(pg) == HEAD


@needs_postgres
def test_readyz_against_real_database(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", TEST_DATABASE_URL)
    db.dispose_engine()
    try:
        response = client.get("/readyz")
        assert response.status_code == 200
        assert response.json() == {"status": "ready", "database": "ok"}
    finally:
        db.dispose_engine()
