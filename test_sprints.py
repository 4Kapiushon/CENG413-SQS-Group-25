"""Phase 4 tests: sprints, the requirements in them, and the live board.

Rules from slides 3-5 and 9 and docs/DECISIONS.md (ADR-001, ADR-004). Integration tests
need TEST_DATABASE_URL (see test_db.py).
"""
from datetime import date

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine, insert, update
from sqlalchemy.exc import IntegrityError

from app import db
from app.models import Requirement, Sprint, SprintRequirement
from app.schemas import SprintCreate, SprintUpdate
from app.status import FAILED, NOT_RUN, PASSED, VERIFIED, WAITING, board_status, sprint_summary
from conftest import TEST_DATABASE_URL, make_epic, make_project, make_requirement, needs_postgres


# --- Board rules (no database) -------------------------------------------------------

def test_open_sprint_board_shows_the_live_status():
    for state in ("planned", "active"):
        assert board_status(state, FAILED, None) == FAILED
        assert board_status(state, VERIFIED, WAITING) == VERIFIED  # a stale snapshot is ignored


def test_closed_sprint_board_shows_the_status_at_close():
    assert board_status("closed", VERIFIED, FAILED) == FAILED


def test_sprint_summary_counts_per_column():
    assert sprint_summary([WAITING, FAILED, FAILED, VERIFIED]) == {
        "total": 4, WAITING: 1, FAILED: 2, VERIFIED: 1}
    assert sprint_summary([]) == {"total": 0, WAITING: 0, FAILED: 0, VERIFIED: 0}


# --- Request validation (no database) -------------------------------------------------

def test_sprint_requests_reject_unknown_fields_and_state():
    for body in ({"name": "S1", "state": "active"}, {"name": "S1", "id": 3}, {"name": "S1", "closed_at": None}):
        with pytest.raises(ValidationError):
            SprintCreate(**body)


def test_sprint_dates_are_optional_but_in_order():
    assert SprintCreate(name="S1").start_date is None
    assert SprintCreate(name="S1", start_date=date(2026, 12, 1), end_date=date(2026, 12, 1)).end_date
    with pytest.raises(ValidationError, match="end_date"):
        SprintCreate(name="S1", start_date=date(2026, 12, 14), end_date=date(2026, 12, 1))


def test_sprint_name_cannot_be_blank_or_null():
    with pytest.raises(ValidationError):
        SprintCreate(name="  ")
    with pytest.raises(ValidationError):
        SprintUpdate(name=None)


# --- Helpers --------------------------------------------------------------------------

def make_sprint(api, project_id, name="Sprint 1", **extra):
    response = api.post(f"/api/projects/{project_id}/sprints", json={"name": name, **extra})
    assert response.status_code == 201, response.text
    return response.json()


def add(api, sprint_id, requirement_id):
    return api.post(f"/api/sprints/{sprint_id}/requirements", json={"requirement_id": requirement_id})


def make_test_case(api, project_id, requirement_id, steps=1, title="Test"):
    body = {"title": title, "steps": [{"action": f"Do {i}", "expected_result": f"See {i}"} for i in range(steps)]}
    case = api.post(f"/api/projects/{project_id}/test-cases", json=body).json()
    r = api.post(f"/api/test-cases/{case['id']}/requirements", json={"requirement_id": requirement_id})
    assert r.status_code == 204, r.text
    return case


def run_with(api, test_case_id, results):
    run = api.post(f"/api/test-cases/{test_case_id}/runs", json={}).json()
    for position, result in enumerate(results, start=1):
        if result != NOT_RUN:
            r = api.patch(f"/api/runs/{run['id']}/steps/{position}", json={"result": result})
            assert r.status_code == 200, r.text
    return run


def board(api, sprint_id):
    response = api.get(f"/api/sprints/{sprint_id}/board")
    assert response.status_code == 200, response.text
    return response.json()


def column_of(board_json, requirement_id):
    found = [c for c, cards in board_json["columns"].items() if any(card["id"] == requirement_id for card in cards)]
    assert len(found) == 1, board_json
    return found[0]


# --- Slide 9 demo, end to end ---------------------------------------------------------

@needs_postgres
def test_slide9_demo_end_to_end(api):
    """Slide 9: "Create a project, write a requirement and a test, put it in a sprint,
    run the test, fail one step, show the board change." """
    project = make_project(api, "Demo shop")
    epic = make_epic(api, project["id"], "Checkout", priority="high")
    requirement = make_requirement(
        api, project["id"], "Customer pays by card", epic_id=epic["id"],
        acceptance_criteria="Given a cart, when the customer pays, then an order exists.",
    )
    test = make_test_case(api, project["id"], requirement["id"], steps=2, title="Card payment")
    sprint = make_sprint(api, project["id"], "Sprint 1", goal="Checkout works")
    assert add(api, sprint["id"], requirement["id"]).status_code == 204
    assert api.post(f"/api/sprints/{sprint['id']}/start").json()["state"] == "active"

    before = board(api, sprint["id"])
    assert column_of(before, requirement["id"]) == WAITING
    assert before["sprint"]["summary"] == {"total": 1, WAITING: 1, FAILED: 0, VERIFIED: 0}

    run = api.post(f"/api/test-cases/{test['id']}/runs", json={"tester_name": "QA"}).json()
    api.patch(f"/api/runs/{run['id']}/steps/1", json={"result": "passed"})
    assert column_of(board(api, sprint["id"]), requirement["id"]) == WAITING  # step 2 not run yet

    failed = api.patch(f"/api/runs/{run['id']}/steps/2",
                       json={"result": "failed", "actual_result": "Payment page shows error 500"})
    assert failed.status_code == 200

    after = board(api, sprint["id"])
    assert column_of(after, requirement["id"]) == FAILED          # the card moved by itself
    card = after["columns"][FAILED][0]
    assert card["epic_title"] == "Checkout" and card["tests"] == {"linked": 1, "passed": 0, "failed": 1, "not_run": 0}
    assert after["sprint"]["summary"] == {"total": 1, WAITING: 0, FAILED: 1, VERIFIED: 0}
    listed = api.get(f"/api/projects/{project['id']}/sprints").json()["items"][0]
    assert listed["summary"][FAILED] == 1                         # the sprint shows it too (slide 4)
    assert api.get(f"/api/requirements/{requirement['id']}").json()["sprint"] == {
        "id": sprint["id"], "name": "Sprint 1", "state": "active"}

    # Retest after a fix: the card moves on to Verified.
    run_with(api, test["id"], [PASSED, PASSED])
    assert column_of(board(api, sprint["id"]), requirement["id"]) == VERIFIED


# --- States -------------------------------------------------------------------------------

@needs_postgres
def test_sprint_states_planned_active_closed(api):
    project = make_project(api)
    sprint = make_sprint(api, project["id"])
    assert sprint["state"] == "planned" and sprint["started_at"] is None
    started = api.post(f"/api/sprints/{sprint['id']}/start").json()
    assert started["state"] == "active" and started["started_at"] is not None
    assert api.post(f"/api/sprints/{sprint['id']}/start").status_code == 409
    closed = api.post(f"/api/sprints/{sprint['id']}/close").json()
    assert closed["state"] == "closed" and closed["closed_at"] is not None
    assert api.post(f"/api/sprints/{sprint['id']}/close").status_code == 409
    assert api.post(f"/api/sprints/{sprint['id']}/start").status_code == 409  # no reopen


@needs_postgres
def test_closing_a_planned_sprint_cancels_it(api):
    project = make_project(api)
    sprint = make_sprint(api, project["id"])
    assert api.post(f"/api/sprints/{sprint['id']}/close").json()["state"] == "closed"


@needs_postgres
def test_one_active_sprint_per_project(api):
    project = make_project(api)
    other_project = make_project(api, "Other")
    first, second = make_sprint(api, project["id"], "S1"), make_sprint(api, project["id"], "S2")
    elsewhere = make_sprint(api, other_project["id"], "S1")
    api.post(f"/api/sprints/{first['id']}/start")
    refused = api.post(f"/api/sprints/{second['id']}/start")
    assert refused.status_code == 409 and "active sprint" in refused.json()["detail"]
    assert api.post(f"/api/sprints/{elsewhere['id']}/start").status_code == 200
    api.post(f"/api/sprints/{first['id']}/close")
    assert api.post(f"/api/sprints/{second['id']}/start").status_code == 200


@needs_postgres
def test_database_refuses_a_second_active_sprint_even_without_the_api(api):
    project = make_project(api)
    make_sprint(api, project["id"], "S1")
    make_sprint(api, project["id"], "S2")
    engine = create_engine(db.sqlalchemy_url(TEST_DATABASE_URL))
    try:
        with pytest.raises(IntegrityError, match="uq_sprints_one_active_per_project"):
            with engine.begin() as conn:
                conn.execute(update(Sprint).where(Sprint.project_id == project["id"]).values(state="active"))
    finally:
        engine.dispose()


# --- Adding and removing requirements --------------------------------------------------

@needs_postgres
def test_add_and_remove_requirements(api):
    project = make_project(api)
    req = make_requirement(api, project["id"])
    sprint = make_sprint(api, project["id"])
    assert add(api, sprint["id"], req["id"]).status_code == 204
    assert add(api, sprint["id"], req["id"]).status_code == 204  # twice: no change
    assert api.get(f"/api/sprints/{sprint['id']}").json()["summary"]["total"] == 1
    in_sprint = api.get(f"/api/projects/{project['id']}/requirements?sprint_id={sprint['id']}").json()["items"]
    assert [r["id"] for r in in_sprint] == [req["id"]]
    remove = f"/api/sprints/{sprint['id']}/requirements/{req['id']}/remove"
    assert api.post(remove).status_code == 204
    assert api.post(remove).status_code == 404
    assert api.get(f"/api/requirements/{req['id']}").json()["sprint"] is None


@needs_postgres
def test_a_requirement_is_in_one_open_sprint_and_does_not_carry_over(api):
    project = make_project(api)
    req = make_requirement(api, project["id"])
    first, second = make_sprint(api, project["id"], "S1"), make_sprint(api, project["id"], "S2")
    add(api, first["id"], req["id"])
    refused = add(api, second["id"], req["id"])
    assert refused.status_code == 409 and "S1" in refused.json()["detail"]
    api.post(f"/api/sprints/{first['id']}/close")
    assert api.get(f"/api/sprints/{second['id']}").json()["summary"]["total"] == 0  # no carry-over
    assert add(api, second["id"], req["id"]).status_code == 204
    assert api.get(f"/api/requirements/{req['id']}").json()["sprint"]["name"] == "S2"
    assert board(api, first["id"])["sprint"]["summary"]["total"] == 1  # still in S1's history


@needs_postgres
def test_requirements_stay_inside_one_project(api):
    project = make_project(api, "A")
    other = make_project(api, "B")
    foreign = make_requirement(api, other["id"])
    sprint = make_sprint(api, project["id"])
    assert add(api, sprint["id"], foreign["id"]).status_code == 422
    assert add(api, sprint["id"], 999999).status_code == 422
    engine = create_engine(db.sqlalchemy_url(TEST_DATABASE_URL))
    try:
        with pytest.raises(IntegrityError, match="fk_sprint_requirements_requirement"):
            with engine.begin() as conn:
                conn.execute(insert(SprintRequirement).values(
                    project_id=project["id"], sprint_id=sprint["id"], requirement_id=foreign["id"]))
    finally:
        engine.dispose()


@needs_postgres
def test_a_sprint_holds_at_most_200_requirements(api):
    project = make_project(api)
    sprint = make_sprint(api, project["id"])
    engine = create_engine(db.sqlalchemy_url(TEST_DATABASE_URL))
    try:
        with engine.begin() as conn:
            ids = conn.execute(insert(Requirement).returning(Requirement.id),
                               [{"project_id": project["id"], "title": f"R{i}"} for i in range(201)]).scalars().all()
            conn.execute(insert(SprintRequirement), [
                {"project_id": project["id"], "sprint_id": sprint["id"], "requirement_id": rid} for rid in ids[:200]])
    finally:
        engine.dispose()
    refused = add(api, sprint["id"], ids[200])
    assert refused.status_code == 409 and "200" in refused.json()["detail"]
    full = board(api, sprint["id"])
    assert full["sprint"]["summary"]["total"] == 200 and len(full["columns"][WAITING]) == 200


# --- Closed sprints are frozen ------------------------------------------------------------

@needs_postgres
def test_closed_sprint_board_is_frozen_and_the_sprint_cannot_change(api):
    project = make_project(api)
    req = make_requirement(api, project["id"])
    other = make_requirement(api, project["id"], "Other")
    test = make_test_case(api, project["id"], req["id"])
    sprint = make_sprint(api, project["id"])
    add(api, sprint["id"], req["id"])
    api.post(f"/api/sprints/{sprint['id']}/start")
    run_with(api, test["id"], [FAILED])
    api.post(f"/api/sprints/{sprint['id']}/close")
    run_with(api, test["id"], [PASSED])                       # fixed after the sprint closed
    frozen = board(api, sprint["id"])
    card = frozen["columns"][FAILED][0]
    assert card["id"] == req["id"] and card["status"] == FAILED and card["live_status"] == VERIFIED
    assert frozen["sprint"]["summary"][FAILED] == 1
    assert api.get(f"/api/projects/{project['id']}/sprints").json()["items"][0]["summary"][FAILED] == 1
    assert add(api, sprint["id"], other["id"]).status_code == 409
    assert api.post(f"/api/sprints/{sprint['id']}/requirements/{req['id']}/remove").status_code == 409
    assert api.patch(f"/api/sprints/{sprint['id']}", json={"goal": "x"}).status_code == 409


@needs_postgres
def test_active_sprint_board_is_always_live(api):
    project = make_project(api)
    req = make_requirement(api, project["id"])
    test = make_test_case(api, project["id"], req["id"])
    sprint = make_sprint(api, project["id"])
    add(api, sprint["id"], req["id"])
    api.post(f"/api/sprints/{sprint['id']}/start")
    for result, column in ((FAILED, FAILED), (PASSED, VERIFIED), (FAILED, FAILED)):
        run_with(api, test["id"], [result])
        assert column_of(board(api, sprint["id"]), req["id"]) == column
    api.post(f"/api/test-cases/{test['id']}/archive")        # no active tests left
    assert column_of(board(api, sprint["id"]), req["id"]) == WAITING


# --- Lists, names, dates, archive ----------------------------------------------------------

@needs_postgres
def test_board_cards_are_ordered_by_epic_priority(api):
    project = make_project(api)
    sprint = make_sprint(api, project["id"])
    titles = []
    for priority in ("low", "critical", None, "high"):
        epic_id = make_epic(api, project["id"], f"E {priority}", priority=priority)["id"] if priority else None
        req = make_requirement(api, project["id"], f"R {priority}", epic_id=epic_id)
        add(api, sprint["id"], req["id"])
        titles.append(req["title"])
    cards = board(api, sprint["id"])["columns"][WAITING]
    assert [c["title"] for c in cards] == ["R critical", "R high", "R low", "R None"]


@needs_postgres
def test_sprint_list_filters_and_pages(api):
    project = make_project(api)
    s1, s2, s3 = (make_sprint(api, project["id"], f"S{i}") for i in (1, 2, 3))
    api.post(f"/api/sprints/{s1['id']}/close")
    api.post(f"/api/sprints/{s2['id']}/start")
    url = f"/api/projects/{project['id']}/sprints"
    assert [s["id"] for s in api.get(url + "?state=planned").json()["items"]] == [s3["id"]]
    assert [s["id"] for s in api.get(url + "?state=active").json()["items"]] == [s2["id"]]
    first = api.get(url + "?limit=2").json()
    second = api.get(url + f"?limit=2&after={first['next_after']}").json()
    assert [s["id"] for s in first["items"] + second["items"]] == [s1["id"], s2["id"], s3["id"]]
    assert api.get(url + "?state=open").status_code == 422


@needs_postgres
def test_sprint_names_dates_and_edits(api):
    project = make_project(api)
    sprint = make_sprint(api, project["id"], "Sprint 1", start_date="2026-12-01", end_date="2026-12-14")
    assert api.post(f"/api/projects/{project['id']}/sprints", json={"name": "SPRINT 1"}).status_code == 409
    other = make_project(api, "Other")
    make_sprint(api, other["id"], "Sprint 1")                  # unique per project only
    edited = api.patch(f"/api/sprints/{sprint['id']}", json={"goal": "Checkout", "name": "Sprint 1b"}).json()
    assert edited["goal"] == "Checkout" and edited["name"] == "Sprint 1b"
    bad = api.patch(f"/api/sprints/{sprint['id']}", json={"end_date": "2026-11-01"})  # before the stored start
    assert bad.status_code == 422
    assert api.patch(f"/api/sprints/{sprint['id']}", json={"state": "active"}).status_code == 422


@needs_postgres
def test_archived_project_refuses_new_sprints_and_additions(api):
    project = make_project(api)
    req = make_requirement(api, project["id"])
    sprint = make_sprint(api, project["id"])
    api.post(f"/api/projects/{project['id']}/archive")
    assert api.post(f"/api/projects/{project['id']}/sprints", json={"name": "S2"}).status_code == 409
    assert add(api, sprint["id"], req["id"]).status_code == 409
    assert api.post(f"/api/sprints/{sprint['id']}/start").status_code == 409


@needs_postgres
def test_unknown_sprint_is_404(api):
    assert api.get("/api/sprints/999999").status_code == 404
    assert api.get("/api/sprints/999999/board").status_code == 404
    assert api.post("/api/sprints/999999/start").status_code == 404
