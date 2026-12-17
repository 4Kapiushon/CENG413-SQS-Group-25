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
from conftest import (
    TEST_DATABASE_URL,
    empty_test_database,
    make_epic,
    make_project,
    make_requirement,
    needs_postgres,
)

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


def test_without_login_the_api_answers_401_before_checking_the_request(no_db_client):
    """Authentication comes first: no hint about valid input for someone not logged in."""
    assert no_db_client.get("/api/projects?limit=201").status_code == 401
    assert no_db_client.post("/api/projects", json={"name": "P", "id": 1}).status_code == 401


def test_the_only_delete_endpoint_is_requirement_delete():
    """ADR-002 archives instead of deleting; ADR-005 adds requirement delete (slide 7)."""
    deletes = [path for path, operations in main.app.openapi()["paths"].items() if "delete" in operations]
    assert deletes == ["/api/requirements/{requirement_id}"]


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
    assert 'id="login-form"' in response.text and 'id="register-form"' in response.text
    assert "<title>SQS Tracker · Group 25</title>" in response.text
    assert "<h1>SQS Tracker · Group 25</h1>" in response.text
    assert response.headers["X-Frame-Options"] == "DENY"


def test_tracker_page_never_uses_innerhtml():
    page = (Path("app") / "static" / "tracker.html").read_text(encoding="utf-8")
    assert "innerHTML" not in page.replace("never innerHTML", "")
    assert "insertAdjacentHTML" not in page
    assert "document.write" not in page


def test_landing_page_links_to_the_tracker():
    assert "href='/tracker'" in client.get("/").text


# --- Integration (real Postgres) ----------------------------------------------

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
def test_project_create_read_update(team):
    project = make_project(team, description="Course project")
    assert project["archived_at"] is None
    assert team.pm.get(f"/api/projects/{project['id']}").json()["name"] == "Tracker"
    updated = team.pm.patch(f"/api/projects/{project['id']}", json={"description": "Changed"}).json()
    assert updated["description"] == "Changed"
    assert updated["name"] == "Tracker"
    assert updated["updated_at"] >= project["updated_at"]
    assert team.pm.get("/api/projects/999999").status_code == 404


@needs_postgres
def test_project_names_are_unique_regardless_of_case(team):
    make_project(team, "Tracker")
    response = team.pm.post("/api/projects", json={"name": "TRACKER"})
    assert response.status_code == 409
    other = make_project(team, "Other")
    assert team.pm.patch(f"/api/projects/{other['id']}", json={"name": "tracker"}).status_code == 409


@needs_postgres
@pytest.mark.parametrize("query", ["limit=201", "limit=0", "after=-1"])
def test_list_limits_are_enforced(team, query):
    assert team.pm.get("/api/projects?" + query).status_code == 422


@needs_postgres
def test_unknown_field_rejected_over_http(team):
    assert team.pm.post("/api/projects", json={"name": "P", "id": 1}).status_code == 422


@needs_postgres
def test_project_list_pages_with_the_cursor(team):
    ids = [make_project(team, f"P{i}")["id"] for i in range(5)]
    first = team.pm.get("/api/projects?limit=2").json()
    assert [p["id"] for p in first["items"]] == ids[:2]
    second = team.pm.get(f"/api/projects?limit=2&after={first['next_after']}").json()
    third = team.pm.get(f"/api/projects?limit=2&after={second['next_after']}").json()
    assert [p["id"] for p in second["items"] + third["items"]] == ids[2:]
    assert third["next_after"] is None


@needs_postgres
def test_archived_projects_are_hidden_and_reject_new_items(team):
    project = make_project(team)
    archived = team.pm.post(f"/api/projects/{project['id']}/archive").json()
    assert archived["archived_at"] is not None
    assert team.pm.get("/api/projects").json()["items"] == []
    assert len(team.pm.get("/api/projects?include_archived=true").json()["items"]) == 1
    assert team.pm.post(f"/api/projects/{project['id']}/epics", json={"title": "E"}).status_code == 409
    assert team.ba.post(f"/api/projects/{project['id']}/requirements", json={"title": "R"}).status_code == 409
    again = team.pm.post(f"/api/projects/{project['id']}/archive").json()
    assert again["archived_at"] == archived["archived_at"]  # archiving twice keeps the first time
    assert team.pm.post(f"/api/projects/{project['id']}/unarchive").json()["archived_at"] is None
    assert len(team.pm.get("/api/projects").json()["items"]) == 1


@needs_postgres
def test_epics_priority_filter_and_archive(team):
    project = make_project(team)
    low = make_epic(team, project["id"], "Low one", priority="low")
    medium = make_epic(team, project["id"], "Default one")
    assert medium["priority"] == "medium"
    url = f"/api/projects/{project['id']}/epics"
    assert [e["id"] for e in team.pm.get(url + "?priority=low").json()["items"]] == [low["id"]]
    assert team.pm.get(url + "?priority=urgent").status_code == 422
    team.pm.post(f"/api/epics/{low['id']}/archive")
    assert [e["id"] for e in team.pm.get(url).json()["items"]] == [medium["id"]]
    assert len(team.pm.get(url + "?include_archived=true").json()["items"]) == 2
    patched = team.pm.patch(f"/api/epics/{medium['id']}", json={"priority": "critical"}).json()
    assert patched["priority"] == "critical"
    assert team.pm.get("/api/projects/999999/epics").status_code == 404


@needs_postgres
def test_requirements_with_epics_and_acceptance_criteria(team):
    project = make_project(team)
    epic = make_epic(team, project["id"])
    with_epic = make_requirement(
        team, project["id"], epic_id=epic["id"], acceptance_criteria="Given a user\nWhen ...\nThen ..."
    )
    without = make_requirement(team, project["id"], "Report export")
    assert with_epic["acceptance_criteria"].startswith("Given a user")
    url = f"/api/projects/{project['id']}/requirements"
    assert [r["id"] for r in team.pm.get(f"{url}?epic_id={epic['id']}").json()["items"]] == [with_epic["id"]]
    assert len(team.pm.get(url).json()["items"]) == 2
    # Move into the epic, then take it out again.
    moved = team.ba.patch(f"/api/requirements/{without['id']}", json={"epic_id": epic["id"]}).json()
    assert moved["epic_id"] == epic["id"]
    removed = team.ba.patch(f"/api/requirements/{without['id']}", json={"epic_id": None}).json()
    assert removed["epic_id"] is None
    assert team.pm.get("/api/requirements/999999").status_code == 404


@needs_postgres
def test_requirement_epic_must_be_active_and_in_the_same_project(team):
    project = make_project(team, "A")
    other = make_project(team, "B")
    foreign_epic = make_epic(team, other["id"])
    archived_epic = make_epic(team, project["id"], "Old")
    team.pm.post(f"/api/epics/{archived_epic['id']}/archive")
    url = f"/api/projects/{project['id']}/requirements"
    for epic_id in (foreign_epic["id"], archived_epic["id"], 999999):
        assert team.ba.post(url, json={"title": "R", "epic_id": epic_id}).status_code == 422
    requirement = make_requirement(team, project["id"])
    patch = team.ba.patch(f"/api/requirements/{requirement['id']}", json={"epic_id": foreign_epic["id"]})
    assert patch.status_code == 422


@needs_postgres
def test_database_refuses_a_cross_project_epic_even_without_the_api(team):
    project = make_project(team, "A")
    other = make_project(team, "B")
    foreign_epic = make_epic(team, other["id"])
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
def test_database_refuses_unknown_priority_and_hard_deletes(team):
    project = make_project(team)
    epic = make_epic(team, project["id"])
    make_requirement(team, project["id"], epic_id=epic["id"])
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


# --- The page's own requests (runs the page script in Node) --------------------
#
# Bug 15 Dec 2026: the page built "/epics?include_archived=true" + "?" + query, so the
# epic list asked for "?include_archived=true?limit=200" and got 422. These tests run
# the real page script with a stub DOM and a recording fetch, then check the URLs it
# asked for: well-formed, and (with Postgres) answered 200 by the real API.

import json  # noqa: E402
import shutil  # noqa: E402
import subprocess  # noqa: E402
from urllib.parse import parse_qsl, urlsplit  # noqa: E402

TRACKER_PAGE = Path("app") / "static" / "tracker.html"
needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="needs Node.js")

PAGE_HARNESS = r"""
const vm = require("vm"), fs = require("fs");
const [pagePath, scenarioJson] = process.argv.slice(2);
const scenario = JSON.parse(scenarioJson);

let nodeCount = 0;
let focused = null;  // the node the page last focused
function makeNode(tag) {
  return {
    uid: ++nodeCount,  // identity: a node updated in place keeps its uid
    tag, listeners: {}, children: [], attrs: {}, dataset: {}, elements: [],
    hidden: false, checked: false, disabled: false, value: "", textContent: "", className: "", style: {},
    classLog: [],  // every class an SVG chart was given, in order (the draw-in check)
    addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); },
    append(...nodes) { this.children.push(...nodes); },
    replaceChildren(...nodes) { this.children = nodes; },
    setAttribute(key, value) { this.attrs[key] = value; if (key === "class") this.classLog.push(value); },
    focus() { focused = this; },
    removeAttribute(key) { delete this.attrs[key]; },
    reset() {},
  };
}
const nodes = {};
const byId = (id) => (nodes[id] ||= makeNode("#" + id));
// Every message the error banner shows, in order (a later action may clear it).
const shownErrors = [];
let errorText = "";
Object.defineProperty(byId("error-text"), "textContent", {
  get: () => errorText,
  set: (value) => { errorText = value; if (value) shownErrors.push(value); },
});
// Every "Saved." note shown, in order.
const shownSaved = [];
let savedText = "";
Object.defineProperty(byId("saved"), "textContent", {
  get: () => savedText,
  set: (value) => { savedText = value; if (value) shownSaved.push(value); },
});
for (const formId of ["epic-form", "requirement-form", "project-form"]) {
  const form = byId(formId);
  form.elements = [makeNode("input"), makeNode("select")];
  form.elements.epic_id = form.elements[1];
}
const document = {
  visibilityState: "visible",
  getElementById: byId,
  createElement: makeNode,
  createElementNS: (ns, tag) => Object.assign(makeNode(tag), { ns }),
  querySelectorAll: () => [],
};
// location.hash behaves like a browser's: assigning "x" reads back as "#x".
let hash = scenario.hash || "";
const windowListeners = {};
const window = {
  location: { origin: "http://page.test", get hash() { return hash; }, set hash(value) { hash = "#" + String(value).replace(/^#/, ""); } },
  addEventListener(type, fn) { (windowListeners[type] ||= []).push(fn); },
};
const intervals = [];  // the live-board timer, run by hand in the tab tests
class Option { constructor(text, value) { this.text = text; this.value = value; } }

const requested = [];
async function fetch(url, init) {
  const method = (init && init.method) || "GET";
  const sent = init && init.body;
  requested.push({ method, url, headers: (init && init.headers) || {},
                   body: sent instanceof Blob ? { blob: sent.size } : sent === undefined ? null : sent });
  const path = new URL(url, window.location.origin).pathname;
  if (path === "/api/auth/me") {
    if (scenario.logged_out) return { ok: false, status: 401, json: async () => ({ detail: "Log in first." }) };
    return { ok: true, status: 200,
             json: async () => ({ id: 1, username: "pat.pm", display_name: "Pat", csrf_token: "csrf-test-token" }) };
  }
  if (method !== "GET" && method !== "PATCH" && !/\/(archive|unarchive|copy|runs)$/.test(path)) {
    return { ok: true, status: 204, json: async () => null };
  }
  if (/^\/api\/projects\/\d+\/overview$/.test(path)) {
    return { ok: true, status: 200, json: async () => ({
      requirements: { total: 9, waiting_for_tests: 2, failed: 3, verified: 4 },
      test_cases: { total: 12, passed: 5, failed: 6, not_run: 1 },
      active_sprint: { id: scenario.sprint_id, name: scenario.sprint_name || "Sprint 1" },
      epics: scenario.no_epic_counts ? [] : [
        { epic_id: scenario.epic_id, total: 4, waiting_for_tests: 1, failed: 1, verified: 2 }] }) };
  }
  if (scenario.fail && path.includes(scenario.fail)) {
    return { ok: false, status: 422, json: async () => ({ detail: [{ loc: ["query", "limit"], msg: "bad" }] }) };
  }
  // Answers shaped like the API's, with the scenario's ids, so later requests use real ids.
  const tests = { linked: 1, passed: 0, failed: 1, not_run: 0 };
  const listItem = (id) => ({
    id, name: "P", title: "T", priority: "high", archived_at: null, epic_id: null,
    status: "failed", tests, step_count: 1, created_at: "2026-12-15T00:00:00Z",
    passed: 0, failed: 1, not_run: 0, tester_name: "QA",
    sprint: scenario.req_in_sprint ? { id: scenario.sprint_id, name: "S", state: "active" } : null,
    state: "active", summary: { total: 1, waiting_for_tests: 0, failed: 1, verified: 0 },
    my_role: scenario.role, user_id: 2, username: "bea.ba", display_name: "Bea", role: "ba",
  });
  const listIds = [
    [/\/epics$/, scenario.epic_id],
    [/^\/api\/projects\/\d+\/requirements$/, scenario.list_requirement_id || scenario.requirement_id],
    [/\/requirements$/, scenario.requirement_id],
    [/\/test-cases$/, scenario.test_case_id], [/\/runs$/, scenario.run_id],
    [/\/sprints$/, scenario.sprint_id], [/.*/, scenario.project_id],
  ];
  const step = { position: 1, action: "a", expected_result: "b" };
  let body = { items: [listItem(listIds.find(([re]) => re.test(path))[1])], next_after: null };
  if (/^\/api\/projects\/\d+$/.test(path)) {
    body = { id: scenario.project_id, name: "P", archived_at: null, my_role: scenario.role };
  }
  if (/^\/api\/test-cases\/\d+$/.test(path)) body = { ...listItem(scenario.test_case_id), steps: [step] };
  if (/^\/api\/test-cases\/\d+\/runs$/.test(path)) {  // newest first: failed, passed, not run, failed
    body.items = ["failed", "passed", "not_run", "failed"].map((status, i) => (
      { ...listItem(scenario.run_id - i), status }));
  }
  if (/^\/api\/sprints\/\d+\/board$/.test(path)) {
    const card = { ...listItem(scenario.requirement_id), status: "failed", live_status: "failed",
                   epic_title: "E", epic_priority: "high" };
    const done = { ...card, status: "verified", live_status: "verified", tests: { linked: 2, passed: 2, failed: 0, not_run: 0 } };
    const open = { ...card, status: "waiting_for_tests", live_status: "waiting_for_tests",
                   tests: { linked: 3, passed: 1, failed: 0, not_run: 2 } };
    body = { sprint: listItem(scenario.sprint_id),
             columns: { waiting_for_tests: [open], failed: [card], verified: [done] } };
  }
  if (/^\/api\/runs\/\d+\/evidence$/.test(path)) {
    body = { items: [{ id: scenario.evidence_id, run_id: scenario.run_id, position: 1,
                       filename: scenario.evidence_name || "shot.png", content_type: "image/png",
                       size_bytes: 2048, sha256: "0".repeat(64), uploaded_by: "quinn.qa",
                       created_at: "2026-12-16T00:00:00Z" }], next_after: null };
  }
  if (/^\/api\/runs\/\d+$/.test(path)) {
    body = { ...listItem(scenario.run_id), is_latest: true, results: [{ ...step, result: "failed", actual_result: null }] };
  }
  return { ok: true, status: 200, json: async () => body };
}

// The SVG charts the page drew: fixed ones by id, and those inside the sprint and epic rows.
function chartOf(svg) {
  return {
    ns: svg.ns || null, classLog: svg.classLog, role: svg.attrs.role || null,
    aria: svg.attrs["aria-label"] || null, hidden: "hidden" in svg.attrs, width: svg.attrs.width || null,
    parts: svg.children.map((c) => ({
      uid: c.uid, tag: c.tag, ns: c.ns || null, cls: c.attrs.class || null, x: c.attrs.x ?? null, width: c.attrs.width ?? null,
      dash: c.attrs["stroke-dasharray"] || null, offset: c.attrs["stroke-dashoffset"] || null,
      title: (c.children[0] && c.children[0].textContent) || null, text: c.textContent || null })),
  };
}
function svgsIn(node, found = []) {
  if (!node || typeof node !== "object") return found;
  if (node.tag === "svg") found.push(chartOf(node));
  for (const child of node.children || []) svgsIn(child, found);
  return found;
}
function texts(node, found = []) {
  if (!node || typeof node !== "object") return found;
  if (node.textContent) found.push(node.textContent);
  for (const child of node.children || []) texts(child, found);
  return found;
}
const chartsOf = () => ({
  donut: chartOf(byId("ov-req-donut")), testCases: chartOf(byId("ov-tc-bar")),
  results: chartOf(byId("results-bar")), strip: chartOf(byId("run-strip")),
  sprints: svgsIn(byId("sprints-list")), epics: svgsIn(byId("epics-list")),
});
const settle = () => new Promise((resolve) => setTimeout(resolve, 20));
const fire = async (id, type) => { for (const fn of byId(id).listeners[type] || []) fn(); await settle(); };

(async () => {
  const html = fs.readFileSync(pagePath, "utf8");
  const script = html.slice(html.indexOf("<script>") + 8, html.indexOf("</script>"));
  const context = vm.createContext({
    document, window, fetch, Option, URL, URLSearchParams, console, Blob, clearTimeout,
    // Short timers run (the overview refresh after a change); the "Saved" note's 2.5 s
    // hide timer does not, so the run does not wait for it.
    setTimeout: (fn, ms) => (ms >= 1000 ? 0 : setTimeout(fn, ms)),
    setInterval: (fn) => { intervals.push(fn); return 0; },  // run only by the tab tests
  });
  // Layout for the tab row: 80 px tabs 100 px apart in a 200 px row, but only once the
  // project is shown (a hidden row has no width, as in a browser).
  const TAB_IDS = ["overview", "members", "epics", "requirements", "testcases", "sprints"];
  byId("project-detail").hidden = true;  // as in the markup
  const shown = () => byId("project-detail").hidden === false;
  TAB_IDS.forEach((t, i) => Object.defineProperties(byId("tab-" + t), {
    offsetLeft: { get: () => (shown() ? 100 * i : 0) }, offsetWidth: { get: () => (shown() ? 80 : 0) } }));
  Object.defineProperty(byId("tabs"), "clientWidth", { get: () => (shown() ? 200 : 0) });
  vm.runInContext(script, context);
  await settle();
  if (scenario.logged_out) {  // a visitor who is not logged in only sees the login form
    process.stdout.write(JSON.stringify({ requested, shownErrors,
      loginShown: byId("auth-panel").hidden === false && byId("app").hidden === true }));
    return;
  }
  // What a user does: open a project, then use each filter. Errors go where the page
  // sends them (every caller in the page uses .catch(showError)).
  await context.selectProject(scenario.project_id).catch(context.showError);
  await settle();
  byId("epics-priority").value = "high"; await fire("epics-priority", "change");
  byId("epics-archived").checked = true; await fire("epics-archived", "change");
  byId("requirements-epic").value = String(scenario.epic_id); await fire("requirements-epic", "change");
  byId("projects-archived").checked = true; await fire("projects-archived", "change");
  byId("requirements-status").value = "failed"; await fire("requirements-status", "change");
  byId("testcases-status").value = "failed"; await fire("testcases-status", "change");
  byId("testcases-archived").checked = true; await fire("testcases-archived", "change");
  // A requirement's "linked tests", then a test case with its links, runs and one run.
  await context.showLinkedTests(scenario.requirement_id, makeNode("ul")).catch(context.showError);
  await context.selectTestCase(scenario.test_case_id).catch(context.showError);
  await context.openRun(scenario.run_id).catch(context.showError);
  byId("sprints-state").value = "active"; await fire("sprints-state", "change");
  await context.selectSprint(scenario.sprint_id).catch(context.showError);
  await settle();
  // What the open run shows: every node under the results, with its text and link.
  const runView = [];
  const walk = (node) => {
    if (!node || typeof node !== "object") return;
    runView.push({ tag: node.tag, text: node.textContent, href: node.href || null, type: node.type || null,
                   disabled: node.disabled });
    for (const child of node.children || []) walk(child);
  };
  walk(byId("run-results"));
  // Every text on the board's cards, column by column.
  const boardText = {};
  for (const column of ["waiting_for_tests", "failed", "verified"]) {
    const texts = [];
    const collect = (node) => {
      if (!node || typeof node !== "object") return;
      if (node.textContent) texts.push(node.textContent);
      for (const child of node.children || []) collect(child);
    };
    collect(byId("board-" + column));
    boardText[column] = texts;
  }
  if (scenario.upload) {  // the QA analyst attaches a file, then removes one
    const file = new File([new Uint8Array(scenario.upload)], "shot.png", { type: "text/html" });
    await context.uploadEvidence(scenario.run_id, 1, file).catch(context.showError);
    await context.removeEvidence(scenario.run_id, scenario.evidence_id).catch(context.showError);
  }
  // Tab actions, in order; a snapshot of the tabs and the new requests after each one.
  const TAB_NAMES = ["overview", "members", "epics", "requirements", "testcases", "sprints"];
  const tabState = () => ({
    selected: TAB_NAMES.filter((t) => byId("tab-" + t).attrs["aria-selected"] === "true"),
    tabindex: TAB_NAMES.map((t) => byId("tab-" + t).tabIndex),
    open: TAB_NAMES.filter((t) => byId("panel-" + t).hidden === false),
    hash, focused: focused && focused.tag,
  });
  const findButton = (node, text) => {
    if (!node || typeof node !== "object") return null;
    if (node.tag === "button" && String(node.textContent).startsWith(text)) return node;
    for (const child of node.children || []) { const hit = findButton(child, text); if (hit) return hit; }
    return null;
  };
  const tabSteps = [];
  tabSteps.push({ action: "start", ...tabState() });
  for (const step of scenario.tab_actions || []) {
    const before = requested.length;
    if (step.click) for (const fn of byId("tab-" + step.click).listeners.click) fn();
    if (step.key) for (const fn of byId("tab-" + step.key[0]).listeners.keydown) fn({ key: step.key[1], preventDefault() {} });
    if (step.hash !== undefined) { hash = step.hash; for (const fn of windowListeners.hashchange || []) fn(); }
    if (step.tick) for (const fn of intervals) fn();
    if (step.ov_sprint) for (const fn of byId("ov-sprint").listeners.click) fn();
    if (step.in_sprint) for (const fn of findButton(byId("requirements-list"), "In sprint").listeners.click) fn();
    if (step.linked_test) {
      const list = makeNode("ul");
      await context.showLinkedTests(scenario.requirement_id, list);
      for (const fn of findButton(list, "T").listeners.click) fn();
    }
    if (step.linked_requirement) for (const fn of findButton(byId("linked-requirements"), "T").listeners.click) fn();
    await settle(); await settle();
    tabSteps.push({ action: JSON.stringify(step), ...tabState(),
                    requests: requested.slice(before).map((r) => r.method + " " + r.url),
                    focusedText: focused && focused.textContent,
                    hint: byId("requirement-not-shown").hidden ? null : byId("requirement-not-shown").textContent });
  }
  let chartsBefore = null;
  if (scenario.redraw) {  // later redraws: after a change, the 15 s board refresh, a reloaded list
    chartsBefore = chartsOf();
    await context.loadOverview();
    await context.loadBoard(scenario.sprint_id);
    byId("epics-priority").value = "low"; await fire("epics-priority", "change");
    await context.loadOverview();
  }
  if (scenario.delete_requirement) {  // a change that reloads nothing else, then wait for the overview
    requested.length = 0;
    await context.api(["requirements", scenario.requirement_id], { method: "DELETE" }).catch(context.showError);
    await new Promise((resolve) => setTimeout(resolve, 400));
  }
  if (scenario.archive_only) {  // one change, then wait for the overview to reload
    await fire("project-archive", "click");
    await new Promise((resolve) => setTimeout(resolve, 400));
  }
  if (scenario.writes) {  // writes a user can make with one click: archive, then log out
    await fire("project-archive", "click");
    await fire("logout", "click");
  }
  process.stdout.write(JSON.stringify({
    requested,
    error: { hidden: byId("error").hidden, text: byId("error-text").textContent },
    shownErrors,
    shownSaved,
    loginShown: byId("auth-panel").hidden === false && byId("app").hidden === true,
    runView,
    tiles: Object.fromEntries(["ov-verified", "ov-total", "ov-tc-total",
      "ov-tc-passed", "ov-tc-failed", "ov-tc-not_run", "ov-sprint", "stat-verified", "stat-failed",
      "stat-waiting", "board-summary", "results-passed", "results-failed", "results-not_run"]
      .map((id) => [id, byId(id).textContent])),
    sprintLink: { hidden: byId("ov-sprint").hidden, noneHidden: byId("ov-sprint-none").hidden },

    boardText,
    charts: chartsOf(),
    chartsBefore,
    tabSteps,
    tabRowScroll: byId("tabs").scrollLeft,
    tabCounts: [byId("tab-count-requirements").textContent, byId("tab-count-testcases").textContent],
    stripText: byId("run-strip-text").textContent,
    legend: texts(byId("ov-req-legend")),
    runRows: texts(byId("runs-list")),
  }));
})().catch((error) => { console.error(error); process.exit(1); });
"""


def run_page(tmp_path, **scenario):
    harness = tmp_path / "harness.js"
    harness.write_text(PAGE_HARNESS, encoding="utf-8")
    scenario = {"project_id": 1, "epic_id": 1, "requirement_id": 1, "test_case_id": 1, "run_id": 1,
                "sprint_id": 1, "evidence_id": 1, "role": "pm", **scenario}
    result = subprocess.run(
        ["node", str(harness), str(TRACKER_PAGE.resolve()), json.dumps(scenario)],
        capture_output=True, text=True, encoding="utf-8", timeout=30, check=True,
    )
    return json.loads(result.stdout)


ALLOWED_QUERY = {
    re.compile(r"^/api/projects$"): {"include_archived", "limit", "after"},
    re.compile(r"^/api/projects/\d+/epics$"): {"include_archived", "priority", "limit", "after"},
    re.compile(r"^/api/projects/\d+/requirements$"): {"epic_id", "status", "sprint_id", "limit", "after"},
    re.compile(r"^/api/projects/\d+/sprints$"): {"state", "limit", "after"},
    re.compile(r"^/api/sprints/\d+/board$"): set(),
    re.compile(r"^/api/projects/\d+/test-cases$"): {"status", "include_archived", "requirement_id", "limit", "after"},
    re.compile(r"^/api/projects/\d+$"): set(),
    re.compile(r"^/api/projects/\d+/overview$"): set(),
    re.compile(r"^/api/requirements/\d+/test-cases$"): {"limit", "after"},
    re.compile(r"^/api/test-cases/\d+$"): set(),
    re.compile(r"^/api/test-cases/\d+/requirements$"): {"limit", "after"},
    re.compile(r"^/api/test-cases/\d+/runs$"): {"limit", "after"},
    re.compile(r"^/api/runs/\d+$"): set(),
    re.compile(r"^/api/runs/\d+/evidence$"): {"limit", "after"},
    re.compile(r"^/api/runs/\d+/steps/\d+/evidence$"): {"name"},
    re.compile(r"^/api/evidence/\d+/remove$"): set(),
    re.compile(r"^/api/auth/me$"): set(),
    re.compile(r"^/api/projects/\d+/members$"): {"limit", "after"},
}


@needs_node
def test_every_page_request_url_is_well_formed(tmp_path):
    page = run_page(tmp_path, project_id=7, epic_id=3, requirement_id=4, test_case_id=5, run_id=6, sprint_id=8)
    urls = [r["url"] for r in page["requested"]]
    assert any("/epics" in u and "include_archived=true" in u and "limit=200" in u for u in urls)
    assert any("/requirements" in u and "epic_id=3" in u for u in urls)
    assert any("/requirements" in u and "status=failed" in u for u in urls)
    assert any("/test-cases" in u and "status=failed" in u and "include_archived=true" in u for u in urls)
    assert any("/sprints" in u and "state=active" in u for u in urls)
    for path in ["/api/requirements/4/test-cases", "/api/test-cases/5", "/api/test-cases/5/requirements",
                 "/api/test-cases/5/runs", "/api/runs/6", "/api/runs/6/evidence", "/api/sprints/8/board"]:
        assert any(urlsplit(u).path == path for u in urls), path
    for url in urls:
        assert url.count("?") <= 1, url
        parts = urlsplit(url)
        allowed = next(keys for pattern, keys in ALLOWED_QUERY.items() if pattern.match(parts.path))
        params = parse_qsl(parts.query, keep_blank_values=True)
        assert {key for key, _ in params} <= allowed, url
        assert all(value != "" for _, value in params), url  # empty filters are left out
    assert page["shownErrors"] == []
    assert page["error"]["hidden"] is True, page["error"]


@needs_node
def test_every_write_from_the_page_sends_the_csrf_token(tmp_path):
    page = run_page(tmp_path, writes=True)
    writes = [r for r in page["requested"] if r["method"] != "GET"]
    assert {urlsplit(r["url"]).path for r in writes} == {"/api/projects/1/archive", "/api/auth/logout"}
    for request in writes:
        assert request["headers"].get("X-CSRF-Token") == "csrf-test-token", request
    assert page["loginShown"] is True  # after logging out
    assert page["shownErrors"] == []


@needs_node
def test_page_shows_the_login_form_without_an_error_when_logged_out(tmp_path):
    page = run_page(tmp_path, logged_out=True)
    assert page["loginShown"] is True
    assert [r["url"] for r in page["requested"]] == ["/api/auth/me"]  # nothing else loads
    assert page["shownErrors"] == []


@needs_node
def test_page_shows_api_errors(tmp_path):
    page = run_page(tmp_path, fail="/epics")
    assert page["shownErrors"], "a failing request must reach the error banner"
    assert any("422" in text and "/epics" in text for text in page["shownErrors"])


@needs_node
def test_error_stays_visible_until_the_next_action(tmp_path):
    page = run_page(tmp_path, fail="/board")  # the last thing the harness does is open a board
    assert page["error"]["hidden"] is False
    assert "/board" in page["error"]["text"]


@needs_node
@needs_postgres
def test_the_real_api_accepts_every_url_the_page_requests(team, tmp_path):
    project = make_project(team)
    epic = make_epic(team, project["id"], priority="high")
    requirement = make_requirement(team, project["id"], epic_id=epic["id"])
    test_case = team.qa.post(f"/api/projects/{project['id']}/test-cases", json={
        "title": "Login works", "steps": [{"action": "Log in", "expected_result": "Dashboard"}],
    }).json()
    team.qa.post(f"/api/test-cases/{test_case['id']}/requirements", json={"requirement_id": requirement["id"]})
    run = team.qa.post(f"/api/test-cases/{test_case['id']}/runs", json={}).json()
    sprint = team.pm.post(f"/api/projects/{project['id']}/sprints", json={"name": "Sprint 1"}).json()
    team.pm.post(f"/api/sprints/{sprint['id']}/requirements", json={"requirement_id": requirement["id"]})
    page = run_page(tmp_path, project_id=project["id"], epic_id=epic["id"], requirement_id=requirement["id"],
                    test_case_id=test_case["id"], run_id=run["id"], sprint_id=sprint["id"])
    assert len(page["requested"]) >= 15
    for request in page["requested"]:
        assert request["method"] == "GET"
        response = team.pm.get(request["url"])
        assert response.status_code == 200, (request["url"], response.text)


def _js_code_and_strings(script):
    """Split page JavaScript into code (comments removed) and its string literals."""
    code, strings, i = [], [], 0
    while i < len(script):
        ch = script[i]
        if script.startswith("//", i):
            i = script.index("\n", i)
        elif ch in "\"'`":
            end = i + 1
            while script[end] != ch:
                end += 2 if script[end] == "\\" else 1
            strings.append(script[i + 1:end])
            code.append('""')
            i = end + 1
        else:
            code.append(ch)
            i += 1
    return "".join(code), strings


def test_page_builds_urls_only_through_apiurl():
    html = TRACKER_PAGE.read_text(encoding="utf-8")
    code, strings = _js_code_and_strings(html[html.index("<script>") + 8:html.index("</script>")])
    # No query string is ever written by hand.
    assert not [s for s in strings if "?" in s or "&" in s], "query strings must come from apiUrl()"
    # fetch() is called in one place, the api() helper, which reports every failure.
    assert code.count("fetch(") == 1
    # api() and fetchAll() always get path segments (an array), never a ready-made URL.
    for call in re.finditer(r"\b(api|fetchAll)\(\s*(?!segments\b)(\S)", code):
        assert call.group(2) == "[", code[call.start():call.start() + 60]


# --- Evidence on the page (phase 5b) --------------------------------------------------

def _buttons(page):
    return [n["text"] for n in page["runView"] if n.get("tag") == "button"]


@needs_node
def test_evidence_names_are_text_and_links_go_through_apiurl(tmp_path):
    name = '<img src=x onerror="alert(1)">.png'
    page = run_page(tmp_path, role="qa", run_id=6, evidence_id=9, evidence_name=name)
    links = [n for n in page["runView"] if n.get("tag") == "a"]
    assert [(n["text"], n["href"]) for n in links] == [(name, "/api/evidence/9/file")]
    assert not any(n.get("tag") == "img" for n in page["runView"])  # shown as text, never as HTML
    assert page["shownErrors"] == []


@needs_node
@pytest.mark.parametrize("role", ["pm", "ba"])
def test_only_the_qa_analyst_sees_attach_and_remove(tmp_path, role):
    page = run_page(tmp_path, role=role)
    assert any(n.get("tag") == "a" for n in page["runView"])  # everyone can open the file
    assert "Attach" not in _buttons(page) and "Remove" not in _buttons(page)
    assert not any(n.get("type") == "file" for n in page["runView"])


@needs_node
def test_qa_attaches_and_removes_through_api_with_the_csrf_token(tmp_path):
    page = run_page(tmp_path, role="qa", run_id=6, evidence_id=9, upload=300)
    assert "Attach" in _buttons(page) and "Remove" in _buttons(page)
    writes = [r for r in page["requested"] if r["method"] != "GET"]
    assert [r["url"] for r in writes] == ["/api/runs/6/steps/1/evidence?name=shot.png", "/api/evidence/9/remove"]
    upload = writes[0]
    assert upload["body"] == {"blob": 300}  # the raw file, not JSON
    # The browser said text/html; the page sends no type of its own, the server checks the bytes.
    assert upload["headers"]["Content-Type"] == "application/octet-stream"
    for request in writes:
        assert request["headers"].get("X-CSRF-Token") == "csrf-test-token"
    assert page["shownErrors"] == []


@needs_node
def test_a_file_over_2_mib_is_refused_in_the_banner_before_uploading(tmp_path):
    page = run_page(tmp_path, role="qa", upload=2 * 1024 * 1024 + 1)
    assert not any(r["url"].startswith("/api/runs/1/steps/") for r in page["requested"])
    assert any("at most 2 MiB" in text for text in page["shownErrors"])


# --- Overview tiles, sprint tiles and the "Saved" note -------------------------------------

@needs_node
def test_overview_tiles_show_the_server_counts_through_apiurl(tmp_path):
    name = '<img src=x onerror="alert(1)">'
    page = run_page(tmp_path, project_id=7, sprint_id=8, sprint_name=name)
    assert "/api/projects/7/overview" in [r["url"] for r in page["requested"]]
    tiles = page["tiles"]
    assert (tiles["ov-verified"], tiles["ov-total"]) == ("4", "of 9")
    assert page["legend"] == ["Verified ", "4", " (44%)", "Failed ", "3", " (33%)", "Waiting for tests ", "2", " (22%)"]
    assert (tiles["ov-tc-total"], tiles["ov-tc-passed"], tiles["ov-tc-failed"], tiles["ov-tc-not_run"]) == (
        "(12)", "5", "6", "1")
    assert tiles["ov-sprint"] == name  # the sprint's name is text, never HTML
    assert page["sprintLink"] == {"hidden": False, "noneHidden": True}


@needs_node
def test_sprint_tiles_and_test_results_bar_come_from_the_board(tmp_path):
    page = run_page(tmp_path)
    tiles = page["tiles"]
    # The board answer has one card per column; its summary says 1 failed of 1.
    assert (tiles["stat-verified"], tiles["stat-failed"], tiles["stat-waiting"]) == ("0", "1", "0")
    assert tiles["board-summary"] == "of 1 requirement"
    # Test counts summed over the three cards: passed 0+2+1, failed 1+0+0, not run 0+0+2.
    assert (tiles["results-passed"], tiles["results-failed"], tiles["results-not_run"]) == ("3", "1", "2")
    results = page["charts"]["results"]
    assert [(p["x"], p["width"]) for p in results["parts"][1:]] == [("0", "50"), ("50", "16.67"), ("66.67", "33.33")]
    assert results["hidden"] is False


@needs_node
def test_reading_and_logging_in_or_out_show_no_saved_note(tmp_path):
    assert run_page(tmp_path)["shownSaved"] == []  # dozens of GETs
    page = run_page(tmp_path, writes=True)  # archive (a change), then log out (not one)
    assert page["shownSaved"] == ["Saved."]


@needs_node
def test_a_change_shows_saved_and_reloads_the_overview_once(tmp_path):
    page = run_page(tmp_path, archive_only=True)
    assert page["shownSaved"] == ["Saved."]
    assert page["shownErrors"] == []
    # A delete reloads nothing by itself: the overview must still refresh, once.
    page = run_page(tmp_path, delete_requirement=True)
    order = [(r["method"], urlsplit(r["url"]).path) for r in page["requested"]]
    assert order == [("DELETE", "/api/requirements/1"), ("GET", "/api/projects/1/overview")]


@needs_node
def test_deletes_and_removals_say_so(tmp_path):
    assert run_page(tmp_path, delete_requirement=True)["shownSaved"] == ["Deleted."]
    page = run_page(tmp_path, role="qa", upload=300)  # attach, then remove a file
    assert page["shownSaved"] == ["Saved.", "Removed."]


@needs_node
def test_a_failed_change_shows_the_banner_and_no_saved_note(tmp_path):
    page = run_page(tmp_path, archive_only=True, fail="/archive")
    assert page["shownSaved"] == []
    assert any("/archive" in text and "422" in text for text in page["shownErrors"])


@needs_node
def test_board_cards_spell_out_their_test_counts(tmp_path):
    board = run_page(tmp_path)["boardText"]
    assert "1 test · 0 passed · 1 failed · 0 not run" in board["failed"]  # singular
    assert "2 tests · 2 passed · 0 failed · 0 not run" in board["verified"]
    assert "3 tests · 1 passed · 0 failed · 2 not run" in board["waiting_for_tests"]
    assert not any(mark in text for texts in board.values() for text in texts for mark in "✓✗")


# --- Charts (inline SVG) --------------------------------------------------------------------

SVG = "http://www.w3.org/2000/svg"


def _segments(chart):
    return [p for p in chart["parts"] if p["cls"] and p["cls"].startswith("seg ")]


@needs_node
def test_every_chart_is_svg_with_an_aria_label_and_segment_titles(tmp_path):
    charts = run_page(tmp_path)["charts"]
    every = [charts["donut"], charts["testCases"], charts["results"], charts["strip"], *charts["sprints"], *charts["epics"]]
    assert len(every) == 6
    for chart in every:
        assert chart["role"] == "img" and chart["aria"], chart
    for chart in [*charts["sprints"], *charts["epics"]]:  # made by the script (the others are in the markup)
        assert chart["ns"] == SVG, chart
        assert all(part["ns"] == SVG for part in chart["parts"]), chart  # createElementNS, not createElement
        assert all(part["title"] for part in _segments(chart)), chart


@needs_node
def test_donut_segments_come_from_the_requirement_counts(tmp_path):
    donut = run_page(tmp_path)["charts"]["donut"]  # 4 verified, 3 failed, 2 waiting of 9
    segments = _segments(donut)
    assert [(p["cls"], p["dash"], p["offset"]) for p in segments] == [
        ("seg verified", "44.44 55.56", "25"),
        ("seg failed", "33.33 66.67", "80.56"),
        ("seg waiting_for_tests", "22.22 77.78", "47.23"),
    ]
    assert [p["title"] for p in segments] == [
        "Verified: 4 of 9 requirements (44%)", "Failed: 3 of 9 requirements (33%)",
        "Waiting for tests: 2 of 9 requirements (22%)"]
    assert donut["parts"][-1]["text"] == "9"  # the total in the middle
    assert donut["aria"] == "Requirements: 4 verified, 3 failed, 2 waiting for tests, 9 requirements in all"


@needs_node
def test_test_case_bar_widths_come_from_the_counts(tmp_path):
    bar = run_page(tmp_path)["charts"]["testCases"]  # 5 passed, 6 failed, 1 not run of 12
    assert [(p["cls"], p["x"], p["width"]) for p in _segments(bar)] == [
        ("seg passed", "0", "41.67"), ("seg failed", "41.67", "50"), ("seg not_run", "91.67", "8.33")]
    assert _segments(bar)[1]["title"] == "Failed: 6 of 12 test cases (50%)"
    assert bar["aria"] == "Test cases: 5 passed, 6 failed, 1 not run, 12 test cases in all"


@needs_node
def test_sprint_row_bar_comes_from_its_summary(tmp_path):
    [sprint] = run_page(tmp_path)["charts"]["sprints"]  # summary: 1 failed of 1
    assert [(p["cls"], p["width"]) for p in _segments(sprint)] == [
        ("seg verified", "0"), ("seg failed", "100"), ("seg waiting_for_tests", "0")]
    assert "1 failed" in sprint["aria"]


@needs_node
def test_epic_bar_comes_from_the_overview_and_an_empty_epic_says_so(tmp_path):
    page = run_page(tmp_path, epic_id=3)
    [epic] = page["charts"]["epics"]  # epic 3: 2 verified, 1 failed, 1 waiting
    assert [(p["cls"], p["x"], p["width"]) for p in _segments(epic)] == [
        ("seg verified", "0", "50"), ("seg failed", "50", "25"), ("seg waiting_for_tests", "75", "25")]
    assert epic["hidden"] is False
    page = run_page(tmp_path, epic_id=3, no_epic_counts=True)
    [epic] = page["charts"]["epics"]
    assert epic["hidden"] is True
    assert "nan" not in str(epic).lower()


@needs_node
def test_run_strip_has_a_square_per_run_newest_first_and_the_counts_as_text(tmp_path):
    page = run_page(tmp_path, run_id=20)
    strip = page["charts"]["strip"]
    assert [(p["cls"], p["x"], p["title"]) for p in strip["parts"]] == [
        ("seg failed", "0", "Run #20: failed"), ("seg passed", "13", "Run #19: passed"),
        ("seg not_run", "26", "Run #18: not run"), ("seg failed", "39", "Run #17: failed")]
    assert strip["width"] == "49"
    assert page["stripText"] == "4 runs: 1 passed, 2 failed, 1 not run"
    assert strip["aria"] == "Run history, newest first: 4 runs: 1 passed, 2 failed, 1 not run"


@needs_node
def test_charts_draw_in_once_and_later_redraws_update_in_place(tmp_path):
    page = run_page(tmp_path, redraw=True)
    charts, before = page["charts"], page["chartsBefore"]
    # Fixed charts: given the draw-in class once, on their first draw; redraws never again.
    for name in ("donut", "testCases", "results"):
        log = charts[name]["classLog"]
        assert sum("intro" in c for c in log) == 1 and "intro" in log[0], (name, log)
        # Updated in place: the very same segment elements, not new ones.
        assert [p["uid"] for p in charts[name]["parts"]] == [p["uid"] for p in before[name]["parts"]], name
    # Reloaded lists make new rows: the same epic's bar does not draw in a second time.
    [epic] = charts["epics"]
    assert all("intro" not in c for c in epic["classLog"]), epic["classLog"]
    [sprint] = charts["sprints"]
    assert all("intro" not in c for c in sprint["classLog"]), sprint["classLog"]


@needs_node
def test_run_rows_spell_out_their_step_counts(tmp_path):
    page = run_page(tmp_path)
    assert page["runRows"].count("0 passed · 1 failed · 0 not run") == 4  # one per run in the list
    shown = page["runRows"] + [t for texts in page["boardText"].values() for t in texts]
    assert not any(mark in text for text in shown for mark in "✓✗")
    html = TRACKER_PAGE.read_text(encoding="utf-8")
    assert "✓" not in html and "✗" not in html  # the old form is gone everywhere


# --- Tabs ------------------------------------------------------------------------------------

TAB_NAMES = ["overview", "members", "epics", "requirements", "testcases", "sprints"]


def _tabs(tmp_path, actions=(), **scenario):
    return run_page(tmp_path, tab_actions=list(actions), **scenario)["tabSteps"]


def _only(state, name):
    assert state["selected"] == [name] and state["open"] == [name], state
    assert state["tabindex"] == [0 if t == name else -1 for t in TAB_NAMES], state


@needs_node
def test_overview_is_the_default_tab_and_only_one_panel_shows(tmp_path):
    [start] = _tabs(tmp_path)
    _only(start, "overview")
    assert start["hash"] == ""  # opening the default does not add a hash


@needs_node
@pytest.mark.parametrize("given, expected", [
    ("#requirements", "requirements"), ("#sprints", "sprints"),
    ("#nonsense", "overview"), ('#<img src=x onerror="alert(1)">', "overview"), ("#", "overview"),
])
def test_the_hash_picks_the_tab_and_anything_else_means_overview(tmp_path, given, expected):
    [start] = _tabs(tmp_path, hash=given)
    _only(start, expected)


@needs_node
def test_a_click_sets_the_hash_and_back_switches_the_panel(tmp_path):
    steps = _tabs(tmp_path, [{"click": "epics"}, {"click": "testcases"}, {"hash": "#epics"}, {"hash": ""}])
    _only(steps[1], "epics")
    assert steps[1]["hash"] == "#epics"
    _only(steps[2], "testcases")
    assert steps[2]["hash"] == "#testcases"
    _only(steps[3], "epics")      # Back: the hash changed, the panel follows
    _only(steps[4], "overview")   # Back to no hash
    assert all(step.get("requests", []) == [] for step in steps)  # switching loads nothing


@needs_node
def test_arrow_keys_home_and_end_move_between_tabs_and_wrap(tmp_path):
    steps = _tabs(tmp_path, [{"key": ["overview", "ArrowLeft"]}, {"key": ["sprints", "ArrowRight"]},
                             {"key": ["overview", "ArrowRight"]}, {"key": ["members", "End"]},
                             {"key": ["sprints", "Home"]}, {"key": ["overview", "Enter"]}])
    assert [step["selected"] for step in steps[1:]] == [
        ["sprints"], ["overview"], ["members"], ["sprints"], ["overview"], ["overview"]]
    assert all(step["focused"] == "#tab-" + step["selected"][0] for step in steps[1:6])


@needs_node
def test_tab_counts_come_from_the_overview_without_a_new_request(tmp_path):
    page = run_page(tmp_path)
    assert page["tabCounts"] == ["9", "12"]
    paths = [urlsplit(r["url"]).path for r in page["requested"]]
    assert paths.count("/api/projects/1/overview") == 1


@needs_node
def test_links_switch_to_the_right_tab(tmp_path):
    steps = _tabs(tmp_path, [{"ov_sprint": True}, {"click": "overview"}, {"in_sprint": True},
                             {"linked_test": True}, {"linked_requirement": True}],
                  req_in_sprint=True, sprint_id=8, test_case_id=5, requirement_id=4)
    _only(steps[1], "sprints")
    assert "GET /api/sprints/8/board" in steps[1]["requests"]
    assert steps[1]["requests"].count("GET /api/sprints/8/board") == 1  # no second, wasted load
    _only(steps[3], "sprints")
    assert "GET /api/sprints/8/board" in steps[3]["requests"]
    _only(steps[4], "testcases")
    assert "GET /api/test-cases/5" in steps[4]["requests"]
    _only(steps[5], "requirements")
    assert steps[5]["focused"] == "li" and steps[5]["hint"] is None  # the row is shown and focused


@needs_node
def test_a_linked_requirement_hidden_by_a_filter_clears_the_filters_once(tmp_path):
    # The harness's last requirements filter is status=failed; the list holds #99, not #4.
    steps = _tabs(tmp_path, [{"linked_requirement": True}], requirement_id=4, list_requirement_id=99)
    _only(steps[1], "requirements")
    reloads = [r for r in steps[1]["requests"] if urlsplit(r.split(" ")[1]).path == "/api/projects/1/requirements"]
    assert len(reloads) == 1 and "status=" not in reloads[0] and "epic_id=" not in reloads[0], reloads
    assert steps[1]["hint"] == "Requirement #4 is not on the loaded pages: use Load more."


@needs_node
def test_the_board_refreshes_only_while_the_sprints_tab_is_open(tmp_path):
    steps = _tabs(tmp_path, [{"tick": True}, {"click": "sprints"}, {"tick": True}, {"click": "members"}, {"tick": True}],
                  sprint_id=8)
    board = "GET /api/sprints/8/board"
    assert board not in steps[1]["requests"]   # Overview open: no refresh
    assert board in steps[2]["requests"]       # opening Sprints reloads the open board once
    assert board in steps[3]["requests"]       # and the 15 s timer refreshes it there
    assert board not in steps[5]["requests"]   # another tab: no refresh


@needs_node
def test_a_phone_scrolls_the_tab_row_to_the_open_tab_once_the_project_shows(tmp_path):
    # #sprints is the sixth tab: 500 px in, 80 wide, in a 200 px row -> scrolled to 440.
    assert run_page(tmp_path, hash="#sprints")["tabRowScroll"] == 440
