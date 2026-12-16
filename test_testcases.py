"""Phase 3 tests: test cases, steps, links, runs, step results, derived status.

The status rules come from course slide 6 and docs/DECISIONS.md (ADR-001, ADR-003).
Each rule and each row of the design's examples table is a unit test against the
Python rules in app/status.py, and an integration test checks that the SQL the API
runs gives the same answer (needs TEST_DATABASE_URL; see test_db.py).
"""
import itertools

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine, insert
from sqlalchemy.exc import IntegrityError

from app import db
from app.models import TestCaseRequirement, TestStepResult
from app.schemas import RunCreate, StepResultUpdate, StepsReplace, TestCaseCreate
from app.status import (
    FAILED,
    NOT_RUN,
    PASSED,
    VERIFIED,
    WAITING,
    requirement_status,
    run_status,
    test_status,
)
from conftest import TEST_DATABASE_URL, make_project, make_requirement, needs_postgres


# --- Slide 6, rule by rule (no database) -------------------------------------------

def test_slide6_any_step_failed_means_the_test_failed():
    assert run_status([FAILED]) == FAILED
    assert run_status([PASSED, FAILED, PASSED]) == FAILED
    assert run_status([FAILED, NOT_RUN]) == FAILED


def test_slide6_all_steps_passed_means_the_test_passed():
    assert run_status([PASSED]) == PASSED
    assert run_status([PASSED, PASSED, PASSED]) == PASSED


def test_slide6_all_tests_passed_means_the_requirement_is_verified():
    assert requirement_status([PASSED]) == VERIFIED
    assert requirement_status([PASSED, PASSED, PASSED]) == VERIFIED


def test_slide6_any_test_failed_means_the_requirement_failed():
    assert requirement_status([FAILED]) == FAILED
    assert requirement_status([PASSED, FAILED]) == FAILED


def test_slide6_some_tests_not_run_means_waiting_for_tests():
    assert requirement_status([PASSED, NOT_RUN]) == WAITING
    assert requirement_status([NOT_RUN, NOT_RUN]) == WAITING


# --- Our answers in DECISIONS.md (no database) -------------------------------------

def test_a_run_with_steps_not_run_and_none_failed_is_not_run():
    assert run_status([PASSED, NOT_RUN]) == NOT_RUN
    assert run_status([NOT_RUN]) == NOT_RUN


def test_a_run_without_steps_is_not_run():
    assert run_status([]) == NOT_RUN


def test_failed_wins_over_not_run_for_a_requirement():
    assert requirement_status([NOT_RUN, FAILED]) == FAILED


def test_a_requirement_without_tests_is_waiting_for_tests():
    assert requirement_status([]) == WAITING


def test_only_the_latest_run_counts():
    assert test_status([]) == NOT_RUN                         # no run yet
    assert test_status([[FAILED], [PASSED]]) == PASSED        # failed, then fixed
    assert test_status([[PASSED], [FAILED]]) == FAILED        # passed, then broke
    assert test_status([[PASSED], [NOT_RUN]]) == NOT_RUN      # retest started, nothing set yet


# --- The examples table from the design --------------------------------------------
# Each linked test is a list of runs (oldest first); each run is a list of step results.

EXAMPLES = [
    ("none", [], WAITING),
    ("passed, passed", [[[PASSED]], [[PASSED, PASSED]]], VERIFIED),
    ("passed, not run", [[[PASSED]], [[NOT_RUN]]], WAITING),
    ("passed, failed: failed wins over not run", [[[PASSED]], [[FAILED, PASSED]]], FAILED),
    ("step 1 passed, step 2 not run: that test is not run", [[[PASSED, NOT_RUN]]], WAITING),
    ("failed in run 1, passed in run 2: that test is passed", [[[FAILED], [PASSED]]], VERIFIED),
    ("a linked test with no run yet", [[]], WAITING),
]


@pytest.mark.parametrize("name, tests, expected", EXAMPLES, ids=[e[0] for e in EXAMPLES])
def test_examples_table(name, tests, expected):
    assert requirement_status(test_status(runs) for runs in tests) == expected


# --- Request validation (no database) ------------------------------------------------

def test_requests_reject_unknown_fields():
    with pytest.raises(ValidationError):
        TestCaseCreate(title="T", status="passed")
    with pytest.raises(ValidationError):
        RunCreate(tester_name="QA", result="passed")
    with pytest.raises(ValidationError):
        StepResultUpdate(result="passed", run_id=3)


def test_tester_name_is_optional_and_at_most_100_characters():
    assert RunCreate().tester_name is None
    assert RunCreate(tester_name="   ").tester_name is None
    assert RunCreate(tester_name="x" * 100).tester_name
    with pytest.raises(ValidationError):
        RunCreate(tester_name="x" * 101)


def test_step_text_is_required_and_steps_are_limited():
    with pytest.raises(ValidationError):
        StepsReplace(steps=[{"action": " ", "expected_result": "ok"}])
    with pytest.raises(ValidationError):
        StepsReplace(steps=[{"action": "a", "expected_result": "b"}] * 101)
    assert len(StepsReplace(steps=[{"action": "a", "expected_result": "b"}] * 100).steps) == 100


def test_step_result_must_be_known_and_not_null():
    assert StepResultUpdate(result="failed").result == "failed"
    for bad in ["skipped", "PASSED", None]:
        with pytest.raises(ValidationError):
            StepResultUpdate(result=bad)


# --- Integration helpers --------------------------------------------------------------

def make_test_case(team, project_id, title="Login works", steps=1, **extra):
    body = {
        "title": title,
        "steps": [{"action": f"Do {i}", "expected_result": f"See {i}"} for i in range(1, steps + 1)],
        **extra,
    }
    response = team.qa.post(f"/api/projects/{project_id}/test-cases", json=body)
    assert response.status_code == 201, response.text
    return response.json()


def link(team, test_case_id, requirement_id):
    response = team.qa.post(f"/api/test-cases/{test_case_id}/requirements", json={"requirement_id": requirement_id})
    assert response.status_code == 204, response.text


def run_with(team, test_case_id, results, **extra):
    """Start a run and set each step's result (not_run is the default, so it is skipped)."""
    response = team.qa.post(f"/api/test-cases/{test_case_id}/runs", json=extra)
    assert response.status_code == 201, response.text
    run = response.json()
    for position, result in enumerate(results, start=1):
        if result != NOT_RUN:
            r = team.qa.patch(f"/api/runs/{run['id']}/steps/{position}", json={"result": result})
            assert r.status_code == 200, r.text
    return team.pm.get(f"/api/runs/{run['id']}").json()


def requirement(team, requirement_id):
    return team.pm.get(f"/api/requirements/{requirement_id}").json()


# --- The SQL gives the same answers as the rules --------------------------------------

@needs_postgres
@pytest.mark.parametrize("name, tests, expected", EXAMPLES, ids=[e[0] for e in EXAMPLES])
def test_examples_table_in_the_database(team, name, tests, expected):
    project = make_project(team)
    req = make_requirement(team, project["id"])
    for runs in tests:
        steps = len(runs[0]) if runs else 1
        case = make_test_case(team, project["id"], steps=steps)
        link(team, case["id"], req["id"])
        for results in runs:
            run_with(team, case["id"], results)
        assert team.pm.get(f"/api/test-cases/{case['id']}").json()["status"] == test_status(runs)
    got = requirement(team, req["id"])
    assert got["status"] == expected
    assert got["tests"]["linked"] == len(tests)


@needs_postgres
def test_run_status_sql_matches_the_rule_for_every_combination(team):
    """Every combination of passed / failed / not run over 1 to 3 steps."""
    project = make_project(team)
    cases = {n: make_test_case(team, project["id"], title=f"{n} steps", steps=n) for n in (1, 2, 3)}
    checked = 0
    for n, case in cases.items():
        for results in itertools.product([PASSED, FAILED, NOT_RUN], repeat=n):
            run = run_with(team, case["id"], results)
            assert run["status"] == run_status(results), results
            assert (run["passed"], run["failed"], run["not_run"]) == (
                results.count(PASSED), results.count(FAILED), results.count(NOT_RUN))
            listed = team.pm.get(f"/api/test-cases/{case['id']}").json()
            assert listed["status"] == run_status(results), results  # latest run = this one
            checked += 1
    assert checked == 3 + 9 + 27


# --- Test cases and steps --------------------------------------------------------------

@needs_postgres
def test_create_read_and_edit_a_test_case(team):
    project = make_project(team)
    case = make_test_case(team, project["id"], steps=2, description="Happy path")
    assert [s["position"] for s in case["steps"]] == [1, 2]
    assert case["status"] == NOT_RUN and case["step_count"] == 2 and case["last_run_at"] is None
    patched = team.qa.patch(f"/api/test-cases/{case['id']}", json={"title": "Login (renamed)"}).json()
    assert patched["title"] == "Login (renamed)" and len(patched["steps"]) == 2
    assert team.qa.patch(f"/api/test-cases/{case['id']}", json={"title": None}).status_code == 422
    assert team.pm.get("/api/test-cases/999999").status_code == 404


@needs_postgres
def test_replace_steps_adds_edits_reorders_and_removes(team):
    project = make_project(team)
    case = make_test_case(team, project["id"], steps=3)
    new_steps = [
        {"action": "Do 3", "expected_result": "See 3"},
        {"action": "Do 1 (edited)", "expected_result": "See 1"},
    ]
    replaced = team.qa.put(f"/api/test-cases/{case['id']}/steps", json={"steps": new_steps}).json()
    assert [(s["position"], s["action"]) for s in replaced["steps"]] == [(1, "Do 3"), (2, "Do 1 (edited)")]
    assert replaced["step_count"] == 2
    emptied = team.qa.put(f"/api/test-cases/{case['id']}/steps", json={"steps": []}).json()
    assert emptied["steps"] == []


@needs_postgres
def test_runs_keep_the_step_text_they_were_run_with(team):
    project = make_project(team)
    case = make_test_case(team, project["id"], steps=2)
    old = run_with(team, case["id"], [PASSED, FAILED])
    team.qa.put(f"/api/test-cases/{case['id']}/steps", json={"steps": [{"action": "New", "expected_result": "X"}]})
    history = team.pm.get(f"/api/runs/{old['id']}").json()
    assert [r["action"] for r in history["results"]] == ["Do 1", "Do 2"]
    assert history["status"] == FAILED


@needs_postgres
def test_copy_keeps_steps_but_not_links_or_runs(team):
    project = make_project(team)
    req = make_requirement(team, project["id"])
    case = make_test_case(team, project["id"], steps=2, description="D")
    link(team, case["id"], req["id"])
    run_with(team, case["id"], [PASSED, PASSED])
    copy = team.qa.post(f"/api/test-cases/{case['id']}/copy")
    assert copy.status_code == 201
    copy = copy.json()
    assert copy["title"] == "Copy of Login works" and copy["copied_from_id"] == case["id"]
    assert [s["action"] for s in copy["steps"]] == ["Do 1", "Do 2"] and copy["description"] == "D"
    assert copy["status"] == NOT_RUN
    assert team.pm.get(f"/api/test-cases/{copy['id']}/requirements").json()["items"] == []
    assert team.pm.get(f"/api/test-cases/{copy['id']}/runs").json()["items"] == []
    assert requirement(team, req["id"])["tests"]["linked"] == 1  # the copy changed nothing


@needs_postgres
def test_copy_title_stays_within_200_characters(team):
    project = make_project(team)
    case = make_test_case(team, project["id"], title="x" * 200)
    assert len(team.qa.post(f"/api/test-cases/{case['id']}/copy").json()["title"]) == 200


@needs_postgres
def test_test_case_list_filters_and_pages(team):
    project = make_project(team)
    req = make_requirement(team, project["id"])
    passing = make_test_case(team, project["id"], "A")
    failing = make_test_case(team, project["id"], "B")
    untested = make_test_case(team, project["id"], "C")
    run_with(team, passing["id"], [PASSED])
    run_with(team, failing["id"], [FAILED])
    link(team, failing["id"], req["id"])
    url = f"/api/projects/{project['id']}/test-cases"
    ids = lambda query: [c["id"] for c in team.pm.get(url + query).json()["items"]]  # noqa: E731
    assert ids("?status=passed") == [passing["id"]]
    assert ids("?status=failed") == [failing["id"]]
    assert ids("?status=not_run") == [untested["id"]]
    assert ids(f"?requirement_id={req['id']}") == [failing["id"]]
    first = team.pm.get(url + "?limit=2").json()
    second = team.pm.get(url + f"?limit=2&after={first['next_after']}").json()
    assert [c["id"] for c in first["items"] + second["items"]] == [passing["id"], failing["id"], untested["id"]]
    assert team.pm.get(url + "?status=verified").status_code == 422


# --- Archive ---------------------------------------------------------------------------

@needs_postgres
def test_archived_test_cases_do_not_count_but_stay_visible(team):
    project = make_project(team)
    req = make_requirement(team, project["id"])
    old = make_test_case(team, project["id"], "Obsolete")
    current = make_test_case(team, project["id"], "Current")
    for case in (old, current):
        link(team, case["id"], req["id"])
    run_with(team, old["id"], [FAILED])
    run_with(team, current["id"], [PASSED])
    assert requirement(team, req["id"])["status"] == FAILED
    team.qa.post(f"/api/test-cases/{old['id']}/archive")
    after = requirement(team, req["id"])
    assert after["status"] == VERIFIED and after["tests"]["linked"] == 1
    linked = team.pm.get(f"/api/requirements/{req['id']}/test-cases").json()["items"]
    assert {c["title"]: c["archived_at"] is not None for c in linked} == {"Obsolete": True, "Current": False}
    assert [c["id"] for c in team.pm.get(f"/api/projects/{project['id']}/test-cases").json()["items"]] == [current["id"]]
    team.qa.post(f"/api/test-cases/{old['id']}/unarchive")
    assert requirement(team, req["id"])["status"] == FAILED


@needs_postgres
def test_archived_test_case_or_project_refuses_new_runs_and_copies(team):
    project = make_project(team)
    case = make_test_case(team, project["id"])
    team.qa.post(f"/api/test-cases/{case['id']}/archive")
    assert team.qa.post(f"/api/test-cases/{case['id']}/runs", json={}).status_code == 409
    team.qa.post(f"/api/test-cases/{case['id']}/unarchive")
    team.pm.post(f"/api/projects/{project['id']}/archive")
    assert team.qa.post(f"/api/test-cases/{case['id']}/runs", json={}).status_code == 409
    assert team.qa.post(f"/api/test-cases/{case['id']}/copy").status_code == 409
    assert team.qa.post(f"/api/projects/{project['id']}/test-cases", json={"title": "T"}).status_code == 409


# --- Links ------------------------------------------------------------------------------

@needs_postgres
def test_link_and_unlink(team):
    project = make_project(team)
    req = make_requirement(team, project["id"])
    case = make_test_case(team, project["id"])
    link(team, case["id"], req["id"])
    link(team, case["id"], req["id"])  # linking twice changes nothing
    linked = team.pm.get(f"/api/test-cases/{case['id']}/requirements").json()["items"]
    assert [r["id"] for r in linked] == [req["id"]] and linked[0]["status"] == WAITING
    unlink_url = f"/api/test-cases/{case['id']}/requirements/{req['id']}/unlink"
    assert team.qa.post(unlink_url).status_code == 204
    assert team.qa.post(unlink_url).status_code == 404
    assert requirement(team, req["id"])["tests"]["linked"] == 0


@needs_postgres
def test_links_stay_inside_one_project(team):
    project = make_project(team, "A")
    other = make_project(team, "B")
    foreign = make_requirement(team, other["id"])
    case = make_test_case(team, project["id"])
    for requirement_id in (foreign["id"], 999999):
        r = team.qa.post(f"/api/test-cases/{case['id']}/requirements", json={"requirement_id": requirement_id})
        assert r.status_code == 422


@needs_postgres
def test_database_refuses_a_cross_project_link_even_without_the_api(team):
    project = make_project(team, "A")
    other = make_project(team, "B")
    foreign = make_requirement(team, other["id"])
    case = make_test_case(team, project["id"])
    engine = create_engine(db.sqlalchemy_url(TEST_DATABASE_URL))
    try:
        with pytest.raises(IntegrityError, match="fk_test_case_requirements_requirement"):
            with engine.begin() as conn:
                conn.execute(insert(TestCaseRequirement).values(
                    project_id=project["id"], test_case_id=case["id"], requirement_id=foreign["id"]))
        run = run_with(team, case["id"], [NOT_RUN])
        with pytest.raises(IntegrityError, match="ck_test_step_results_result"):
            with engine.begin() as conn:
                conn.execute(insert(TestStepResult).values(
                    test_run_id=run["id"], position=9, action="a", expected_result="b", result="skipped"))
    finally:
        engine.dispose()


# --- Runs, results, history, live status ----------------------------------------------

@needs_postgres
def test_a_run_copies_the_steps_and_starts_not_run(team):
    project = make_project(team)
    case = make_test_case(team, project["id"], steps=2)
    run = team.qa.post(f"/api/test-cases/{case['id']}/runs", json={"tester_name": " Ayşe ", "note": "build 42"})
    assert run.status_code == 201
    run = run.json()
    assert run["tester_name"] == "Ayşe" and run["note"] == "build 42" and run["is_latest"] is True
    assert [(r["position"], r["result"]) for r in run["results"]] == [(1, NOT_RUN), (2, NOT_RUN)]
    assert run["status"] == NOT_RUN


@needs_postgres
def test_a_test_case_without_steps_cannot_run(team):
    project = make_project(team)
    case = make_test_case(team, project["id"], steps=0)
    assert team.qa.post(f"/api/test-cases/{case['id']}/runs", json={}).status_code == 422


@needs_postgres
def test_only_the_latest_run_takes_results(team):
    project = make_project(team)
    case = make_test_case(team, project["id"])
    first = run_with(team, case["id"], [FAILED])
    second = run_with(team, case["id"], [NOT_RUN])
    assert team.pm.get(f"/api/runs/{first['id']}").json()["is_latest"] is False
    refused = team.qa.patch(f"/api/runs/{first['id']}/steps/1", json={"result": "passed"})
    assert refused.status_code == 409
    assert team.qa.patch(f"/api/runs/{second['id']}/steps/1", json={"result": "passed"}).status_code == 200
    assert team.qa.patch(f"/api/runs/{second['id']}/steps/2", json={"result": "passed"}).status_code == 404
    assert team.pm.get(f"/api/runs/{first['id']}").json()["status"] == FAILED  # history unchanged


@needs_postgres
def test_actual_result_is_recorded(team):
    project = make_project(team)
    case = make_test_case(team, project["id"])
    run = run_with(team, case["id"], [NOT_RUN])
    body = {"result": "failed", "actual_result": "Error 500 on submit"}
    updated = team.qa.patch(f"/api/runs/{run['id']}/steps/1", json=body).json()
    assert updated["results"][0]["actual_result"] == "Error 500 on submit"
    assert updated["status"] == FAILED


@needs_postgres
def test_run_history_is_newest_first_and_paged(team):
    project = make_project(team)
    case = make_test_case(team, project["id"])
    ids = [run_with(team, case["id"], [result])["id"] for result in (FAILED, PASSED, FAILED)]
    url = f"/api/test-cases/{case['id']}/runs"
    first = team.pm.get(url + "?limit=2").json()
    assert [r["id"] for r in first["items"]] == ids[::-1][:2]
    second = team.pm.get(url + f"?limit=2&after={first['next_after']}").json()
    assert [r["id"] for r in second["items"]] == [ids[0]] and second["next_after"] is None
    assert [r["status"] for r in first["items"] + second["items"]] == [FAILED, PASSED, FAILED]


@needs_postgres
def test_live_status_a_result_changes_the_requirement_at_once(team):
    """Slide 4: when QA sets a result, the requirement shows it right away."""
    project = make_project(team)
    req = make_requirement(team, project["id"])
    case = make_test_case(team, project["id"], steps=2)
    link(team, case["id"], req["id"])
    run = run_with(team, case["id"], [NOT_RUN, NOT_RUN])
    assert requirement(team, req["id"])["status"] == WAITING
    team.qa.patch(f"/api/runs/{run['id']}/steps/1", json={"result": "passed"})
    assert requirement(team, req["id"])["status"] == WAITING
    team.qa.patch(f"/api/runs/{run['id']}/steps/2", json={"result": "failed"})
    assert requirement(team, req["id"])["status"] == FAILED
    team.qa.patch(f"/api/runs/{run['id']}/steps/2", json={"result": "passed"})
    got = requirement(team, req["id"])
    assert got["status"] == VERIFIED and got["tests"] == {"linked": 1, "passed": 1, "failed": 0, "not_run": 0}


@needs_postgres
def test_requirement_list_filters_by_derived_status(team):
    project = make_project(team)
    reqs = {name: make_requirement(team, project["id"], name) for name in ("ok", "bad", "open")}
    for name, result in (("ok", PASSED), ("bad", FAILED)):
        case = make_test_case(team, project["id"], name)
        link(team, case["id"], reqs[name]["id"])
        run_with(team, case["id"], [result])
    url = f"/api/projects/{project['id']}/requirements"
    for status, name in ((VERIFIED, "ok"), (FAILED, "bad"), (WAITING, "open")):
        items = team.pm.get(url + f"?status={status}").json()["items"]
        assert [r["title"] for r in items] == [name] and items[0]["status"] == status
    assert team.pm.get(url + "?status=passed").status_code == 422
