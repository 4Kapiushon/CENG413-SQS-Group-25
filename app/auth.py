"""Login, sessions and roles (phase 5a, docs/DECISIONS.md ADR-005).

Accounts are managed by the app (no SSO provider is configured on VibeHub):
  - Passwords are hashed with scrypt (Python's hashlib) and a random salt per user.
    At most two hashes run at once (each uses 16 MiB), so logins cannot exhaust memory.
  - A login is a server-side session in Postgres, shared by every replica. The cookie
    holds a random token; the database stores only its SHA-256. Sessions end after
    12 hours without use, after 7 days at most, or at logout.
  - Every write request needs the session's CSRF token in the X-CSRF-Token header, and
    a write from another site (Origin header) is refused.
  - Failed logins and wrong registration codes are counted in Postgres (rate limit).

Never logged or returned: passwords, the registration code, session tokens, hashes.

Roles: one per user per project (pm, ba, qa), from course slides 3 and 7. ACTIONS is
the role x action table; every endpoint names its action. A non-member gets 404 (the
project's existence is not revealed), a member whose role lacks the action gets 403.
"""
import base64
import hashlib
import hmac
import logging
import os
import secrets
import threading
from datetime import datetime, timedelta, timezone
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import Depends, HTTPException, Request, Response
from sqlalchemy import BigInteger, String, delete, func, insert, literal, select, update
from sqlalchemy.orm import Session

from app import db
from app.models import LoginAttempt, Project, ProjectMember, User, UserSession

logger = logging.getLogger("app.auth")

SessionDep = Annotated[Session, Depends(db.get_session)]

# --- Passwords ---------------------------------------------------------------------

PASSWORD_MIN = 12
PASSWORD_MAX = 128
SCRYPT_N, SCRYPT_R, SCRYPT_P = 2**14, 8, 1  # 16 MiB per hash (OWASP minimum for scrypt)
SCRYPT_MAXMEM = 64 * 1024 * 1024
_hashing = threading.BoundedSemaphore(2)


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _scrypt(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    with _hashing:
        return hashlib.scrypt(
            password.encode("utf-8"), salt=salt, n=n, r=r, p=p, maxmem=SCRYPT_MAXMEM, dklen=32
        )


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = _scrypt(password, salt, SCRYPT_N, SCRYPT_R, SCRYPT_P)
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${_b64(salt)}${_b64(digest)}"


def verify_password(password: str, stored: str | None) -> bool:
    """Constant-time check. With no stored hash (unknown user) it still hashes once,
    so the response time does not tell whether a username exists."""
    if stored is None:
        hash_password(password)
        return False
    try:
        scheme, n, r, p, salt, digest = stored.split("$")
        if scheme != "scrypt":
            return False
        actual = _scrypt(password, base64.b64decode(salt), int(n), int(r), int(p))
        return hmac.compare_digest(actual, base64.b64decode(digest))
    except (ValueError, TypeError):
        return False


# --- Sessions ----------------------------------------------------------------------

COOKIE = "__Host-session"
IDLE_TIMEOUT = timedelta(hours=12)
MAX_AGE = timedelta(days=7)
TOUCH_EVERY = timedelta(minutes=5)
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def start_session(session: Session, user: User, response: Response) -> str:
    """Create a session row and set the cookie. Returns the CSRF token."""
    token = secrets.token_urlsafe(32)
    csrf = secrets.token_urlsafe(32)
    session.add(
        UserSession(
            id=_token_hash(token), user_id=user.id, csrf_token=csrf, expires_at=func.now() + MAX_AGE
        )
    )
    response.set_cookie(
        COOKIE, token, max_age=int(MAX_AGE.total_seconds()), path="/",
        secure=True, httponly=True, samesite="lax",
    )
    return csrf


def end_session(session: Session, token: str | None, response: Response) -> None:
    if token:
        session.execute(delete(UserSession).where(UserSession.id == _token_hash(token)))
    response.delete_cookie(COOKIE, path="/", secure=True, httponly=True, samesite="lax")


def remove_expired(session: Session) -> None:
    """Bounded cleanup, run during logins: no scheduled job (it would run on every replica)."""
    expired = (
        select(UserSession.id)
        .where(
            (UserSession.expires_at < func.now())
            | (UserSession.last_seen_at < func.now() - IDLE_TIMEOUT)
        )
        .limit(500)
    )
    session.execute(delete(UserSession).where(UserSession.id.in_(expired)))
    old = select(LoginAttempt.id).where(LoginAttempt.created_at < func.now() - timedelta(days=1)).limit(500)
    session.execute(delete(LoginAttempt).where(LoginAttempt.id.in_(old)))


def check_origin(request: Request) -> None:
    """Refuse a write sent from another site. Requests without an Origin header (not from
    a browser page) pass; the CSRF token still protects every logged-in write."""
    origin = request.headers.get("origin")
    if origin is None:
        return
    allowed = {request.headers.get("host", "")}
    forwarded = request.headers.get("x-forwarded-host")
    if forwarded:
        allowed |= {host.strip() for host in forwarded.split(",")}
    if origin == "null" or urlsplit(origin).netloc not in allowed:
        raise HTTPException(403, "Cross-site request refused.")


def current_user(request: Request, session: SessionDep) -> User:
    """FastAPI dependency for every /api data route: the logged-in user, or 401.
    Write requests also need the right X-CSRF-Token and a same-site Origin (403)."""
    token = request.cookies.get(COOKIE)
    if not token:
        raise HTTPException(401, "Log in first.")
    row = session.execute(
        select(UserSession, User)
        .join(User, User.id == UserSession.user_id)
        .where(
            UserSession.id == _token_hash(token),
            UserSession.expires_at > func.now(),
            UserSession.last_seen_at > func.now() - IDLE_TIMEOUT,
        )
    ).first()
    if row is None:
        raise HTTPException(401, "Your session has ended; log in again.")
    user_session, user = row
    if request.method not in SAFE_METHODS:
        check_origin(request)
        sent = request.headers.get("x-csrf-token", "")
        if not hmac.compare_digest(sent.encode("utf-8"), user_session.csrf_token.encode("utf-8")):
            raise HTTPException(403, "Missing or wrong CSRF token; reload the page.")
    if datetime.now(timezone.utc) - user_session.last_seen_at > TOUCH_EVERY:
        session.execute(
            update(UserSession).where(UserSession.id == user_session.id).values(last_seen_at=func.now())
        )
        session.commit()
    request.state.csrf_token = user_session.csrf_token
    return user


CurrentUser = Annotated[User, Depends(current_user)]


# --- Rate limit --------------------------------------------------------------------

ATTEMPT_WINDOW = timedelta(minutes=15)
MAX_LOGIN_FAILURES = 5
MAX_REGISTER_FAILURES = 10


def too_many_failures(session: Session, key: str, limit: int) -> bool:
    count = session.scalar(
        select(func.count()).where(
            LoginAttempt.key == key, LoginAttempt.created_at > func.now() - ATTEMPT_WINDOW
        )
    )
    return count >= limit


def record_failure(session: Session, key: str) -> None:
    session.add(LoginAttempt(key=key))
    session.commit()


# --- Claiming existing data --------------------------------------------------------

def claim_unowned_projects(session: Session, user: User) -> None:
    """If CLAIM_UNOWNED_PROJECTS_FOR names this user, they become PM of every project
    that has no members (the projects created before login existed). Remove the
    setting once it has run."""
    target = os.environ.get("CLAIM_UNOWNED_PROJECTS_FOR", "").strip().lower()
    if not target or target != user.username:
        return
    unowned = select(Project.id, literal(user.id, BigInteger), literal("pm", String(2))).where(
        ~select(ProjectMember.project_id).where(ProjectMember.project_id == Project.id).exists()
    )
    result = session.execute(
        insert(ProjectMember).from_select(["project_id", "user_id", "role"], unowned)
    )
    if result.rowcount:
        logger.info("Claimed %d project(s) without members for the configured user", result.rowcount)


# --- Roles -------------------------------------------------------------------------

ROLE_NAMES = {"pm": "project manager", "ba": "business analyst", "qa": "QA analyst"}

# The role x action table (docs/API.md, docs/DECISIONS.md ADR-005). Course slide 3: the PM
# creates the project, enters epics, opens sprints and puts requirements in them; the
# BA writes requirements and acceptance criteria; the QA writes test cases and steps,
# runs tests and sets results. Slide 7: a QA analyst cannot delete a requirement.
# Evidence (phase 5b, ADR-006): QA attaches and removes it; every member views it.
ACTIONS: dict[str, tuple[set[str], str]] = {
    "read": ({"pm", "ba", "qa"}, "read this project"),
    "project.edit": ({"pm"}, "change or archive the project"),
    "members.manage": ({"pm"}, "manage the project's members"),
    "epic.write": ({"pm"}, "create or change epics"),
    "requirement.write": ({"ba"}, "create or change requirements"),
    "requirement.delete": ({"pm", "ba"}, "delete requirements"),
    "test_case.write": ({"qa"}, "create or change test cases"),
    "run.write": ({"qa"}, "run tests or set results"),
    "evidence.write": ({"qa"}, "attach or remove evidence"),
    "sprint.write": ({"pm"}, "create or change sprints"),
}


def role_in(session: Session, user: User, project_id: int) -> str | None:
    return session.scalar(
        select(ProjectMember.role).where(
            ProjectMember.project_id == project_id, ProjectMember.user_id == user.id
        )
    )


def authorize(session: Session, user: User, project_id: int, action: str, label: str = "Project") -> str:
    """The user's role in the project if it allows the action. Not a member: 404 with
    the same message as a missing item. Role not allowed: 403."""
    roles, what = ACTIONS[action]
    role = role_in(session, user, project_id)
    if role is None:
        raise HTTPException(404, f"{label} not found.")
    if role not in roles:
        raise HTTPException(403, f"A {ROLE_NAMES[role]} cannot {what}.")
    return role
