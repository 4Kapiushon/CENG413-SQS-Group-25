"""Tracker API: projects, epics, requirements (phase 2), requirement status (phase 3).
Test cases and runs are in app/api_testcases.py.

Rules (docs/DECISIONS.md):
  - Queries are built with SQLAlchemy expressions; values are always bound
    parameters. No SQL is built from strings.
  - Every list takes ?limit= (default 50, max 200) and ?after= (keyset cursor:
    the last id of the previous page), ordered by id.
  - Archive instead of delete (ADR-002): projects and epics are archived. A requirement
    can be deleted (soft: deleted_at), by its project's BA or PM only (ADR-005).
  - Statuses are computed when read (app/status.py), one query per page.
  - Every route needs a login (app/auth.py). Each endpoint checks the user's role in the
    item's project with auth.authorize(action): not a member -> 404, role not allowed -> 403.
"""
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import ColumnElement, Select, delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import auth, db
from app.auth import CurrentUser
from app.models import (
    Epic,
    Project,
    ProjectMember,
    Requirement,
    Sprint,
    SprintRequirement,
    TestCase,
    TestCaseRequirement,
)
from app.status import RequirementStatus, requirements_with_status, test_status_sql
from app.schemas import (
    EpicCreate,
    EpicOut,
    EpicUpdate,
    Page,
    Priority,
    ProjectOverview,
    ProjectCreate,
    ProjectOut,
    ProjectUpdate,
    RequirementCreate,
    RequirementOut,
    RequirementUpdate,
)

DEFAULT_LIMIT = 50
MAX_LIMIT = 200

router = APIRouter(prefix="/api", tags=["tracker"], dependencies=[Depends(auth.current_user)])

SessionDep = Annotated[Session, Depends(db.get_session)]
Limit = Annotated[int, Query(ge=1, le=MAX_LIMIT, description=f"Page size, max {MAX_LIMIT}.")]
After = Annotated[int | None, Query(ge=0, description="Last id of the previous page.")]
IncludeArchived = Annotated[bool, Query(description="Also list archived items.")]

# Constraint name -> (HTTP status, message) for integrity errors the client caused.
CONSTRAINT_ERRORS = {
    "uq_projects_name_lower": (409, "A project with this name already exists."),
    "fk_requirements_epic": (422, "The epic does not exist in this project."),
    "fk_test_case_requirements_requirement": (422, "The requirement does not exist in this project."),
    "pk_test_case_requirements": (409, "The test case is already linked to this requirement."),
    "uq_sprints_project_name_lower": (409, "A sprint with this name already exists in the project."),
    "uq_sprints_one_active_per_project": (409, "The project already has an active sprint; close it first."),
    "ck_sprints_dates": (422, "end_date must not be before start_date."),
    "fk_sprint_requirements_requirement": (422, "The requirement does not exist in this project."),
}


# --- Helpers ------------------------------------------------------------------

def _commit(session: Session, *objects) -> None:
    """Commit; turn known constraint violations into 409/422; reload server values."""
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        constraint = getattr(getattr(exc.orig, "diag", None), "constraint_name", None)
        if constraint in CONSTRAINT_ERRORS:
            status, message = CONSTRAINT_ERRORS[constraint]
            raise HTTPException(status, message) from None
        raise
    for obj in objects:
        session.refresh(obj)


def _get_or_404(session: Session, model, item_id: int, label: str):
    item = session.get(model, item_id)
    if item is None:
        raise HTTPException(404, f"{label} not found.")
    return item


def _allowed(session: Session, user, model, item_id: int, label: str, action: str):
    """Load an item and check the user's role in its project (404 / 403, app/auth.py)."""
    item = _get_or_404(session, model, item_id, label)
    project_id = item.id if model is Project else item.project_id
    auth.authorize(session, user, project_id, action, label)
    return item


def _live_requirement(session: Session, user, requirement_id: int, action: str) -> Requirement:
    """A requirement that is not deleted (deleted ones answer 404, ADR-005)."""
    requirement = _allowed(session, user, Requirement, requirement_id, "Requirement", action)
    if requirement.deleted_at is not None:
        raise HTTPException(404, "Requirement not found.")
    return requirement


def _active_project(session: Session, project_id: int) -> Project:
    project = _get_or_404(session, Project, project_id, "Project")
    if project.archived_at is not None:
        raise HTTPException(409, "The project is archived; unarchive it first.")
    return project


def _check_epic(session: Session, project_id: int, epic_id: int) -> None:
    epic = session.get(Epic, epic_id)
    if epic is None or epic.project_id != project_id:
        raise HTTPException(422, "The epic does not exist in this project.")
    if epic.archived_at is not None:
        raise HTTPException(422, "The epic is archived.")


def _page(session: Session, stmt: Select, model, limit: int, after: int | None) -> dict:
    if after is not None:
        stmt = stmt.where(model.id > after)
    rows = session.scalars(stmt.order_by(model.id).limit(limit + 1)).all()
    has_more = len(rows) > limit
    rows = rows[:limit]
    return {"items": rows, "next_after": rows[-1].id if has_more else None}


def _page_rows(
    session: Session,
    stmt: Select,
    id_column: ColumnElement[int],
    limit: int,
    after: int | None,
    convert,
    newest_first: bool = False,
) -> dict:
    """Keyset page over rows that carry computed columns; convert() makes each item a dict."""
    if after is not None:
        stmt = stmt.where(id_column < after if newest_first else id_column > after)
    order = id_column.desc() if newest_first else id_column
    rows = session.execute(stmt.order_by(order).limit(limit + 1)).all()
    has_more = len(rows) > limit
    items = [convert(row) for row in rows[:limit]]
    return {"items": items, "next_after": items[-1]["id"] if has_more else None}


def columns_of(item) -> dict:
    """The table columns of an ORM object, as a dict."""
    return {column.key: getattr(item, column.key) for column in item.__table__.columns}


def _set_archived(session: Session, item, archived: bool):
    if archived and item.archived_at is None:
        item.archived_at = func.now()
    elif not archived:
        item.archived_at = None
    _commit(session, item)
    return item


# --- Projects -----------------------------------------------------------------

def _project_out(project: Project, role: str) -> dict:
    return {**columns_of(project), "my_role": role}


@router.post("/projects", status_code=201, response_model=ProjectOut)
def create_project(body: ProjectCreate, user: CurrentUser, session: SessionDep):
    """Any logged-in user can create a project and becomes its PM (slide 3)."""
    project = Project(**body.model_dump())
    session.add(project)
    try:
        session.flush()
    except IntegrityError:
        session.rollback()
        raise HTTPException(*CONSTRAINT_ERRORS["uq_projects_name_lower"]) from None
    session.add(ProjectMember(project_id=project.id, user_id=user.id, role="pm"))
    _commit(session, project)
    return _project_out(project, "pm")


@router.get("/projects", response_model=Page[ProjectOut])
def list_projects(
    user: CurrentUser,
    session: SessionDep,
    limit: Limit = DEFAULT_LIMIT,
    after: After = None,
    include_archived: IncludeArchived = False,
):
    """The projects you are a member of, with your role in each."""
    stmt = (
        select(Project, ProjectMember.role)
        .join(ProjectMember, ProjectMember.project_id == Project.id)
        .where(ProjectMember.user_id == user.id)
    )
    if not include_archived:
        stmt = stmt.where(Project.archived_at.is_(None))
    return _page_rows(
        session, stmt, Project.id, limit, after, lambda row: _project_out(row.Project, row.role)
    )


@router.get("/projects/{project_id}", response_model=ProjectOut)
def get_project(project_id: int, user: CurrentUser, session: SessionDep):
    project = _get_or_404(session, Project, project_id, "Project")
    return _project_out(project, auth.authorize(session, user, project_id, "read"))


@router.patch("/projects/{project_id}", response_model=ProjectOut)
def update_project(project_id: int, body: ProjectUpdate, user: CurrentUser, session: SessionDep):
    project = _allowed(session, user, Project, project_id, "Project", "project.edit")
    for field, value in body.model_dump(exclude_unset=True).items():
        setattr(project, field, value)
    _commit(session, project)
    return _project_out(project, "pm")


@router.post("/projects/{project_id}/archive", response_model=ProjectOut)
def archive_project(project_id: int, user: CurrentUser, session: SessionDep):
    project = _allowed(session, user, Project, project_id, "Project", "project.edit")
    return _project_out(_set_archived(session, project, True), "pm")


@router.post("/projects/{project_id}/unarchive", response_model=ProjectOut)
def unarchive_project(project_id: int, user: CurrentUser, session: SessionDep):
    project = _allowed(session, user, Project, project_id, "Project", "project.edit")
    return _project_out(_set_archived(session, project, False), "pm")


# --- Epics --------------------------------------------------------------------

@router.post("/projects/{project_id}/epics", status_code=201, response_model=EpicOut)
def create_epic(project_id: int, body: EpicCreate, user: CurrentUser, session: SessionDep):
    _allowed(session, user, Project, project_id, "Project", "epic.write")
    _active_project(session, project_id)
    epic = Epic(project_id=project_id, **body.model_dump())
    session.add(epic)
    _commit(session, epic)
    return epic


@router.get("/projects/{project_id}/epics", response_model=Page[EpicOut])
def list_epics(
    project_id: int,
    user: CurrentUser,
    session: SessionDep,
    limit: Limit = DEFAULT_LIMIT,
    after: After = None,
    include_archived: IncludeArchived = False,
    priority: Annotated[Priority | None, Query(description="Only this priority.")] = None,
):
    _allowed(session, user, Project, project_id, "Project", "read")
    stmt = select(Epic).where(Epic.project_id == project_id)
    if not include_archived:
        stmt = stmt.where(Epic.archived_at.is_(None))
    if priority is not None:
        stmt = stmt.where(Epic.priority == priority)
    return _page(session, stmt, Epic, limit, after)


@router.get("/epics/{epic_id}", response_model=EpicOut)
def get_epic(epic_id: int, user: CurrentUser, session: SessionDep):
    return _allowed(session, user, Epic, epic_id, "Epic", "read")


@router.patch("/epics/{epic_id}", response_model=EpicOut)
def update_epic(epic_id: int, body: EpicUpdate, user: CurrentUser, session: SessionDep):
    epic = _allowed(session, user, Epic, epic_id, "Epic", "epic.write")
    for field, value in body.model_dump(exclude_unset=True).items():
        setattr(epic, field, value)
    _commit(session, epic)
    return epic


@router.post("/epics/{epic_id}/archive", response_model=EpicOut)
def archive_epic(epic_id: int, user: CurrentUser, session: SessionDep):
    epic = _allowed(session, user, Epic, epic_id, "Epic", "epic.write")
    return _set_archived(session, epic, True)


@router.post("/epics/{epic_id}/unarchive", response_model=EpicOut)
def unarchive_epic(epic_id: int, user: CurrentUser, session: SessionDep):
    epic = _allowed(session, user, Epic, epic_id, "Epic", "epic.write")
    return _set_archived(session, epic, False)


@router.get("/projects/{project_id}/overview", response_model=ProjectOverview)
def project_overview(project_id: int, user: CurrentUser, session: SessionDep):
    """Counts for the page's overview tiles and charts, whatever the page's list filters:
    requirements (deleted ones skipped) and test cases (archived ones skipped) per derived
    status, the active sprint, and requirements per status for each epic that has any.
    Read-only; any member may read it."""
    _allowed(session, user, Project, project_id, "Project", "read")
    requirements = (
        requirements_with_status(Requirement)
        .where(Requirement.project_id == project_id, Requirement.deleted_at.is_(None))
        .subquery()
    )
    test_cases = (
        select(test_status_sql(TestCase).label("status"))
        .where(TestCase.project_id == project_id, TestCase.archived_at.is_(None))
        .subquery()
    )

    def counts(subquery, statuses) -> dict:
        rows = session.execute(
            select(subquery.c.status, func.count()).group_by(subquery.c.status)
        ).all()
        found = {status: count for status, count in rows}
        return {"total": sum(found.values()), **{status: found.get(status, 0) for status in statuses}}

    epics: dict[int, dict] = {}
    for epic_id, status, count in session.execute(
        select(requirements.c.epic_id, requirements.c.status, func.count())
        .where(requirements.c.epic_id.is_not(None))
        .group_by(requirements.c.epic_id, requirements.c.status)
        .order_by(requirements.c.epic_id)
    ):
        epic = epics.setdefault(epic_id, {
            "epic_id": epic_id, "total": 0, "waiting_for_tests": 0, "failed": 0, "verified": 0})
        epic[status] = count
        epic["total"] += count

    sprint = session.execute(
        select(Sprint.id, Sprint.name).where(Sprint.project_id == project_id, Sprint.state == "active")
    ).first()
    return {
        "requirements": counts(requirements, ("waiting_for_tests", "failed", "verified")),
        "test_cases": counts(test_cases, ("passed", "failed", "not_run")),
        "active_sprint": None if sprint is None else {"id": sprint.id, "name": sprint.name},
        "epics": list(epics.values()),
    }


# --- Requirements -------------------------------------------------------------

def requirement_query(status: str | None = None) -> Select:
    """Requirements with their derived status, test counts and open sprint (one query)."""

    def open_sprint(column):
        # A requirement is in at most one planned or active sprint (ADR-004).
        return (
            select(column)
            .join(SprintRequirement, SprintRequirement.sprint_id == Sprint.id)
            .where(SprintRequirement.requirement_id == Requirement.id, Sprint.state != "closed")
            .order_by(Sprint.id)
            .limit(1)
            .correlate(Requirement)
            .scalar_subquery()
        )

    return requirements_with_status(Requirement, status).where(Requirement.deleted_at.is_(None)).add_columns(
        open_sprint(Sprint.id).label("sprint_id"),
        open_sprint(Sprint.name).label("sprint_name"),
        open_sprint(Sprint.state).label("sprint_state"),
    )


def requirement_out(row) -> dict:
    return {
        **columns_of(row.Requirement),
        "status": row.status,
        "tests": {name: row._mapping[name] for name in ("linked", "passed", "failed", "not_run")},
        "sprint": None if row.sprint_id is None else {
            "id": row.sprint_id, "name": row.sprint_name, "state": row.sprint_state,
        },
    }


def _requirement_by_id(session: Session, requirement_id: int) -> dict:
    row = session.execute(requirement_query().where(Requirement.id == requirement_id)).first()
    if row is None:
        raise HTTPException(404, "Requirement not found.")
    return requirement_out(row)


@router.post(
    "/projects/{project_id}/requirements", status_code=201, response_model=RequirementOut
)
def create_requirement(project_id: int, body: RequirementCreate, user: CurrentUser, session: SessionDep):
    _allowed(session, user, Project, project_id, "Project", "requirement.write")
    _active_project(session, project_id)
    if body.epic_id is not None:
        _check_epic(session, project_id, body.epic_id)
    requirement = Requirement(project_id=project_id, **body.model_dump())
    session.add(requirement)
    _commit(session, requirement)
    return _requirement_by_id(session, requirement.id)


@router.get("/projects/{project_id}/requirements", response_model=Page[RequirementOut])
def list_requirements(
    project_id: int,
    user: CurrentUser,
    session: SessionDep,
    limit: Limit = DEFAULT_LIMIT,
    after: After = None,
    epic_id: Annotated[int | None, Query(gt=0, description="Only this epic's requirements.")] = None,
    status: Annotated[
        RequirementStatus | None, Query(description="Only requirements with this derived status.")
    ] = None,
    sprint_id: Annotated[int | None, Query(gt=0, description="Only requirements in this sprint.")] = None,
):
    _allowed(session, user, Project, project_id, "Project", "read")
    stmt = requirement_query(status).where(Requirement.project_id == project_id)
    if epic_id is not None:
        stmt = stmt.where(Requirement.epic_id == epic_id)
    if sprint_id is not None:
        stmt = stmt.where(
            Requirement.id.in_(
                select(SprintRequirement.requirement_id).where(SprintRequirement.sprint_id == sprint_id)
            )
        )
    return _page_rows(session, stmt, Requirement.id, limit, after, requirement_out)


@router.get("/requirements/{requirement_id}", response_model=RequirementOut)
def get_requirement(requirement_id: int, user: CurrentUser, session: SessionDep):
    _live_requirement(session, user, requirement_id, "read")
    return _requirement_by_id(session, requirement_id)


@router.patch("/requirements/{requirement_id}", response_model=RequirementOut)
def update_requirement(requirement_id: int, body: RequirementUpdate, user: CurrentUser, session: SessionDep):
    requirement = _live_requirement(session, user, requirement_id, "requirement.write")
    changes = body.model_dump(exclude_unset=True)
    if changes.get("epic_id") is not None:
        _check_epic(session, requirement.project_id, changes["epic_id"])
    for field, value in changes.items():
        setattr(requirement, field, value)
    _commit(session, requirement)
    return _requirement_by_id(session, requirement.id)


@router.delete("/requirements/{requirement_id}", status_code=204)
def delete_requirement(requirement_id: int, user: CurrentUser, session: SessionDep):
    """Delete a requirement (BA or PM; a QA analyst gets 403, slide 7). Soft delete
    (ADR-005): it disappears from lists, status and links, leaves its open sprint, and
    stays on closed sprints' boards, which are history."""
    requirement = _live_requirement(session, user, requirement_id, "requirement.delete")
    # Same lock order as adding to a sprint (sprint rows, then the requirement row),
    # so a delete cannot interleave with an add or a sprint close.
    open_sprints = select(SprintRequirement.sprint_id).where(
        SprintRequirement.requirement_id == requirement_id
    )
    locked = session.scalars(
        select(Sprint.id)
        .where(Sprint.id.in_(open_sprints), Sprint.state != "closed")
        .order_by(Sprint.id)
        .with_for_update()
    ).all()
    session.execute(select(Requirement.id).where(Requirement.id == requirement_id).with_for_update())
    if locked:
        session.execute(
            delete(SprintRequirement).where(
                SprintRequirement.requirement_id == requirement_id,
                SprintRequirement.sprint_id.in_(locked),
            )
        )
    requirement.deleted_at = func.now()
    _commit(session)
    return Response(status_code=204)


@router.get("/test-cases/{test_case_id}/requirements", response_model=Page[RequirementOut])
def list_linked_requirements(
    test_case_id: int, user: CurrentUser, session: SessionDep,
    limit: Limit = DEFAULT_LIMIT, after: After = None,
):
    """The requirements a test case covers, with their derived status."""
    _allowed(session, user, TestCase, test_case_id, "Test case", "read")
    linked = select(TestCaseRequirement.requirement_id).where(
        TestCaseRequirement.test_case_id == test_case_id
    )
    stmt = requirement_query().where(Requirement.id.in_(linked))
    return _page_rows(session, stmt, Requirement.id, limit, after, requirement_out)
