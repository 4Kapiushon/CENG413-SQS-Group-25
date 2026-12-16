"""Shared test helpers. Not part of the image (the Dockerfile copies only main.py and app/)."""
import os

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import MetaData, create_engine

import main
from app import db, migrate

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")

needs_postgres = pytest.mark.skipif(
    not TEST_DATABASE_URL, reason="set TEST_DATABASE_URL to a disposable Postgres"
)

# In CI every test must run: REQUIRE_ALL_TESTS=1 turns any skipped test into a failed run,
# so a missing Postgres or Node cannot hide 61 tests behind a green result.
REQUIRE_ALL_TESTS = os.environ.get("REQUIRE_ALL_TESTS") == "1"
_skipped: list[str] = []


def pytest_runtest_logreport(report):
    if report.skipped:
        _skipped.append(report.nodeid)


def pytest_sessionfinish(session, exitstatus):
    if REQUIRE_ALL_TESTS and _skipped and exitstatus == 0:
        session.exitstatus = 1


def pytest_terminal_summary(terminalreporter):
    if REQUIRE_ALL_TESTS and _skipped:
        terminalreporter.section("REQUIRE_ALL_TESTS", red=True)
        terminalreporter.write_line(f"{len(_skipped)} tests were skipped; in CI every test must run.")


def empty_test_database() -> None:
    """Drop every table in the test database (reflected, so no SQL strings)."""
    engine = create_engine(db.sqlalchemy_url(TEST_DATABASE_URL))
    try:
        metadata = MetaData()
        metadata.reflect(engine)
        metadata.drop_all(engine)
    finally:
        engine.dispose()


@pytest.fixture
def api(monkeypatch):
    """A client on a freshly migrated test database."""
    empty_test_database()
    migrate.run_migrations(TEST_DATABASE_URL)
    monkeypatch.setenv("DATABASE_URL", TEST_DATABASE_URL)
    db.dispose_engine()
    yield TestClient(main.app)
    db.dispose_engine()


def make_project(api, name="Tracker", **extra):
    response = api.post("/api/projects", json={"name": name, **extra})
    assert response.status_code == 201, response.text
    return response.json()


def make_epic(api, project_id, title="Login", **extra):
    response = api.post(f"/api/projects/{project_id}/epics", json={"title": title, **extra})
    assert response.status_code == 201, response.text
    return response.json()


def make_requirement(api, project_id, title="User can log in", **extra):
    response = api.post(f"/api/projects/{project_id}/requirements", json={"title": title, **extra})
    assert response.status_code == 201, response.text
    return response.json()
