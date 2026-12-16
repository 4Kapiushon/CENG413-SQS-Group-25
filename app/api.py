"""Tracker API: projects, epics, requirements (phase 2), requirement status (phase 3).
Test cases and runs are in app/api_testcases.py.

Rules (docs/DECISIONS.md):
  - Queries are built with SQLAlchemy expressions; values are always bound
    parameters. No SQL is built from strings.
  - Every list takes ?limit= (default 50, max 200) and ?after= (keyset cursor:
    the last id of the previous page), ordered by id.
  - No hard deletes before login exists (ADR-002): projects and epics are
    archived; requirements have no delete.
  - Statuses are computed when read (app/status.py), one query per page.
"""
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import ColumnElement, Select, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import db
from app.models import (
    Epic,
    Project,
    Requirement,
    Sprint,
    SprintRequirement,
    TestCase,
    TestCaseRequirement,
)
from app.status import RequirementStatus, requirements_with_status
from app.schemas import (
    EpicCreate,
    EpicOut,
    EpicUpdate,
    Page,
    Priority,
    ProjectCreate,
    ProjectOut,
    ProjectUpdate,
    RequirementCreate,
    RequirementOut,
    RequirementUpdate,
)

DEFAULT_LIMIT = 50
MAX_LIMIT = 200

router = APIRouter(prefix="/api", tags=["tracker"])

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

@router.post("/projects", status_code=201, response_model=ProjectOut)
def create_project(body: ProjectCreate, session: SessionDep):
    project = Project(**body.model_dump())
    session.add(project)
    _commit(session, project)
    return project


@router.get("/projects", response_model=Page[ProjectOut])
def list_projects(
    session: SessionDep,
    limit: Limit = DEFAULT_LIMIT,
    after: After = None,
    include_archived: IncludeArchived = False,
):
    stmt = select(Project)
    if not include_archived:
        stmt = stmt.where(Project.archived_at.is_(None))
    return _page(session, stmt, Project, limit, after)


@router.get("/projects/{project_id}", response_model=ProjectOut)
def get_project(project_id: int, session: SessionDep):
    return _get_or_404(session, Project, project_id, "Project")


@router.patch("/projects/{project_id}", response_model=ProjectOut)
def update_project(project_id: int, body: ProjectUpdate, session: SessionDep):
    project = _get_or_404(session, Project, project_id, "Project")
    for field, value in body.model_dump(exclude_unset=True).items():
        setattr(project, field, value)
    _commit(session, project)
    return project


@router.post("/projects/{project_id}/archive", response_model=ProjectOut)
def archive_project(project_id: int, session: SessionDep):
    project = _get_or_404(session, Project, project_id, "Project")
    return _set_archived(session, project, True)


@router.post("/projects/{project_id}/unarchive", response_model=ProjectOut)
def unarchive_project(project_id: int, session: SessionDep):
    project = _get_or_404(session, Project, project_id, "Project")
    return _set_archived(session, project, False)


# --- Epics --------------------------------------------------------------------

@router.post("/projects/{project_id}/epics", status_code=201, response_model=EpicOut)
def create_epic(project_id: int, body: EpicCreate, session: SessionDep):
    _active_project(session, project_id)
    epic = Epic(project_id=project_id, **body.model_dump())
    session.add(epic)
    _commit(session, epic)
    return epic


@router.get("/projects/{project_id}/epics", response_model=Page[EpicOut])
def list_epics(
    project_id: int,
    session: SessionDep,
    limit: Limit = DEFAULT_LIMIT,
    after: After = None,
    include_archived: IncludeArchived = False,
    priority: Annotated[Priority | None, Query(description="Only this priority.")] = None,
):
    _get_or_404(session, Project, project_id, "Project")
    stmt = select(Epic).where(Epic.project_id == project_id)
    if not include_archived:
        stmt = stmt.where(Epic.archived_at.is_(None))
    if priority is not None:
        stmt = stmt.where(Epic.priority == priority)
    return _page(session, stmt, Epic, limit, after)


@router.get("/epics/{epic_id}", response_model=EpicOut)
def get_epic(epic_id: int, session: SessionDep):
    return _get_or_404(session, Epic, epic_id, "Epic")


@router.patch("/epics/{epic_id}", response_model=EpicOut)
def update_epic(epic_id: int, body: EpicUpdate, session: SessionDep):
    epic = _get_or_404(session, Epic, epic_id, "Epic")
    for field, value in body.model_dump(exclude_unset=True).items():
        setattr(epic, field, value)
    _commit(session, epic)
    return epic


@router.post("/epics/{epic_id}/archive", response_model=EpicOut)
def archive_epic(epic_id: int, session: SessionDep):
    epic = _get_or_404(session, Epic, epic_id, "Epic")
    return _set_archived(session, epic, True)


@router.post("/epics/{epic_id}/unarchive", response_model=EpicOut)
def unarchive_epic(epic_id: int, session: SessionDep):
    epic = _get_or_404(session, Epic, epic_id, "Epic")
    return _set_archived(session, epic, False)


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

    return requirements_with_status(Requirement, status).add_columns(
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
def create_requirement(project_id: int, body: RequirementCreate, session: SessionDep):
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
    session: SessionDep,
    limit: Limit = DEFAULT_LIMIT,
    after: After = None,
    epic_id: Annotated[int | None, Query(gt=0, description="Only this epic's requirements.")] = None,
    status: Annotated[
        RequirementStatus | None, Query(description="Only requirements with this derived status.")
    ] = None,
    sprint_id: Annotated[int | None, Query(gt=0, description="Only requirements in this sprint.")] = None,
):
    _get_or_404(session, Project, project_id, "Project")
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
def get_requirement(requirement_id: int, session: SessionDep):
    return _requirement_by_id(session, requirement_id)


@router.patch("/requirements/{requirement_id}", response_model=RequirementOut)
def update_requirement(requirement_id: int, body: RequirementUpdate, session: SessionDep):
    requirement = _get_or_404(session, Requirement, requirement_id, "Requirement")
    changes = body.model_dump(exclude_unset=True)
    if changes.get("epic_id") is not None:
        _check_epic(session, requirement.project_id, changes["epic_id"])
    for field, value in changes.items():
        setattr(requirement, field, value)
    _commit(session, requirement)
    return _requirement_by_id(session, requirement.id)


@router.get("/test-cases/{test_case_id}/requirements", response_model=Page[RequirementOut])
def list_linked_requirements(
    test_case_id: int, session: SessionDep, limit: Limit = DEFAULT_LIMIT, after: After = None
):
    """The requirements a test case covers, with their derived status."""
    _get_or_404(session, TestCase, test_case_id, "Test case")
    linked = select(TestCaseRequirement.requirement_id).where(
        TestCaseRequirement.test_case_id == test_case_id
    )
    stmt = requirement_query().where(Requirement.id.in_(linked))
    return _page_rows(session, stmt, Requirement.id, limit, after, requirement_out)
