"""Derived status (course slide 6; docs/DECISIONS.md ADR-001 and ADR-003). Never stored.

Slide 6:
  "Any step of a test failed -> the test failed. All steps passed -> the test passed.
   All tests of a requirement passed -> requirement verified. Any test of a requirement
   failed -> requirement failed. Some tests have not run yet -> requirement waiting for tests."

Our answers (DECISIONS.md):
  - A test's status is the status of its latest run; no run yet -> not run.
  - A run with some steps not run and none failed -> not run.
  - Failed wins: a requirement with any failed test is failed, even if others have not run.
  - A requirement with no linked tests -> waiting for tests.
  - Archived test cases do not count towards a requirement (ADR-003).
  - Board (ADR-001, ADR-004): one column per requirement status. A planned or active
    sprint's board is live; a closed sprint's board shows the status at close.

The rules are written twice, side by side: as plain Python (the specification; the
unit tests check every rule against it) and as SQL expressions (what the API runs, so
lists and filters stay one query per page). Integration tests check that the SQL gives
the same answer as the Python for every example.
"""
from collections.abc import Iterable
from typing import Literal

from sqlalchemy import ColumnElement, Select, and_, case, func, select, true
from sqlalchemy.orm import aliased

from app.models import TestCase, TestCaseRequirement, TestRun, TestStepResult

TestStatus = Literal["passed", "failed", "not_run"]
RequirementStatus = Literal["verified", "failed", "waiting_for_tests"]

PASSED, FAILED, NOT_RUN = "passed", "failed", "not_run"
VERIFIED, WAITING = "verified", "waiting_for_tests"


# --- The rules (Python) -----------------------------------------------------------

def run_status(step_results: Iterable[str]) -> TestStatus:
    """Status of one run, from its step results."""
    results = list(step_results)
    if FAILED in results:
        return FAILED                      # any step failed -> the test failed
    if results and all(r == PASSED for r in results):
        return PASSED                      # all steps passed -> the test passed
    return NOT_RUN                         # some steps not run (or no steps)


def test_status(runs: Iterable[Iterable[str]]) -> TestStatus:
    """Status of a test case, from its runs in order (oldest first): the latest run counts."""
    latest = None
    for latest in runs:
        pass
    return NOT_RUN if latest is None else run_status(latest)


def requirement_status(test_statuses: Iterable[str]) -> RequirementStatus:
    """Status of a requirement, from the statuses of its linked, non-archived tests."""
    statuses = list(test_statuses)
    if FAILED in statuses:
        return FAILED                      # any test failed -> requirement failed
    if statuses and all(s == PASSED for s in statuses):
        return VERIFIED                    # all tests passed -> requirement verified
    return WAITING                         # some not run yet, or no tests linked


def board_status(sprint_state: str, live_status: str, status_at_close: str | None) -> str:
    """The board column of a requirement in a sprint."""
    return status_at_close if sprint_state == "closed" else live_status


def sprint_summary(board_statuses: Iterable[str]) -> dict[str, int]:
    """Counts per board column, shown next to the sprint's name (slide 4)."""
    statuses = list(board_statuses)
    return {
        "total": len(statuses),
        WAITING: statuses.count(WAITING),
        FAILED: statuses.count(FAILED),
        VERIFIED: statuses.count(VERIFIED),
    }


test_status.__test__ = False  # a rule, not a pytest test


# --- The same rules (SQL) ---------------------------------------------------------

def _rule(failed, passed, total, if_failed, if_all_passed, otherwise) -> ColumnElement:
    return case(
        (failed > 0, if_failed),
        (and_(total > 0, passed == total), if_all_passed),
        else_=otherwise,
    )


def run_status_sql(run_id) -> ColumnElement[str]:
    """Status of the run with this id (a column or a subquery)."""
    result = TestStepResult.result
    return (
        select(
            _rule(
                func.count().filter(result == FAILED),
                func.count().filter(result == PASSED),
                func.count(),
                FAILED, PASSED, NOT_RUN,
            )
        )
        .where(TestStepResult.test_run_id == run_id)
        .scalar_subquery()
    )


def latest_run_id_sql(test_case) -> ColumnElement[int]:
    return (
        select(func.max(TestRun.id))
        .where(TestRun.test_case_id == test_case.id)
        .correlate(test_case)
        .scalar_subquery()
    )


def test_status_sql(test_case=TestCase) -> ColumnElement[str]:
    """Status of a test case (its latest run; no run -> not run)."""
    return run_status_sql(latest_run_id_sql(test_case))


def requirements_with_status(requirement, status: str | None = None) -> Select:
    """Select requirements with their derived status and test counts, in one query.

    A LATERAL subquery lists each requirement's linked, non-archived test cases with
    their status (computed once per test case); the outer query counts them per
    requirement. Columns: the requirement, status, linked, passed, failed, not_run.
    """
    tc = aliased(TestCase)
    linked_tests = (
        select(test_status_sql(tc).label("status"))
        .select_from(TestCaseRequirement)
        .join(tc, tc.id == TestCaseRequirement.test_case_id)
        .where(TestCaseRequirement.requirement_id == requirement.id, tc.archived_at.is_(None))
        .lateral("linked_tests")
    )
    test = linked_tests.c.status
    counts = {
        "linked": func.count(test),
        "passed": func.count(test).filter(test == PASSED),
        "failed": func.count(test).filter(test == FAILED),
        "not_run": func.count(test).filter(test == NOT_RUN),
    }
    requirement_status = _rule(
        counts["failed"], counts["passed"], counts["linked"], FAILED, VERIFIED, WAITING
    )
    stmt = (
        select(
            requirement,
            requirement_status.label("status"),
            *(count.label(name) for name, count in counts.items()),
        )
        .outerjoin(linked_tests, true())
        .group_by(requirement.id)
    )
    if status is not None:
        stmt = stmt.having(requirement_status == status)
    return stmt


test_status_sql.__test__ = False


def board_status_sql(sprint_state, live_status, status_at_close) -> ColumnElement[str]:
    return case((sprint_state == "closed", status_at_close), else_=live_status)
