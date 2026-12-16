"""Tracker API (phase 3): test cases, ordered steps, requirement links, runs, step results.

Same rules as app/api.py: SQLAlchemy expressions only (bound parameters), every list
paged with ?limit= and ?after=, statuses computed when read (app/status.py).

No hard deletes (ADR-002), with the narrow exceptions in ADR-003: PUT .../steps replaces
the ordered step list (removed steps are deleted; runs keep their own copy of the step
text), and a test case can be unlinked from a requirement. There is no DELETE verb.

Every route needs a login; test cases, links and runs are the QA analyst's (slide 3),
every member can read them (app/auth.py ACTIONS).
"""
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import Select, delete, func, select

from app import auth
from app.auth import CurrentUser
from app.api import (
    DEFAULT_LIMIT,
    After,
    IncludeArchived,
    Limit,
    SessionDep,
    _active_project,
    _allowed,
    _commit,
    _live_requirement,
    _page_rows,
    _set_archived,
    columns_of,
)
from app.models import (
    TITLE_MAX,
    Project,
    Requirement,
    TestCase,
    TestCaseRequirement,
    TestRun,
    TestStep,
    TestStepResult,
)
from app.schemas import (
    Page,
    RequirementLink,
    RunCreate,
    RunDetail,
    RunOut,
    StepResultUpdate,
    StepsReplace,
    TestCaseCreate,
    TestCaseDetail,
    TestCaseOut,
    TestCaseUpdate,
)
from app.status import FAILED, NOT_RUN, PASSED, TestStatus, run_status_sql, test_status_sql

router = APIRouter(
    prefix="/api", tags=["test cases and runs"], dependencies=[Depends(auth.current_user)]
)


# --- Queries --------------------------------------------------------------------

def _test_case_query() -> Select:
    """Test cases with their derived status, step count and last run time (one query)."""
    step_count = (
        select(func.count())
        .where(TestStep.test_case_id == TestCase.id)
        .correlate(TestCase)
        .scalar_subquery()
    )
    last_run_at = (
        select(func.max(TestRun.created_at))
        .where(TestRun.test_case_id == TestCase.id)
        .correlate(TestCase)
        .scalar_subquery()
    )
    return select(
        TestCase,
        test_status_sql(TestCase).label("status"),
        step_count.label("step_count"),
        last_run_at.label("last_run_at"),
    )


def _test_case_out(row) -> dict:
    return {
        **columns_of(row.TestCase),
        "status": row.status,
        "step_count": row.step_count,
        "last_run_at": row.last_run_at,
    }


def _test_case_detail(session, test_case_id: int) -> dict:
    row = session.execute(_test_case_query().where(TestCase.id == test_case_id)).first()
    if row is None:
        raise HTTPException(404, "Test case not found.")
    steps = session.scalars(
        select(TestStep).where(TestStep.test_case_id == test_case_id).order_by(TestStep.position)
    ).all()
    return {**_test_case_out(row), "steps": steps}


def _run_query() -> Select:
    """Runs with their derived status and result counts (one query)."""

    def count(result: str):
        return (
            select(func.count())
            .where(TestStepResult.test_run_id == TestRun.id, TestStepResult.result == result)
            .correlate(TestRun)
            .scalar_subquery()
            .label(result)
        )

    return select(
        TestRun,
        run_status_sql(TestRun.id).label("status"),
        count(PASSED),
        count(FAILED),
        count(NOT_RUN),
    )


def _run_out(row) -> dict:
    return {
        **columns_of(row.TestRun),
        "status": row.status,
        "passed": row.passed,
        "failed": row.failed,
        "not_run": row.not_run,
    }


def _latest_run_id(session, test_case_id: int) -> int | None:
    return session.scalar(
        select(func.max(TestRun.id)).where(TestRun.test_case_id == test_case_id)
    )


def _run_detail(session, run_id: int) -> dict:
    row = session.execute(_run_query().where(TestRun.id == run_id)).first()
    if row is None:
        raise HTTPException(404, "Run not found.")
    results = session.scalars(
        select(TestStepResult)
        .where(TestStepResult.test_run_id == run_id)
        .order_by(TestStepResult.position)
    ).all()
    return {
        **_run_out(row),
        "is_latest": _latest_run_id(session, row.TestRun.test_case_id) == run_id,
        "results": results,
    }


def _add_steps(session, test_case_id: int, steps) -> None:
    for position, step in enumerate(steps, start=1):
        session.add(
            TestStep(
                test_case_id=test_case_id,
                position=position,
                action=step.action,
                expected_result=step.expected_result,
            )
        )


# --- Test cases -----------------------------------------------------------------

@router.post("/projects/{project_id}/test-cases", status_code=201, response_model=TestCaseDetail)
def create_test_case(project_id: int, body: TestCaseCreate, user: CurrentUser, session: SessionDep):
    _allowed(session, user, Project, project_id, "Project", "test_case.write")
    _active_project(session, project_id)
    test_case = TestCase(project_id=project_id, title=body.title, description=body.description)
    session.add(test_case)
    session.flush()
    _add_steps(session, test_case.id, body.steps)
    _commit(session)
    return _test_case_detail(session, test_case.id)


@router.get("/projects/{project_id}/test-cases", response_model=Page[TestCaseOut])
def list_test_cases(
    project_id: int,
    user: CurrentUser,
    session: SessionDep,
    limit: Limit = DEFAULT_LIMIT,
    after: After = None,
    include_archived: IncludeArchived = False,
    status: Annotated[TestStatus | None, Query(description="Only this derived status.")] = None,
    requirement_id: Annotated[
        int | None, Query(gt=0, description="Only test cases linked to this requirement.")
    ] = None,
):
    _allowed(session, user, Project, project_id, "Project", "read")
    stmt = _test_case_query().where(TestCase.project_id == project_id)
    if not include_archived:
        stmt = stmt.where(TestCase.archived_at.is_(None))
    if status is not None:
        stmt = stmt.where(test_status_sql(TestCase) == status)
    if requirement_id is not None:
        stmt = stmt.where(
            TestCase.id.in_(
                select(TestCaseRequirement.test_case_id).where(
                    TestCaseRequirement.requirement_id == requirement_id
                )
            )
        )
    return _page_rows(session, stmt, TestCase.id, limit, after, _test_case_out)


@router.get("/test-cases/{test_case_id}", response_model=TestCaseDetail)
def get_test_case(test_case_id: int, user: CurrentUser, session: SessionDep):
    _allowed(session, user, TestCase, test_case_id, "Test case", "read")
    return _test_case_detail(session, test_case_id)


@router.patch("/test-cases/{test_case_id}", response_model=TestCaseDetail)
def update_test_case(test_case_id: int, body: TestCaseUpdate, user: CurrentUser, session: SessionDep):
    test_case = _allowed(session, user, TestCase, test_case_id, "Test case", "test_case.write")
    for field, value in body.model_dump(exclude_unset=True).items():
        setattr(test_case, field, value)
    _commit(session, test_case)
    return _test_case_detail(session, test_case_id)


@router.put("/test-cases/{test_case_id}/steps", response_model=TestCaseDetail)
def replace_steps(test_case_id: int, body: StepsReplace, user: CurrentUser, session: SessionDep):
    """Replace the ordered step list: add, edit, reorder and remove in one request.

    Runs already started keep their own copy of the step text, so history is unchanged.
    """
    test_case = _allowed(session, user, TestCase, test_case_id, "Test case", "test_case.write")
    session.execute(delete(TestStep).where(TestStep.test_case_id == test_case_id))
    _add_steps(session, test_case_id, body.steps)
    test_case.updated_at = func.now()
    _commit(session)
    return _test_case_detail(session, test_case_id)


@router.post("/test-cases/{test_case_id}/copy", status_code=201, response_model=TestCaseDetail)
def copy_test_case(test_case_id: int, user: CurrentUser, session: SessionDep):
    """A new test case with the same description and steps. Requirement links and runs
    are not copied (ADR-003), so a copy never changes a requirement's status."""
    source = _allowed(session, user, TestCase, test_case_id, "Test case", "test_case.write")
    _active_project(session, source.project_id)
    copy = TestCase(
        project_id=source.project_id,
        title=("Copy of " + source.title)[:TITLE_MAX],
        description=source.description,
        copied_from_id=source.id,
    )
    session.add(copy)
    session.flush()
    steps = session.scalars(
        select(TestStep).where(TestStep.test_case_id == source.id).order_by(TestStep.position)
    ).all()
    _add_steps(session, copy.id, steps)
    _commit(session)
    return _test_case_detail(session, copy.id)


@router.post("/test-cases/{test_case_id}/archive", response_model=TestCaseDetail)
def archive_test_case(test_case_id: int, user: CurrentUser, session: SessionDep):
    """Archived test cases no longer count towards their requirements' status (ADR-003)."""
    test_case = _allowed(session, user, TestCase, test_case_id, "Test case", "test_case.write")
    _set_archived(session, test_case, True)
    return _test_case_detail(session, test_case_id)


@router.post("/test-cases/{test_case_id}/unarchive", response_model=TestCaseDetail)
def unarchive_test_case(test_case_id: int, user: CurrentUser, session: SessionDep):
    test_case = _allowed(session, user, TestCase, test_case_id, "Test case", "test_case.write")
    _set_archived(session, test_case, False)
    return _test_case_detail(session, test_case_id)


# --- Links to requirements ------------------------------------------------------

@router.post("/test-cases/{test_case_id}/requirements", status_code=204)
def link_requirement(test_case_id: int, body: RequirementLink, user: CurrentUser, session: SessionDep):
    """Link a requirement in the same project. Linking twice is fine (no change)."""
    test_case = _allowed(session, user, TestCase, test_case_id, "Test case", "test_case.write")
    requirement = session.get(Requirement, body.requirement_id)
    if (
        requirement is None
        or requirement.project_id != test_case.project_id
        or requirement.deleted_at is not None
    ):
        raise HTTPException(422, "The requirement does not exist in this project.")
    if session.get(TestCaseRequirement, (test_case_id, body.requirement_id)) is None:
        session.add(
            TestCaseRequirement(
                project_id=test_case.project_id,
                test_case_id=test_case_id,
                requirement_id=body.requirement_id,
            )
        )
        _commit(session)
    return Response(status_code=204)


@router.post("/test-cases/{test_case_id}/requirements/{requirement_id}/unlink", status_code=204)
def unlink_requirement(test_case_id: int, requirement_id: int, user: CurrentUser, session: SessionDep):
    _allowed(session, user, TestCase, test_case_id, "Test case", "test_case.write")
    link = session.get(TestCaseRequirement, (test_case_id, requirement_id))
    if link is None:
        raise HTTPException(404, "The test case is not linked to this requirement.")
    session.delete(link)
    _commit(session)
    return Response(status_code=204)


@router.get("/requirements/{requirement_id}/test-cases", response_model=Page[TestCaseOut])
def list_linked_test_cases(
    requirement_id: int, user: CurrentUser, session: SessionDep,
    limit: Limit = DEFAULT_LIMIT, after: After = None,
):
    """"See linked tests": every linked test case with its status. Archived ones are
    listed (archived_at set) but do not count towards the requirement's status."""
    _live_requirement(session, user, requirement_id, "read")
    linked = select(TestCaseRequirement.test_case_id).where(
        TestCaseRequirement.requirement_id == requirement_id
    )
    stmt = _test_case_query().where(TestCase.id.in_(linked))
    return _page_rows(session, stmt, TestCase.id, limit, after, _test_case_out)


# --- Runs and step results ------------------------------------------------------

@router.post("/test-cases/{test_case_id}/runs", status_code=201, response_model=RunDetail)
def start_run(test_case_id: int, body: RunCreate, user: CurrentUser, session: SessionDep):
    """Start a run: copies the current steps, every result starts as not_run."""
    test_case = _allowed(session, user, TestCase, test_case_id, "Test case", "run.write")
    if test_case.archived_at is not None:
        raise HTTPException(409, "The test case is archived; unarchive it first.")
    _active_project(session, test_case.project_id)
    steps = session.scalars(
        select(TestStep).where(TestStep.test_case_id == test_case_id).order_by(TestStep.position)
    ).all()
    if not steps:
        raise HTTPException(422, "The test case has no steps; add steps before running it.")
    run = TestRun(
        project_id=test_case.project_id,
        test_case_id=test_case_id,
        tester_name=body.tester_name,
        note=body.note,
    )
    session.add(run)
    session.flush()
    for step in steps:
        session.add(
            TestStepResult(
                test_run_id=run.id,
                position=step.position,
                action=step.action,
                expected_result=step.expected_result,
            )
        )
    _commit(session)
    return _run_detail(session, run.id)


@router.get("/test-cases/{test_case_id}/runs", response_model=Page[RunOut])
def list_runs(
    test_case_id: int, user: CurrentUser, session: SessionDep,
    limit: Limit = DEFAULT_LIMIT, after: After = None,
):
    """Run history, newest first. ?after= is the last id of the previous page."""
    _allowed(session, user, TestCase, test_case_id, "Test case", "read")
    stmt = _run_query().where(TestRun.test_case_id == test_case_id)
    return _page_rows(session, stmt, TestRun.id, limit, after, _run_out, newest_first=True)


@router.get("/runs/{run_id}", response_model=RunDetail)
def get_run(run_id: int, user: CurrentUser, session: SessionDep):
    _allowed(session, user, TestRun, run_id, "Run", "read")
    return _run_detail(session, run_id)


@router.patch("/runs/{run_id}/steps/{position}", response_model=RunDetail)
def set_step_result(
    run_id: int, position: int, body: StepResultUpdate, user: CurrentUser, session: SessionDep
):
    """Record a step's result. Only the latest run of a test case takes results (ADR-003);
    older runs are history. The test's and requirements' statuses change at once,
    because they are computed when read."""
    run = _allowed(session, user, TestRun, run_id, "Run", "run.write")
    if _latest_run_id(session, run.test_case_id) != run_id:
        raise HTTPException(
            409, "Only the latest run takes results; start a new run to test again."
        )
    result = session.scalar(
        select(TestStepResult).where(
            TestStepResult.test_run_id == run_id, TestStepResult.position == position
        )
    )
    if result is None:
        raise HTTPException(404, "This run has no step at that position.")
    for field, value in body.model_dump(exclude_unset=True).items():
        setattr(result, field, value)
    _commit(session, result)
    return _run_detail(session, run_id)
