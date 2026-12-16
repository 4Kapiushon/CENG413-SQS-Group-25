"""Login and project members (phase 5a, docs/DECISIONS.md ADR-005).

/api/auth/register and /api/auth/login need no session (they create one); they are
protected by the Origin check, the registration code and the rate limit. Everything
else needs a session (app/auth.py current_user).

Registration needs REGISTRATION_CODE, a secret set in VibeHub's environment settings;
without it registration is closed. Passwords, codes and tokens are never logged.
"""
import hmac
import os
import re
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app import auth
from app.api import DEFAULT_LIMIT, After, Limit, SessionDep, _page_rows
from app.auth import CurrentUser
from app.models import DISPLAY_NAME_MAX, Project, ProjectMember, User
from app.schemas import LoginRequest, MeOut, MemberAdd, MemberOut, MemberUpdate, Page, RegisterRequest

router = APIRouter(prefix="/api/auth", tags=["login"])
members = APIRouter(prefix="/api", tags=["members"], dependencies=[Depends(auth.current_user)])

USERNAME = re.compile(r"[a-z0-9][a-z0-9._-]{2,39}")


def _me(user: User, csrf_token: str) -> dict:
    return {"id": user.id, "username": user.username, "display_name": user.display_name,
            "csrf_token": csrf_token}


def _login(session, user: User, response: Response) -> dict:
    auth.remove_expired(session)
    auth.claim_unowned_projects(session, user)
    csrf = auth.start_session(session, user, response)
    session.commit()
    return _me(user, csrf)


@router.post("/register", status_code=201, response_model=MeOut)
def register(body: RegisterRequest, request: Request, response: Response, session: SessionDep):
    """Create an account and log in. Needs the team's registration code."""
    auth.check_origin(request)
    code = os.environ.get("REGISTRATION_CODE", "")
    if not code:
        raise HTTPException(403, "Registration is closed.")
    if auth.too_many_failures(session, "register", auth.MAX_REGISTER_FAILURES):
        raise HTTPException(429, "Too many wrong registration codes; try again in 15 minutes.")
    if not hmac.compare_digest(body.registration_code.encode("utf-8"), code.encode("utf-8")):
        auth.record_failure(session, "register")
        raise HTTPException(403, "Wrong registration code.")
    username = body.username.strip().lower()
    if not USERNAME.fullmatch(username):
        raise HTTPException(
            422, "Username: 3 to 40 characters, lower-case letters, digits, '.', '_' or '-'."
        )
    if not auth.PASSWORD_MIN <= len(body.password) <= auth.PASSWORD_MAX:
        raise HTTPException(
            422, f"Password: {auth.PASSWORD_MIN} to {auth.PASSWORD_MAX} characters."
        )
    display_name = (body.display_name or "").strip() or None
    if display_name is not None and len(display_name) > DISPLAY_NAME_MAX:
        raise HTTPException(422, f"Display name: at most {DISPLAY_NAME_MAX} characters.")
    user = User(
        user_key=f"local:{uuid.uuid4()}",
        username=username,
        display_name=display_name,
        password_hash=auth.hash_password(body.password),
    )
    session.add(user)
    try:
        session.flush()
    except IntegrityError:
        session.rollback()
        raise HTTPException(409, "That username is taken.") from None
    return _login(session, user, response)


@router.post("/login", response_model=MeOut)
def login(body: LoginRequest, request: Request, response: Response, session: SessionDep):
    auth.check_origin(request)
    username = body.username.strip().lower()[: auth.PASSWORD_MAX]
    key = f"login:{username}"[:100]
    if auth.too_many_failures(session, key, auth.MAX_LOGIN_FAILURES):
        raise HTTPException(429, "Too many failed logins; try again in 15 minutes.")
    user = session.scalar(select(User).where(User.username == username))
    password_ok = len(body.password) <= auth.PASSWORD_MAX and auth.verify_password(
        body.password, user.password_hash if user else None
    )
    if user is None or not password_ok:
        auth.record_failure(session, key)
        raise HTTPException(401, "Wrong username or password.")
    return _login(session, user, response)


@router.post("/logout", status_code=204)
def logout(request: Request, user: CurrentUser, session: SessionDep):
    """Ends this session (needs the CSRF token, like every write)."""
    response = Response(status_code=204)
    auth.end_session(session, request.cookies.get(auth.COOKIE), response)
    session.commit()
    return response


@router.get("/me", response_model=MeOut)
def me(request: Request, user: CurrentUser):
    """Who is logged in, and the CSRF token the page sends on every write."""
    return _me(user, request.state.csrf_token)


# --- Project members -----------------------------------------------------------------

def _member_out(row) -> dict:
    return {"user_id": row.User.id, "username": row.User.username,
            "display_name": row.User.display_name, "role": row.role}


def _locked_project(session, project_id: int) -> None:
    """Member changes lock the project row, so two PMs cannot remove each other at once."""
    session.execute(select(Project.id).where(Project.id == project_id).with_for_update())


def _pm_count(session, project_id: int) -> int:
    return session.scalar(
        select(func.count()).where(ProjectMember.project_id == project_id, ProjectMember.role == "pm")
    )


def _member(session, project_id: int, user_id: int) -> ProjectMember:
    member = session.get(ProjectMember, (project_id, user_id))
    if member is None:
        raise HTTPException(404, "Not a member of this project.")
    return member


@members.get("/projects/{project_id}/members", response_model=Page[MemberOut])
def list_members(
    project_id: int, user: CurrentUser, session: SessionDep,
    limit: Limit = DEFAULT_LIMIT, after: After = None,
):
    auth.authorize(session, user, project_id, "read")
    stmt = (
        select(User, ProjectMember.role)
        .join(ProjectMember, ProjectMember.user_id == User.id)
        .where(ProjectMember.project_id == project_id)
    )
    return _page_rows(
        session, stmt, User.id, limit, after,
        lambda row: {**_member_out(row), "id": row.User.id},
    )


@members.post("/projects/{project_id}/members", status_code=201, response_model=MemberOut)
def add_member(project_id: int, body: MemberAdd, user: CurrentUser, session: SessionDep):
    """The PM adds someone who has an account, by username, with one role."""
    auth.authorize(session, user, project_id, "members.manage")
    _locked_project(session, project_id)
    other = session.scalar(select(User).where(User.username == body.username.strip().lower()))
    if other is None:
        raise HTTPException(422, "No account has that username.")
    if session.get(ProjectMember, (project_id, other.id)) is not None:
        raise HTTPException(409, "Already a member; change their role instead.")
    session.add(ProjectMember(project_id=project_id, user_id=other.id, role=body.role))
    session.commit()
    return {"user_id": other.id, "username": other.username,
            "display_name": other.display_name, "role": body.role}


@members.patch("/projects/{project_id}/members/{user_id}", response_model=MemberOut)
def change_role(project_id: int, user_id: int, body: MemberUpdate, user: CurrentUser, session: SessionDep):
    auth.authorize(session, user, project_id, "members.manage")
    _locked_project(session, project_id)
    member = _member(session, project_id, user_id)
    if member.role == "pm" and body.role != "pm" and _pm_count(session, project_id) == 1:
        raise HTTPException(409, "A project needs at least one PM.")
    member.role = body.role
    session.commit()
    other = session.get(User, user_id)
    return {"user_id": other.id, "username": other.username,
            "display_name": other.display_name, "role": member.role}


@members.post("/projects/{project_id}/members/{user_id}/remove", status_code=204)
def remove_member(project_id: int, user_id: int, user: CurrentUser, session: SessionDep):
    auth.authorize(session, user, project_id, "members.manage")
    _locked_project(session, project_id)
    member = _member(session, project_id, user_id)
    if member.role == "pm" and _pm_count(session, project_id) == 1:
        raise HTTPException(409, "A project needs at least one PM.")
    session.delete(member)
    session.commit()
    return Response(status_code=204)

