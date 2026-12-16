"""Tracker API (phase 4): sprints, the requirements in them, and the live board.

Same rules as app/api.py: SQLAlchemy expressions only (bound parameters), lists paged,
statuses computed when read. The board's columns are the requirement statuses (ADR-001):
a planned or active sprint's board is live, a closed sprint's board shows the status each
requirement had when it closed (ADR-004).

Sprint states: planned -> active -> closed; close from planned cancels; no reopen.
Every change to a sprint locks its row (SELECT ... FOR UPDATE), so a close cannot
interleave with an add, and the database allows one active sprint per project.

Every route needs a login; sprints are the PM's (slide 3), every member can read them
and the board (app/auth.py ACTIONS). A deleted requirement leaves its open sprint; a
closed sprint's board keeps it, marked deleted (ADR-005).
"""
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import Select, case, func, select, update

from app import auth
from app.auth import CurrentUser
from app.api import (
    DEFAULT_LIMIT,
    After,
    Limit,
    SessionDep,
    _active_project,
    _allowed,
    _commit,
    _page,
    columns_of,
)
from app.models import (
    MAX_SPRINT_REQUIREMENTS,
    Epic,
    Project,
    Requirement,
    Sprint,
    SprintRequirement,
)
from app.schemas import Board, Page, RequirementLink, SprintCreate, SprintOut, SprintState, SprintUpdate
from app.status import FAILED, VERIFIED, WAITING, board_status, board_status_sql, requirements_with_status

router = APIRouter(
    prefix="/api", tags=["sprints and board"], dependencies=[Depends(auth.current_user)]
)

COLUMNS = (WAITING, FAILED, VERIFIED)
PRIORITY_RANK = case(
    (Epic.priority == "critical", 0),
    (Epic.priority == "high", 1),
    (Epic.priority == "medium", 2),
    (Epic.priority == "low", 3),
)


# --- Queries --------------------------------------------------------------------

def _summaries(session, sprint_ids: list[int]) -> dict[int, dict]:
    """Requirements per board column for each sprint (one query for a whole page)."""
    summaries = {sid: {"total": 0, **{column: 0 for column in COLUMNS}} for sid in sprint_ids}
    if not sprint_ids:
        return summaries
    in_these_sprints = select(SprintRequirement.requirement_id).where(
        SprintRequirement.sprint_id.in_(sprint_ids)
    )
    live = requirements_with_status(Requirement).where(Requirement.id.in_(in_these_sprints)).subquery()
    column = board_status_sql(Sprint.state, live.c.status, SprintRequirement.status_at_close)
    rows = session.execute(
        select(SprintRequirement.sprint_id, column.label("column"), func.count())
        .join(Sprint, Sprint.id == SprintRequirement.sprint_id)
        .join(live, live.c.id == SprintRequirement.requirement_id)
        .where(SprintRequirement.sprint_id.in_(sprint_ids))
        .group_by(SprintRequirement.sprint_id, column)
    ).all()
    for sprint_id, column_name, count in rows:
        summaries[sprint_id][column_name] = count
        summaries[sprint_id]["total"] += count
    return summaries


def _sprint_out(session, sprint: Sprint, summary: dict | None = None) -> dict:
    if summary is None:
        summary = _summaries(session, [sprint.id])[sprint.id]
    return {**columns_of(sprint), "summary": summary}


def _board_query(sprint_id: int) -> Select:
    """The sprint's requirements with live status, status at close and epic (one query).

    The extra values are correlated scalar subqueries (each an index lookup) rather than
    joins: the status select already joins requirements to its LATERAL subquery.
    """

    def epic(column):
        return (
            select(column).where(Epic.id == Requirement.epic_id).correlate(Requirement).scalar_subquery()
        )

    status_at_close = (
        select(SprintRequirement.status_at_close)
        .where(SprintRequirement.sprint_id == sprint_id, SprintRequirement.requirement_id == Requirement.id)
        .correlate(Requirement)
        .scalar_subquery()
    )
    in_sprint = select(SprintRequirement.requirement_id).where(SprintRequirement.sprint_id == sprint_id)
    priority_rank = epic(PRIORITY_RANK)
    return (
        requirements_with_status(Requirement)
        .where(Requirement.id.in_(in_sprint))
        .add_columns(
            epic(Epic.title).label("epic_title"),
            epic(Epic.priority).label("epic_priority"),
            status_at_close.label("status_at_close"),
        )
        .order_by(func.coalesce(priority_rank, 4), Requirement.id)
    )


def _locked_sprint(session, sprint_id: int) -> Sprint:
    sprint = session.execute(
        select(Sprint).where(Sprint.id == sprint_id).with_for_update()
    ).scalar_one_or_none()
    if sprint is None:
        raise HTTPException(404, "Sprint not found.")
    return sprint


def _open(sprint: Sprint) -> None:
    if sprint.state == "closed":
        raise HTTPException(409, "The sprint is closed; it can no longer change.")


# --- Sprints --------------------------------------------------------------------

@router.post("/projects/{project_id}/sprints", status_code=201, response_model=SprintOut)
def create_sprint(project_id: int, body: SprintCreate, user: CurrentUser, session: SessionDep):
    _allowed(session, user, Project, project_id, "Project", "sprint.write")
    _active_project(session, project_id)
    sprint = Sprint(project_id=project_id, **body.model_dump())
    session.add(sprint)
    _commit(session, sprint)
    return _sprint_out(session, sprint)


@router.get("/projects/{project_id}/sprints", response_model=Page[SprintOut])
def list_sprints(
    project_id: int,
    user: CurrentUser,
    session: SessionDep,
    limit: Limit = DEFAULT_LIMIT,
    after: After = None,
    state: Annotated[SprintState | None, Query(description="Only sprints in this state.")] = None,
):
    _allowed(session, user, Project, project_id, "Project", "read")
    stmt = select(Sprint).where(Sprint.project_id == project_id)
    if state is not None:
        stmt = stmt.where(Sprint.state == state)
    page = _page(session, stmt, Sprint, limit, after)
    summaries = _summaries(session, [sprint.id for sprint in page["items"]])
    page["items"] = [_sprint_out(session, s, summaries[s.id]) for s in page["items"]]
    return page


@router.get("/sprints/{sprint_id}", response_model=SprintOut)
def get_sprint(sprint_id: int, user: CurrentUser, session: SessionDep):
    return _sprint_out(session, _allowed(session, user, Sprint, sprint_id, "Sprint", "read"))


@router.patch("/sprints/{sprint_id}", response_model=SprintOut)
def update_sprint(sprint_id: int, body: SprintUpdate, user: CurrentUser, session: SessionDep):
    _allowed(session, user, Sprint, sprint_id, "Sprint", "sprint.write")
    sprint = _locked_sprint(session, sprint_id)
    _open(sprint)
    for field, value in body.model_dump(exclude_unset=True).items():
        setattr(sprint, field, value)
    _commit(session, sprint)
    return _sprint_out(session, sprint)


@router.post("/sprints/{sprint_id}/start", response_model=SprintOut)
def start_sprint(sprint_id: int, user: CurrentUser, session: SessionDep):
    """planned -> active. The database allows one active sprint per project."""
    _allowed(session, user, Sprint, sprint_id, "Sprint", "sprint.write")
    sprint = _locked_sprint(session, sprint_id)
    if sprint.state != "planned":
        raise HTTPException(409, "Only a planned sprint can start.")
    _active_project(session, sprint.project_id)
    sprint.state = "active"
    sprint.started_at = func.now()
    _commit(session, sprint)
    return _sprint_out(session, sprint)


@router.post("/sprints/{sprint_id}/close", response_model=SprintOut)
def close_sprint(sprint_id: int, user: CurrentUser, session: SessionDep):
    """planned or active -> closed, in one transaction: each requirement's status is
    kept as status_at_close, so the closed board no longer changes. No reopen."""
    _allowed(session, user, Sprint, sprint_id, "Sprint", "sprint.write")
    sprint = _locked_sprint(session, sprint_id)
    _open(sprint)
    rows = session.execute(_board_query(sprint_id)).all()
    if rows:
        session.execute(
            update(SprintRequirement),
            [
                {"sprint_id": sprint_id, "requirement_id": row.Requirement.id, "status_at_close": row.status}
                for row in rows
            ],
        )
    sprint.state = "closed"
    sprint.closed_at = func.now()
    _commit(session, sprint)
    return _sprint_out(session, sprint)


# --- Requirements in a sprint ---------------------------------------------------

@router.post("/sprints/{sprint_id}/requirements", status_code=204)
def add_requirement(sprint_id: int, body: RequirementLink, user: CurrentUser, session: SessionDep):
    """Put a requirement in the sprint. Adding it twice changes nothing.

    A requirement is in at most one planned or active sprint; the requirement row is
    locked while this is checked, so two simultaneous adds cannot both succeed.
    """
    _allowed(session, user, Sprint, sprint_id, "Sprint", "sprint.write")
    sprint = _locked_sprint(session, sprint_id)
    _open(sprint)
    _active_project(session, sprint.project_id)
    requirement = session.execute(
        select(Requirement).where(Requirement.id == body.requirement_id).with_for_update()
    ).scalar_one_or_none()
    if (
        requirement is None
        or requirement.project_id != sprint.project_id
        or requirement.deleted_at is not None
    ):
        raise HTTPException(422, "The requirement does not exist in this project.")
    if session.get(SprintRequirement, (sprint_id, requirement.id)) is not None:
        return Response(status_code=204)
    other = session.execute(
        select(Sprint.name)
        .join(SprintRequirement, SprintRequirement.sprint_id == Sprint.id)
        .where(SprintRequirement.requirement_id == requirement.id, Sprint.state != "closed")
    ).scalar()
    if other is not None:
        raise HTTPException(409, f"The requirement is already in the open sprint {other!r}.")
    size = session.scalar(
        select(func.count()).where(SprintRequirement.sprint_id == sprint_id)
    )
    if size >= MAX_SPRINT_REQUIREMENTS:
        raise HTTPException(409, f"A sprint holds at most {MAX_SPRINT_REQUIREMENTS} requirements.")
    session.add(
        SprintRequirement(project_id=sprint.project_id, sprint_id=sprint_id, requirement_id=requirement.id)
    )
    _commit(session)
    return Response(status_code=204)


@router.post("/sprints/{sprint_id}/requirements/{requirement_id}/remove", status_code=204)
def remove_requirement(sprint_id: int, requirement_id: int, user: CurrentUser, session: SessionDep):
    _allowed(session, user, Sprint, sprint_id, "Sprint", "sprint.write")
    sprint = _locked_sprint(session, sprint_id)
    _open(sprint)
    link = session.get(SprintRequirement, (sprint_id, requirement_id))
    if link is None:
        raise HTTPException(404, "The requirement is not in this sprint.")
    session.delete(link)
    _commit(session)
    return Response(status_code=204)


# --- Board ----------------------------------------------------------------------

@router.get("/sprints/{sprint_id}/board", response_model=Board)
def get_board(sprint_id: int, user: CurrentUser, session: SessionDep):
    """One column per requirement status. Live for a planned or active sprint (cards move
    when results change); as at close for a closed sprint. At most 200 cards."""
    sprint = _allowed(session, user, Sprint, sprint_id, "Sprint", "read")
    columns = {column: [] for column in COLUMNS}
    for row in session.execute(_board_query(sprint_id)).all():
        requirement = row.Requirement
        column = board_status(sprint.state, row.status, row.status_at_close)
        columns[column].append({
            "id": requirement.id,
            "title": requirement.title,
            "epic_id": requirement.epic_id,
            "epic_title": row.epic_title,
            "epic_priority": row.epic_priority,
            "status": column,
            "live_status": row.status,
            "tests": {name: row._mapping[name] for name in ("linked", "passed", "failed", "not_run")},
            "deleted": requirement.deleted_at is not None,
        })
    summary = {"total": sum(len(cards) for cards in columns.values()),
               **{column: len(cards) for column, cards in columns.items()}}
    return {"sprint": _sprint_out(session, sprint, summary), "columns": columns}
