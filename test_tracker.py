"""Phase 2 tests: projects, epics, requirements.

Unit tests need no database. Integration tests (marked needs_postgres) run when
TEST_DATABASE_URL points at a disposable Postgres; see test_db.py for how.
"""
import re
from pathlib import Path

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import create_engine, inspect, insert
from sqlalchemy.exc import IntegrityError

import main
from app import db, migrate
from app.models import Base, Epic, Project, Requirement
from app.schemas import (
    EpicCreate,
    EpicUpdate,
    ProjectCreate,
    ProjectUpdate,
    RequirementCreate,
    RequirementUpdate,
)
from conftest import TEST_DATABASE_URL, empty_test_database, needs_postgres

client = TestClient(main.app)


# --- Request validation (no database) -----------------------------------------

@pytest.mark.parametrize(
    "model, body",
    [
        (ProjectCreate, {"name": "P", "id": 5}),
        (ProjectCreate, {"name": "P", "archived_at": "2026-01-01T00:00:00Z"}),
        (EpicCreate, {"title": "E", "project_id": 2}),
        (RequirementCreate, {"title": "R", "project_id": 2}),
        (RequirementCreate, {"title": "R", "status": "verified"}),
        (RequirementUpdate, {"created_at": "2026-01-01T00:00:00Z"}),
    ],
)
def test_unknown_fields_are_rejected(model, body):
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        model(**body)


@pytest.mark.parametrize("name", ["", "   ", "x" * 201])
def test_project_name_must_be_1_to_200_characters(name):
    with pytest.raises(ValidationError):
        ProjectCreate(name=name)


def test_text_is_trimmed_and_blank_optional_text_becomes_null():
    project = ProjectCreate(name="  Tracker  ", description="   ")
    assert project.name == "Tracker"
    assert project.description is None


def test_epic_priority_defaults_to_medium_and_rejects_unknown_values():
    assert EpicCreate(title="E").priority == "medium"
    with pytest.raises(ValidationError):
        EpicCreate(title="E", priority="urgent")


@pytest.mark.parametrize(
    "model, body",
    [
        (ProjectUpdate, {"name": None}),
        (EpicUpdate, {"title": None}),
        (EpicUpdate, {"priority": None}),
        (RequirementUpdate, {"title": None}),
    ],
)
def test_required_fields_cannot_be_set_to_null(model, body):
    with pytest.raises(ValidationError, match="must not be null"):
        model(**body)


def test_requirement_update_can_remove_the_epic():
    assert RequirementUpdate(epic_id=None).model_dump(exclude_unset=True) == {"epic_id": None}


@pytest.fixture
def no_db_client(monkeypatch):
    """A client whose database URL is a dummy: fine for requests rejected before any query."""
    monkeypatch.setenv("DATABASE_URL", "postgres://u:p@localhost:1/none")
    db.dispose_engine()
    yield client
    db.dispose_engine()


@pytest.mark.parametrize("query", ["limit=201", "limit=0", "after=-1"])
def test_list_limits_are_enforced(no_db_client, query):
    assert no_db_client.get("/api/projects?" + query).status_code == 422


def test_unknown_field_rejected_over_http(no_db_client):
    response = no_db_client.post("/api/projects", json={"name": "P", "id": 1})
    assert response.status_code == 422


def test_there_are_no_delete_endpoints():
    methods = {m for route in main.app.routes for m in getattr(route, "methods", set())}
    assert "DELETE" not in methods


def test_no_sql_is_built_from_strings():
    """The project rule behind VibeHub's SAST check: no text() fed by f-strings or concatenation."""
    pattern = re.compile(r"text\(\s*(f[\"']|[^)]*\+)")
    for path in [*Path("app").rglob("*.py"), Path("main.py")]:
        assert not pattern.search(path.read_text(encoding="utf-8")), path


# --- Tracker page (no database) ------------------------------------------------

def test_tracker_page_is_served():
    response = client.get("/tracker")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "Demo data only" in response.text
    assert response.headers["X-Frame-Options"] == "DENY"


def test_tracker_page_never_uses_innerhtml():
    page = (Path("app") / "static" / "tracker.html").read_text(encoding="utf-8")
    assert "innerHTML" not in page.replace("never innerHTML", "")
    assert "insertAdjacentHTML" not in page
    assert "document.write" not in page


def test_landing_page_links_to_the_tracker():
    assert "href='/tracker'" in client.get("/").text


# --- Integration (real Postgres) ----------------------------------------------

@pytest.fixture
def api(monkeypatch):
    """A client on a freshly migrated test database."""
    empty_test_database()
    migrate.run_migrations(TEST_DATABASE_URL)
    monkeypatch.setenv("DATABASE_URL", TEST_DATABASE_URL)
    db.dispose_engine()
    yield client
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


@needs_postgres
def test_models_match_the_migrations():
    empty_test_database()
    migrate.run_migrations(TEST_DATABASE_URL)
    engine = create_engine(db.sqlalchemy_url(TEST_DATABASE_URL))
    try:
        with engine.connect() as conn:
            diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
        assert diff == []
    finally:
        engine.dispose()


@needs_postgres
def test_downgrade_to_0001_and_upgrade_again():
    empty_test_database()
    migrate.run_migrations(TEST_DATABASE_URL)
    engine = create_engine(db.sqlalchemy_url(TEST_DATABASE_URL))
    try:
        with engine.begin() as conn:
            config = migrate.alembic_config()
            config.attributes["connection"] = conn
            command.downgrade(config, "0001")
        assert set(inspect(engine).get_table_names()) == {"alembic_version"}
        migrate.run_migrations(TEST_DATABASE_URL)
        assert {"projects", "epics", "requirements"} <= set(inspect(engine).get_table_names())
    finally:
        engine.dispose()


@needs_postgres
def test_project_create_read_update(api):
    project = make_project(api, description="Course project")
    assert project["archived_at"] is None
    assert api.get(f"/api/projects/{project['id']}").json()["name"] == "Tracker"
    updated = api.patch(f"/api/projects/{project['id']}", json={"description": "Changed"}).json()
    assert updated["description"] == "Changed"
    assert updated["name"] == "Tracker"
    assert updated["updated_at"] >= project["updated_at"]
    assert api.get("/api/projects/999999").status_code == 404


@needs_postgres
def test_project_names_are_unique_regardless_of_case(api):
    make_project(api, "Tracker")
    response = api.post("/api/projects", json={"name": "TRACKER"})
    assert response.status_code == 409
    other = make_project(api, "Other")
    assert api.patch(f"/api/projects/{other['id']}", json={"name": "tracker"}).status_code == 409


@needs_postgres
def test_project_list_pages_with_the_cursor(api):
    ids = [make_project(api, f"P{i}")["id"] for i in range(5)]
    first = api.get("/api/projects?limit=2").json()
    assert [p["id"] for p in first["items"]] == ids[:2]
    second = api.get(f"/api/projects?limit=2&after={first['next_after']}").json()
    third = api.get(f"/api/projects?limit=2&after={second['next_after']}").json()
    assert [p["id"] for p in second["items"] + third["items"]] == ids[2:]
    assert third["next_after"] is None


@needs_postgres
def test_archived_projects_are_hidden_and_reject_new_items(api):
    project = make_project(api)
    archived = api.post(f"/api/projects/{project['id']}/archive").json()
    assert archived["archived_at"] is not None
    assert api.get("/api/projects").json()["items"] == []
    assert len(api.get("/api/projects?include_archived=true").json()["items"]) == 1
    assert api.post(f"/api/projects/{project['id']}/epics", json={"title": "E"}).status_code == 409
    assert api.post(f"/api/projects/{project['id']}/requirements", json={"title": "R"}).status_code == 409
    again = api.post(f"/api/projects/{project['id']}/archive").json()
    assert again["archived_at"] == archived["archived_at"]  # archiving twice keeps the first time
    assert api.post(f"/api/projects/{project['id']}/unarchive").json()["archived_at"] is None
    assert len(api.get("/api/projects").json()["items"]) == 1


@needs_postgres
def test_epics_priority_filter_and_archive(api):
    project = make_project(api)
    low = make_epic(api, project["id"], "Low one", priority="low")
    medium = make_epic(api, project["id"], "Default one")
    assert medium["priority"] == "medium"
    url = f"/api/projects/{project['id']}/epics"
    assert [e["id"] for e in api.get(url + "?priority=low").json()["items"]] == [low["id"]]
    assert api.get(url + "?priority=urgent").status_code == 422
    api.post(f"/api/epics/{low['id']}/archive")
    assert [e["id"] for e in api.get(url).json()["items"]] == [medium["id"]]
    assert len(api.get(url + "?include_archived=true").json()["items"]) == 2
    patched = api.patch(f"/api/epics/{medium['id']}", json={"priority": "critical"}).json()
    assert patched["priority"] == "critical"
    assert api.get("/api/projects/999999/epics").status_code == 404


@needs_postgres
def test_requirements_with_epics_and_acceptance_criteria(api):
    project = make_project(api)
    epic = make_epic(api, project["id"])
    with_epic = make_requirement(
        api, project["id"], epic_id=epic["id"], acceptance_criteria="Given a user\nWhen ...\nThen ..."
    )
    without = make_requirement(api, project["id"], "Report export")
    assert with_epic["acceptance_criteria"].startswith("Given a user")
    url = f"/api/projects/{project['id']}/requirements"
    assert [r["id"] for r in api.get(f"{url}?epic_id={epic['id']}").json()["items"]] == [with_epic["id"]]
    assert len(api.get(url).json()["items"]) == 2
    # Move into the epic, then take it out again.
    moved = api.patch(f"/api/requirements/{without['id']}", json={"epic_id": epic["id"]}).json()
    assert moved["epic_id"] == epic["id"]
    removed = api.patch(f"/api/requirements/{without['id']}", json={"epic_id": None}).json()
    assert removed["epic_id"] is None
    assert api.get("/api/requirements/999999").status_code == 404


@needs_postgres
def test_requirement_epic_must_be_active_and_in_the_same_project(api):
    project = make_project(api, "A")
    other = make_project(api, "B")
    foreign_epic = make_epic(api, other["id"])
    archived_epic = make_epic(api, project["id"], "Old")
    api.post(f"/api/epics/{archived_epic['id']}/archive")
    url = f"/api/projects/{project['id']}/requirements"
    for epic_id in (foreign_epic["id"], archived_epic["id"], 999999):
        assert api.post(url, json={"title": "R", "epic_id": epic_id}).status_code == 422
    requirement = make_requirement(api, project["id"])
    patch = api.patch(f"/api/requirements/{requirement['id']}", json={"epic_id": foreign_epic["id"]})
    assert patch.status_code == 422


@needs_postgres
def test_database_refuses_a_cross_project_epic_even_without_the_api(api):
    project = make_project(api, "A")
    other = make_project(api, "B")
    foreign_epic = make_epic(api, other["id"])
    engine = create_engine(db.sqlalchemy_url(TEST_DATABASE_URL))
    try:
        with pytest.raises(IntegrityError, match="fk_requirements_epic"):
            with engine.begin() as conn:
                conn.execute(
                    insert(Requirement).values(
                        project_id=project["id"], epic_id=foreign_epic["id"], title="R"
                    )
                )
    finally:
        engine.dispose()


@needs_postgres
def test_database_refuses_unknown_priority_and_hard_deletes(api):
    project = make_project(api)
    epic = make_epic(api, project["id"])
    make_requirement(api, project["id"], epic_id=epic["id"])
    engine = create_engine(db.sqlalchemy_url(TEST_DATABASE_URL))
    try:
        with pytest.raises(IntegrityError, match="ck_epics_priority"):
            with engine.begin() as conn:
                conn.execute(insert(Epic).values(project_id=project["id"], title="E", priority="urgent"))
        # No cascade: a project with epics cannot be deleted, even outside the app.
        with pytest.raises(IntegrityError):
            with engine.begin() as conn:
                conn.execute(Project.__table__.delete().where(Project.id == project["id"]))
    finally:
        engine.dispose()


def test_long_text_limits():
    with pytest.raises(ValidationError):
        ProjectCreate(name="P", description="x" * 5_001)
    with pytest.raises(ValidationError):
        RequirementCreate(title="R", acceptance_criteria="x" * 10_001)
    assert RequirementCreate(title="R", acceptance_criteria="x" * 10_000).acceptance_criteria
