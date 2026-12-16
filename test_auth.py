"""Phase 5a tests: login, sessions, CSRF, roles per project, requirement delete.

Course slide 7: "Roles and permissions: Login, a role per project. A QA analyst cannot
delete a requirement. The API says 403." Slide 3 gives the roles' work. The role x
action table below is this file's own copy, written from the slides, not imported from
app/auth.py, so a mistake in the app's table fails here (docs/DECISIONS.md ADR-005).
"""
import hashlib
import logging
import re
from datetime import timedelta

import pytest
from sqlalchemy import create_engine, insert, select, update

import main
from app import auth, db
from app.models import Project, ProjectMember, User, UserSession
from conftest import (
    PASSWORD,
    REGISTRATION_CODE,
    TEST_DATABASE_URL,
    TINY_PNG,
    Team,
    attach,
    make_epic,
    make_project,
    make_requirement,
    needs_postgres,
    new_client,
    register,
)

# --- Passwords (no database) --------------------------------------------------------

def test_password_hash_round_trip_and_format():
    stored = auth.hash_password("a long enough password")
    assert stored.startswith("scrypt$16384$8$1$")  # production parameters: 16 MiB per hash
    assert "a long enough password" not in stored
    assert auth.verify_password("a long enough password", stored)
    assert not auth.verify_password("a long enough passworD", stored)
    assert auth.hash_password("same") != auth.hash_password("same")  # random salt


@pytest.mark.parametrize("stored", [None, "", "md5$abc", "scrypt$1$2$3$not-base64!$x", "scrypt$x$8$1$AA==$AA=="])
def test_unknown_users_and_broken_hashes_never_verify(stored):
    assert auth.verify_password("anything at all", stored) is False


# --- The role x action table, from slides 3 and 7 -------------------------------------

EXPECTED_ROLES = {
    "read": {"pm", "ba", "qa"},
    "project.edit": {"pm"},
    "members.manage": {"pm"},
    "epic.write": {"pm"},
    "requirement.write": {"ba"},
    "requirement.delete": {"pm", "ba"},   # QA gets 403 (slide 7); the PM may also delete
    "test_case.write": {"qa"},
    "run.write": {"qa"},
    "evidence.write": {"qa"},           # PM and BA view and download, never remove (5b)
    "sprint.write": {"pm"},
}


def test_app_role_table_matches_the_slides():
    assert {action: roles for action, (roles, _) in auth.ACTIONS.items()} == EXPECTED_ROLES


# --- Public and protected routes (no database) ----------------------------------------

PUBLIC = {("get", "/healthz"), ("get", "/readyz"), ("get", "/"), ("get", "/api/info"),
          ("post", "/api/auth/register"), ("post", "/api/auth/login")}


def _operations():
    for path, operations in main.app.openapi()["paths"].items():
        for method in operations:
            yield method, path


@pytest.fixture
def dummy_database(monkeypatch):
    """A database URL that is never reached: requests without a session stop at 401."""
    monkeypatch.setenv("DATABASE_URL", "postgres://u:p@localhost:1/none")
    db.dispose_engine()
    yield
    db.dispose_engine()


def test_every_data_route_needs_a_login(dummy_database):
    client = new_client()
    protected = [(m, p) for m, p in _operations() if (m, p) not in PUBLIC]
    assert len(protected) >= 45
    for method, path in protected:
        url = re.sub(r"\{[^}]+\}", "1", path)  # every path parameter becomes 1
        response = client.request(method.upper(), url, json={})
        assert response.status_code == 401, (method, path, response.status_code)


def test_probes_stay_public_with_or_without_a_cookie(dummy_database):
    for cookies in ({}, {auth.COOKIE: "forged"}):
        client = new_client()
        client.cookies.update(cookies)
        assert client.get("/healthz").status_code == 200
        assert client.get("/readyz").status_code in (200, 503)  # 503: the dummy database is down
        assert client.get("/tracker").status_code == 200


# --- Registration and login (Postgres) ------------------------------------------------

def _register(client, **overrides):
    body = {"username": "alex", "password": PASSWORD, "registration_code": REGISTRATION_CODE, **overrides}
    return client.post("/api/auth/register", json=body)


@needs_postgres
def test_register_needs_the_team_code_and_closes_without_it(database, monkeypatch):
    client = new_client()
    assert _register(client, registration_code="wrong").status_code == 403
    monkeypatch.delenv("REGISTRATION_CODE")
    response = _register(client)
    assert response.status_code == 403 and "closed" in response.json()["detail"]


@needs_postgres
@pytest.mark.parametrize("overrides, status", [
    ({"username": "ab"}, 422),
    ({"username": "Has Space"}, 422),
    ({"username": "x" * 41}, 422),
    ({"password": "too short"}, 422),
    ({"password": "x" * 129}, 422),
    ({"display_name": "x" * 101}, 422),
])
def test_register_checks_its_input_without_echoing_it(database, overrides, status):
    response = _register(new_client(), **overrides)
    assert response.status_code == status
    if "password" in overrides:
        assert overrides["password"] not in response.text


@needs_postgres
def test_register_logs_in_with_a_safe_cookie_and_stores_only_hashes(database):
    client = new_client()
    response = _register(client, username="  Alex ", display_name="Alex A")
    assert response.status_code == 201
    assert response.json()["username"] == "alex"
    cookie = response.headers["set-cookie"]
    assert cookie.startswith("__Host-session=")
    for flag in ("HttpOnly", "Secure", "Path=/", "SameSite=lax"):
        assert flag.lower() in cookie.lower(), flag
    token = client.cookies[auth.COOKIE]
    engine = create_engine(db.sqlalchemy_url(TEST_DATABASE_URL))
    try:
        with engine.connect() as conn:
            user = conn.execute(select(User)).one()
            session_id = conn.execute(select(UserSession.id)).scalar_one()
    finally:
        engine.dispose()
    assert PASSWORD not in user.password_hash and user.password_hash.startswith("scrypt$")
    assert user.user_key.startswith("local:")
    assert session_id == hashlib.sha256(token.encode()).hexdigest() != token
    assert _register(new_client(), username="ALEX").status_code == 409


@needs_postgres
def test_login_logout_and_me(database):
    register("alex")
    client = new_client()
    assert client.get("/api/auth/me").status_code == 401
    wrong = client.post("/api/auth/login", json={"username": "alex", "password": "not the password"})
    unknown = client.post("/api/auth/login", json={"username": "nobody", "password": PASSWORD})
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json()  # does not reveal which usernames exist
    login = client.post("/api/auth/login", json={"username": "ALEX", "password": PASSWORD})
    assert login.status_code == 200
    csrf = login.json()["csrf_token"]
    me = client.get("/api/auth/me").json()
    assert me["username"] == "alex" and me["csrf_token"] == csrf
    assert client.post("/api/auth/logout").status_code == 403          # no CSRF token
    old_cookie = client.cookies[auth.COOKIE]
    assert client.post("/api/auth/logout", headers={"X-CSRF-Token": csrf}).status_code == 204
    replay = new_client()
    replay.cookies.set(auth.COOKIE, old_cookie)
    assert replay.get("/api/auth/me").status_code == 401                # ended on the server


@needs_postgres
def test_five_failed_logins_lock_the_account_for_15_minutes(database):
    register("alex")
    client = new_client()
    for _ in range(5):
        assert client.post("/api/auth/login", json={"username": "alex", "password": "wrong password"}).status_code == 401
    right = client.post("/api/auth/login", json={"username": "alex", "password": PASSWORD})
    assert right.status_code == 429
    other = register("sam")  # other accounts are not affected
    assert other.get("/api/auth/me").status_code == 200


@needs_postgres
def test_wrong_registration_codes_are_rate_limited(database):
    client = new_client()
    for _ in range(10):
        assert _register(client, registration_code="guess").status_code == 403
    assert _register(client).status_code == 429


@needs_postgres
def test_sessions_end_when_idle_or_too_old_and_survive_a_restart(database):
    client = register("alex")
    db.dispose_engine()  # like a restart, or another replica: sessions live in Postgres
    assert client.get("/api/auth/me").status_code == 200
    engine = create_engine(db.sqlalchemy_url(TEST_DATABASE_URL))
    try:
        with engine.begin() as conn:
            conn.execute(update(UserSession).values(last_seen_at=UserSession.last_seen_at - timedelta(hours=13)))
        assert client.get("/api/auth/me").status_code == 401
        client = register("sam")
        with engine.begin() as conn:
            conn.execute(update(UserSession).values(expires_at=UserSession.created_at))
        assert client.get("/api/auth/me").status_code == 401
    finally:
        engine.dispose()


@needs_postgres
def test_writes_need_the_csrf_token_and_a_same_site_origin(database):
    client = register("alex")
    token = client.headers.pop("X-CSRF-Token")
    assert client.post("/api/projects", json={"name": "P"}).status_code == 403
    assert client.post("/api/projects", json={"name": "P"}, headers={"X-CSRF-Token": "x" + token}).status_code == 403
    evil = {"X-CSRF-Token": token, "Origin": "https://evil.example"}
    assert client.post("/api/projects", json={"name": "P"}, headers=evil).status_code == 403
    assert client.post("/api/auth/login", json={"username": "alex", "password": PASSWORD},
                       headers={"Origin": "https://evil.example"}).status_code == 403
    same = {"X-CSRF-Token": token, "Origin": "https://testserver"}
    assert client.post("/api/projects", json={"name": "P"}, headers=same).status_code == 201
    assert client.get("/api/projects").status_code == 200  # reads need no token


@needs_postgres
def test_passwords_codes_and_tokens_never_reach_the_logs(database, caplog):
    caplog.set_level(logging.DEBUG)
    client = register("alex")
    client.post("/api/auth/login", json={"username": "alex", "password": "a wrong password"})
    client.post("/api/auth/login", json={"username": "alex", "password": PASSWORD})
    secrets = [PASSWORD, "a wrong password", REGISTRATION_CODE, client.cookies[auth.COOKIE],
               client.headers["X-CSRF-Token"]]
    for secret in secrets:
        assert secret not in caplog.text


# --- Claiming the data from before login ----------------------------------------------

@needs_postgres
def test_claim_gives_unowned_projects_to_the_configured_user_only(database, monkeypatch):
    engine = create_engine(db.sqlalchemy_url(TEST_DATABASE_URL))
    try:
        with engine.begin() as conn:
            old = conn.execute(insert(Project).values(name="Old demo").returning(Project.id)).scalar_one()
        owned_by_other = register("sam")
        owned_by_other.post("/api/projects", json={"name": "Sam's"})
        monkeypatch.setenv("CLAIM_UNOWNED_PROJECTS_FOR", "Demo.PM")
        assert register("someone").get("/api/projects").json()["items"] == []
        demo = register("demo.pm")
        projects = demo.get("/api/projects").json()["items"]
        assert [(p["id"], p["my_role"]) for p in projects] == [(old, "pm")]
        with engine.connect() as conn:
            members = conn.execute(select(ProjectMember.project_id, ProjectMember.role)).all()
        assert len(members) == 2  # Sam's own project is untouched
    finally:
        engine.dispose()


# --- Roles in a project -----------------------------------------------------------------

@needs_postgres
def test_creator_is_pm_and_members_see_only_their_projects(team):
    project = make_project(team)
    assert project["my_role"] == "pm"
    roles = {who: getattr(team, who).get("/api/projects").json()["items"] for who in ("pm", "ba", "qa", "outsider")}
    assert [p["my_role"] for p in roles["ba"]] == ["ba"] and [p["my_role"] for p in roles["qa"]] == ["qa"]
    assert roles["outsider"] == []
    assert team.outsider.get(f"/api/projects/{project['id']}").json() == {"detail": "Project not found."}
    members = team.qa.get(f"/api/projects/{project['id']}/members").json()["items"]
    assert {(m["username"], m["role"]) for m in members} == {("pat.pm", "pm"), ("bea.ba", "ba"), ("quinn.qa", "qa")}


@needs_postgres
def test_slide7_a_qa_analyst_cannot_delete_a_requirement(team):
    project = make_project(team)
    requirement = make_requirement(team, project["id"])
    response = team.qa.delete(f"/api/requirements/{requirement['id']}")
    assert response.status_code == 403
    assert response.json() == {"detail": "A QA analyst cannot delete requirements."}
    assert team.qa.get(f"/api/requirements/{requirement['id']}").status_code == 200  # still there
    assert team.ba.delete(f"/api/requirements/{requirement['id']}").status_code == 204


@needs_postgres
def test_member_rules(team):
    project = make_project(team)
    url = f"/api/projects/{project['id']}/members"
    pm_id = team.pm.get("/api/auth/me").json()["id"]
    assert team.pm.post(url, json={"username": "nobody", "role": "qa"}).status_code == 422
    assert team.pm.post(url, json={"username": "bea.ba", "role": "qa"}).status_code == 409
    assert team.pm.post(url, json={"username": "olly.outsider", "role": "boss"}).status_code == 422
    # A project keeps at least one PM.
    assert team.pm.patch(f"{url}/{pm_id}", json={"role": "ba"}).status_code == 409
    assert team.pm.post(f"{url}/{pm_id}/remove").status_code == 409
    ba_id = team.ba.get("/api/auth/me").json()["id"]
    assert team.pm.patch(f"{url}/{ba_id}", json={"role": "pm"}).json()["role"] == "pm"
    assert team.pm.post(f"{url}/{pm_id}/remove").status_code == 204    # another PM exists now
    assert team.pm.get(f"/api/projects/{project['id']}").status_code == 404


# --- Requirement delete (soft, ADR-005) ---------------------------------------------------

@needs_postgres
def test_deleted_requirement_disappears_but_closed_boards_keep_it(team):
    project = make_project(team)
    pid = project["id"]
    gone, kept = make_requirement(team, pid, "Gone"), make_requirement(team, pid, "Kept")
    case = team.qa.post(f"/api/projects/{pid}/test-cases", json={
        "title": "T", "steps": [{"action": "a", "expected_result": "b"}]}).json()
    assert team.qa.post(f"/api/test-cases/{case['id']}/requirements", json={"requirement_id": gone["id"]}).status_code == 204
    closed = team.pm.post(f"/api/projects/{pid}/sprints", json={"name": "Closed"}).json()
    team.pm.post(f"/api/sprints/{closed['id']}/requirements", json={"requirement_id": gone["id"]})
    team.pm.post(f"/api/sprints/{closed['id']}/close")
    open_sprint = team.pm.post(f"/api/projects/{pid}/sprints", json={"name": "Open"}).json()
    team.pm.post(f"/api/sprints/{open_sprint['id']}/requirements", json={"requirement_id": gone["id"]})

    assert team.pm.delete(f"/api/requirements/{gone['id']}").status_code == 204
    assert team.pm.delete(f"/api/requirements/{gone['id']}").status_code == 404
    assert team.pm.get(f"/api/requirements/{gone['id']}").status_code == 404
    listed = team.pm.get(f"/api/projects/{pid}/requirements").json()["items"]
    assert [r["id"] for r in listed] == [kept["id"]]
    assert team.pm.get(f"/api/test-cases/{case['id']}/requirements").json()["items"] == []
    assert team.ba.patch(f"/api/requirements/{gone['id']}", json={"title": "Back"}).status_code == 404
    assert team.qa.post(f"/api/test-cases/{case['id']}/requirements",
                        json={"requirement_id": gone["id"]}).status_code == 422
    assert team.pm.post(f"/api/sprints/{open_sprint['id']}/requirements",
                        json={"requirement_id": gone["id"]}).status_code == 422
    open_board = team.pm.get(f"/api/sprints/{open_sprint['id']}/board").json()
    assert open_board["sprint"]["summary"]["total"] == 0                # left its open sprint
    closed_board = team.pm.get(f"/api/sprints/{closed['id']}/board").json()
    cards = [c for column in closed_board["columns"].values() for c in column]
    assert [(c["id"], c["deleted"]) for c in cards] == [(gone["id"], True)]  # history kept


# --- Every endpoint x every role -----------------------------------------------------------

def _scenario(team, n):
    """A project with one of everything; ids for building URLs."""
    project = make_project(team, f"Scenario {n}")
    pid = project["id"]
    epic = make_epic(team, pid)
    req = make_requirement(team, pid, "Linked")
    req2 = make_requirement(team, pid, "Free")
    case = team.qa.post(f"/api/projects/{pid}/test-cases", json={
        "title": "T", "steps": [{"action": "a", "expected_result": "b"}]}).json()
    team.qa.post(f"/api/test-cases/{case['id']}/requirements", json={"requirement_id": req["id"]})
    run = team.qa.post(f"/api/test-cases/{case['id']}/runs", json={}).json()
    sprint = team.pm.post(f"/api/projects/{pid}/sprints", json={"name": "S"}).json()
    team.pm.post(f"/api/sprints/{sprint['id']}/requirements", json={"requirement_id": req["id"]})
    qa_user = team.qa.get("/api/auth/me").json()["id"]
    evidence = attach(team.qa, run["id"])
    assert evidence.status_code == 201, evidence.text
    return {"project": pid, "epic": epic["id"], "requirement": req["id"], "free": req2["id"],
            "test_case": case["id"], "run": run["id"], "sprint": sprint["id"], "qa_user": qa_user,
            "evidence": evidence.json()["id"]}


# (method, url template, body, action). Each must answer 2xx for the allowed roles.
ENDPOINTS = [
    ("GET", "/api/projects/{project}", None, "read"),
    ("GET", "/api/projects/{project}/members", None, "read"),
    ("GET", "/api/projects/{project}/epics", None, "read"),
    ("GET", "/api/epics/{epic}", None, "read"),
    ("GET", "/api/projects/{project}/overview", None, "read"),
    ("GET", "/api/projects/{project}/requirements", None, "read"),
    ("GET", "/api/requirements/{requirement}", None, "read"),
    ("GET", "/api/requirements/{requirement}/test-cases", None, "read"),
    ("GET", "/api/projects/{project}/test-cases", None, "read"),
    ("GET", "/api/test-cases/{test_case}", None, "read"),
    ("GET", "/api/test-cases/{test_case}/requirements", None, "read"),
    ("GET", "/api/test-cases/{test_case}/runs", None, "read"),
    ("GET", "/api/runs/{run}", None, "read"),
    ("GET", "/api/projects/{project}/sprints", None, "read"),
    ("GET", "/api/sprints/{sprint}", None, "read"),
    ("GET", "/api/sprints/{sprint}/board", None, "read"),
    ("GET", "/api/runs/{run}/evidence", None, "read"),
    ("GET", "/api/evidence/{evidence}/file", None, "read"),
    ("PATCH", "/api/projects/{project}", {"description": "x"}, "project.edit"),
    ("POST", "/api/projects/{project}/archive", None, "project.edit"),
    ("POST", "/api/projects/{project}/unarchive", None, "project.edit"),
    ("POST", "/api/projects/{project}/members", {"username": "olly.outsider", "role": "qa"}, "members.manage"),
    ("PATCH", "/api/projects/{project}/members/{qa_user}", {"role": "ba"}, "members.manage"),
    ("POST", "/api/projects/{project}/members/{qa_user}/remove", None, "members.manage"),
    ("POST", "/api/projects/{project}/epics", {"title": "E2"}, "epic.write"),
    ("PATCH", "/api/epics/{epic}", {"title": "E3"}, "epic.write"),
    ("POST", "/api/epics/{epic}/archive", None, "epic.write"),
    ("POST", "/api/epics/{epic}/unarchive", None, "epic.write"),
    ("POST", "/api/projects/{project}/requirements", {"title": "R2"}, "requirement.write"),
    ("PATCH", "/api/requirements/{requirement}", {"acceptance_criteria": "Given ..."}, "requirement.write"),
    ("DELETE", "/api/requirements/{requirement}", None, "requirement.delete"),
    ("POST", "/api/projects/{project}/test-cases", {"title": "T2"}, "test_case.write"),
    ("PATCH", "/api/test-cases/{test_case}", {"title": "T3"}, "test_case.write"),
    ("PUT", "/api/test-cases/{test_case}/steps", {"steps": [{"action": "c", "expected_result": "d"}]}, "test_case.write"),
    ("POST", "/api/test-cases/{test_case}/copy", None, "test_case.write"),
    ("POST", "/api/test-cases/{test_case}/archive", None, "test_case.write"),
    ("POST", "/api/test-cases/{test_case}/unarchive", None, "test_case.write"),
    ("POST", "/api/test-cases/{test_case}/requirements", {"requirement_id": "{free}"}, "test_case.write"),
    ("POST", "/api/test-cases/{test_case}/requirements/{requirement}/unlink", None, "test_case.write"),
    ("POST", "/api/test-cases/{test_case}/runs", {}, "run.write"),
    ("PATCH", "/api/runs/{run}/steps/1", {"result": "failed"}, "run.write"),
    ("POST", "/api/runs/{run}/steps/1/evidence", TINY_PNG, "evidence.write"),  # raw file body
    ("POST", "/api/evidence/{evidence}/remove", None, "evidence.write"),
    ("POST", "/api/projects/{project}/sprints", {"name": "S2"}, "sprint.write"),
    ("PATCH", "/api/sprints/{sprint}", {"goal": "g"}, "sprint.write"),
    ("POST", "/api/sprints/{sprint}/start", None, "sprint.write"),
    ("POST", "/api/sprints/{sprint}/close", None, "sprint.write"),
    ("POST", "/api/sprints/{sprint}/requirements", {"requirement_id": "{free}"}, "sprint.write"),
    ("POST", "/api/sprints/{sprint}/requirements/{requirement}/remove", None, "sprint.write"),
]


def test_the_endpoint_table_covers_every_project_route():
    """A new endpoint without a row here fails: every route must state its roles."""
    covered = {(m.lower(), url) for m, url, _, _ in ENDPOINTS}
    normalise = {"project_id": "project", "epic_id": "epic", "requirement_id": "requirement",
                 "test_case_id": "test_case", "run_id": "run", "sprint_id": "sprint", "user_id": "qa_user",
                 "evidence_id": "evidence"}
    for method, path in _operations():
        if (method, path) in PUBLIC or path.startswith("/api/auth/") or path == "/api/projects":
            continue
        for old, new in normalise.items():
            path = path.replace("{" + old + "}", "{" + new + "}")
        path = path.replace("{position}", "1")
        assert (method, path) in covered, (method, path)


@needs_postgres
@pytest.mark.parametrize("method, template, body, action", ENDPOINTS, ids=[f"{m} {u}" for m, u, _, _ in ENDPOINTS])
def test_every_role_gets_the_right_answer(database, method, template, body, action):
    """Allowed roles: 2xx. Other members: 403. Not a member: 404. Not logged in: 401.
    Each allowed role gets its own fresh project, because writes change state."""
    team = Team()
    allowed = EXPECTED_ROLES[action]

    def call(client, ids):
        url = template.format(**ids)
        if isinstance(body, bytes):
            return attach(client, ids["run"], content=body)
        json_body = None if body is None else {
            k: (ids[v[1:-1]] if isinstance(v, str) and v.startswith("{") else v) for k, v in body.items()
        }
        return client.request(method, url, json=json_body)

    ids = _scenario(team, 0)
    for role in ("pm", "ba", "qa"):
        if role not in allowed:
            response = call(getattr(team, role), ids)
            assert response.status_code == 403, (role, response.text)
    assert call(team.outsider, ids).status_code == 404
    assert call(team.anon, ids).status_code == 401
    for n, role in enumerate(sorted(allowed), start=1):
        response = call(getattr(team, role), _scenario(team, n))
        assert 200 <= response.status_code < 300, (role, response.status_code, response.text)
