"""Shared test helpers. Not part of the runtime image (only the Dockerfile test stage has it)."""
import os

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import MetaData, create_engine

import main
from app import auth, db, migrate

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")

needs_postgres = pytest.mark.skipif(
    not TEST_DATABASE_URL, reason="set TEST_DATABASE_URL to a disposable Postgres"
)

# In CI every test must run: REQUIRE_ALL_TESTS=1 turns any skipped test into a failed run,
# so a missing Postgres or Node cannot hide tests behind a green result.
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


REGISTRATION_CODE = "test-registration-code"  # tests only; the real code is a VibeHub secret
PASSWORD = "correct horse battery"


def new_client() -> TestClient:
    """A browser-like client: https (the session cookie is Secure), its own cookie jar."""
    return TestClient(main.app, base_url="https://testserver")


def register(username: str, password: str = PASSWORD, display_name: str | None = None) -> TestClient:
    """A client logged in as a new account, sending its CSRF token on every request."""
    client = new_client()
    response = client.post("/api/auth/register", json={
        "username": username, "password": password,
        "registration_code": REGISTRATION_CODE, "display_name": display_name,
    })
    assert response.status_code == 201, response.text
    client.headers["X-CSRF-Token"] = response.json()["csrf_token"]
    return client


@pytest.fixture
def database(monkeypatch):
    """A freshly migrated test database; registration open with the test code."""
    empty_test_database()
    migrate.run_migrations(TEST_DATABASE_URL)
    monkeypatch.setenv("DATABASE_URL", TEST_DATABASE_URL)
    monkeypatch.setenv("REGISTRATION_CODE", REGISTRATION_CODE)
    monkeypatch.delenv("CLAIM_UNOWNED_PROJECTS_FOR", raising=False)
    # Cheaper scrypt for speed; test_auth.py checks the real parameters separately.
    monkeypatch.setattr(auth, "SCRYPT_N", 2**10)
    db.dispose_engine()
    yield
    db.dispose_engine()


class Team:
    """One logged-in client per role (course slide 3), plus a stranger and no login.
    Projects made with make_project(team) have pm as PM, ba as BA and qa as QA."""

    def __init__(self):
        self.pm = register("pat.pm", display_name="Pat (PM)")
        self.ba = register("bea.ba", display_name="Bea (BA)")
        self.qa = register("quinn.qa", display_name="Quinn (QA)")
        self.outsider = register("olly.outsider")
        self.anon = new_client()


@pytest.fixture
def team(database):
    return Team()


def make_project(team, name="Tracker", **extra):
    """The PM creates the project and adds the BA and the QA analyst."""
    response = team.pm.post("/api/projects", json={"name": name, **extra})
    assert response.status_code == 201, response.text
    project = response.json()
    for username, role in (("bea.ba", "ba"), ("quinn.qa", "qa")):
        added = team.pm.post(
            f"/api/projects/{project['id']}/members", json={"username": username, "role": role}
        )
        assert added.status_code == 201, added.text
    return project


def make_epic(team, project_id, title="Login", **extra):
    response = team.pm.post(f"/api/projects/{project_id}/epics", json={"title": title, **extra})
    assert response.status_code == 201, response.text
    return response.json()


def make_requirement(team, project_id, title="User can log in", **extra):
    response = team.ba.post(f"/api/projects/{project_id}/requirements", json={"title": title, **extra})
    assert response.status_code == 201, response.text
    return response.json()
