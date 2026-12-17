"""Project overview counts for the tracker page's tiles: GET /api/projects/{id}/overview.

Read-only; any member may read it. Requirements are counted without deleted ones and
test cases without archived ones, per derived status (app/status.py). Integration tests
need TEST_DATABASE_URL (see test_db.py).
"""
from conftest import make_epic, make_project, make_requirement, needs_postgres
from test_testcases import link, make_test_case, run_with

EMPTY = {
    "requirements": {"total": 0, "waiting_for_tests": 0, "failed": 0, "verified": 0},
    "test_cases": {"total": 0, "passed": 0, "failed": 0, "not_run": 0},
    "active_sprint": None,
    "epics": [],
}


def overview(client, project_id):
    response = client.get(f"/api/projects/{project_id}/overview")
    assert response.status_code == 200, response.text
    return response.json()


@needs_postgres
def test_logged_out_gets_401(team):
    project = make_project(team)
    response = team.anon.get(f"/api/projects/{project['id']}/overview")
    assert response.status_code == 401


@needs_postgres
def test_non_member_and_missing_project_get_404(team):
    project = make_project(team)
    assert team.outsider.get(f"/api/projects/{project['id']}/overview").status_code == 404
    assert team.pm.get("/api/projects/999999/overview").status_code == 404


@needs_postgres
def test_every_role_can_read_it(team):
    project = make_project(team)
    for client in (team.pm, team.ba, team.qa):
        assert overview(client, project["id"]) == EMPTY


@needs_postgres
def test_counts_requirements_and_test_cases_per_status(team):
    project = make_project(team)
    pid = project["id"]
    verified = make_requirement(team, pid, title="Verified one")
    failed = make_requirement(team, pid, title="Failed one")
    make_requirement(team, pid, title="Waiting, no tests")
    passing = make_test_case(team, pid, title="Passes", steps=2)
    failing = make_test_case(team, pid, title="Fails", steps=2)
    make_test_case(team, pid, title="Never run")
    link(team, passing["id"], verified["id"])
    link(team, failing["id"], failed["id"])
    run_with(team, passing["id"], ["passed", "passed"])
    run_with(team, failing["id"], ["passed", "failed"])
    assert overview(team.pm, pid) == {
        "requirements": {"total": 3, "waiting_for_tests": 1, "failed": 1, "verified": 1},
        "test_cases": {"total": 3, "passed": 1, "failed": 1, "not_run": 1},
        "active_sprint": None,
        "epics": [],
    }


@needs_postgres
def test_only_the_latest_run_counts(team):
    pid = make_project(team)["id"]
    test_case = make_test_case(team, pid)
    run_with(team, test_case["id"], ["failed"])
    run_with(team, test_case["id"], ["passed"])
    assert overview(team.qa, pid)["test_cases"] == {"total": 1, "passed": 1, "failed": 0, "not_run": 0}


@needs_postgres
def test_archived_test_cases_and_deleted_requirements_are_skipped(team):
    pid = make_project(team)["id"]
    kept = make_requirement(team, pid, title="Kept")
    gone = make_requirement(team, pid, title="Deleted")
    failing = make_test_case(team, pid, title="Fails")
    link(team, failing["id"], kept["id"])
    run_with(team, failing["id"], ["failed"])
    assert overview(team.pm, pid)["requirements"]["failed"] == 1
    assert team.ba.delete(f"/api/requirements/{gone['id']}").status_code == 204
    assert team.qa.post(f"/api/test-cases/{failing['id']}/archive").status_code == 200
    # The archived test no longer counts, so the kept requirement is waiting again (ADR-003).
    assert overview(team.pm, pid) == {
        "requirements": {"total": 1, "waiting_for_tests": 1, "failed": 0, "verified": 0},
        "test_cases": {"total": 0, "passed": 0, "failed": 0, "not_run": 0},
        "active_sprint": None,
        "epics": [],
    }


@needs_postgres
def test_counts_ignore_other_projects(team):
    pid = make_project(team, name="Ours")["id"]
    other = make_project(team, name="Theirs")["id"]
    make_requirement(team, other)
    make_test_case(team, other)
    assert overview(team.pm, pid) == EMPTY


@needs_postgres
def test_shows_only_the_active_sprint(team):
    pid = make_project(team)["id"]
    planned = team.pm.post(f"/api/projects/{pid}/sprints", json={"name": "Planned"}).json()
    assert overview(team.pm, pid)["active_sprint"] is None
    active = team.pm.post(f"/api/projects/{pid}/sprints", json={"name": "Now"}).json()
    assert team.pm.post(f"/api/sprints/{active['id']}/start").status_code == 200
    assert overview(team.ba, pid)["active_sprint"] == {"id": active["id"], "name": "Now"}
    assert team.pm.post(f"/api/sprints/{active['id']}/close").status_code == 200
    assert overview(team.pm, pid)["active_sprint"] is None
    assert planned["state"] == "planned"


@needs_postgres
def test_archived_project_can_still_be_read(team):
    pid = make_project(team)["id"]
    make_requirement(team, pid)
    assert team.pm.post(f"/api/projects/{pid}/archive").status_code == 200
    assert overview(team.qa, pid)["requirements"]["total"] == 1


# --- Per epic (charts on the page) -------------------------------------------------------

def epic_counts(epic_id, waiting=0, failed=0, verified=0):
    return {"epic_id": epic_id, "total": waiting + failed + verified,
            "waiting_for_tests": waiting, "failed": failed, "verified": verified}


def requirement_with_result(team, pid, epic_id, result, title):
    """A requirement in the epic whose one linked test has this result (None: no test)."""
    requirement = make_requirement(team, pid, title=title, epic_id=epic_id)
    if result is not None:
        test_case = make_test_case(team, pid, title="Test of " + title)
        link(team, test_case["id"], requirement["id"])
        run_with(team, test_case["id"], [result])
    return requirement


@needs_postgres
def test_counts_requirements_per_epic_and_status(team):
    pid = make_project(team)["id"]
    checkout = make_epic(team, pid, title="Checkout")["id"]
    accounts = make_epic(team, pid, title="Accounts")["id"]
    requirement_with_result(team, pid, checkout, "passed", "Pay")
    requirement_with_result(team, pid, checkout, "failed", "Refund")
    requirement_with_result(team, pid, checkout, None, "Receipt")
    requirement_with_result(team, pid, accounts, "passed", "Log in")
    assert overview(team.qa, pid)["epics"] == [
        epic_counts(checkout, waiting=1, failed=1, verified=1), epic_counts(accounts, verified=1)]


@needs_postgres
def test_epic_counts_skip_deleted_requirements(team):
    pid = make_project(team)["id"]
    epic = make_epic(team, pid)["id"]
    kept = make_requirement(team, pid, title="Kept", epic_id=epic)
    gone = make_requirement(team, pid, title="Gone", epic_id=epic)
    assert team.ba.delete(f"/api/requirements/{gone['id']}").status_code == 204
    assert overview(team.pm, pid)["epics"] == [epic_counts(epic, waiting=1)]
    assert kept["epic_id"] == epic


@needs_postgres
def test_requirements_without_an_epic_are_left_out(team):
    pid = make_project(team)["id"]
    make_requirement(team, pid, title="No epic")
    result = overview(team.pm, pid)
    assert result["epics"] == []
    assert result["requirements"]["total"] == 1  # still counted in the project's totals


@needs_postgres
def test_archived_epics_keep_their_counts(team):
    pid = make_project(team)["id"]
    epic = make_epic(team, pid)["id"]
    make_requirement(team, pid, epic_id=epic)
    assert team.pm.post(f"/api/epics/{epic}/archive").status_code == 200
    assert overview(team.pm, pid)["epics"] == [epic_counts(epic, waiting=1)]


@needs_postgres
def test_other_projects_epics_never_appear(team):
    pid = make_project(team, name="Ours")["id"]
    other = make_project(team, name="Theirs")["id"]
    theirs = make_epic(team, other)["id"]
    make_requirement(team, other, epic_id=theirs)
    assert overview(team.pm, pid)["epics"] == []
    assert [e["epic_id"] for e in overview(team.pm, other)["epics"]] == [theirs]


@needs_postgres
def test_epics_without_requirements_are_absent(team):
    pid = make_project(team)["id"]
    empty = make_epic(team, pid, title="Empty")["id"]
    used = make_epic(team, pid, title="Used")["id"]
    make_requirement(team, pid, epic_id=used)
    assert [e["epic_id"] for e in overview(team.pm, pid)["epics"]] == [used]
    assert empty != used
