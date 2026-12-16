"""Evidence attachments (phase 5b, docs/DECISIONS.md ADR-006): screenshots and files on a
step result, stored in Postgres so they survive restarts and redeploys.

Rules:
  - Types: PNG, JPEG and PDF, recognised from the file's first bytes. The name's extension
    must match; the browser's content type is ignored. Anything else gets 415.
  - Limits: 2 MiB per file (the body limit for the upload route is the same, see
    app/body_limit.py), 5 files per step result, 25 MiB per project and 100 MiB for the
    whole tracker (EVIDENCE_TOTAL_MAX_MIB overrides the last one). Over a cap: 409.
    The caps are checked inside the upload's transaction after an advisory lock, so two
    uploads at once cannot both slip under a cap.
  - Contents live in evidence_blobs and are read only by GET /api/evidence/{id}/file.
    Every other query names its columns from evidence_files; test_evidence.py records
    the SQL of every other GET request and fails if one mentions evidence_blobs.
  - Roles: QA attaches and removes, on the latest run of a test case that is not archived
    in a project that is not archived; every member lists and downloads (app/auth.py).
  - Removal is a real delete; the database deletes the blob with it.
  - Downloads are served with nosniff, a sandboxing Content-Security-Policy and a
    Content-Disposition with a cleaned name, so a file can never run as a page here.
"""
import hashlib
import os
import re
import threading
import unicodedata
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app import auth
from app.api import DEFAULT_LIMIT, After, Limit, SessionDep, _active_project, _allowed, _commit, _page_rows
from app.auth import CurrentUser
from app.models import (
    EVIDENCE_FILE_MAX,
    EVIDENCE_NAME_MAX,
    EvidenceBlob,
    EvidenceFile,
    TestCase,
    TestRun,
    TestStepResult,
    User,
)
from app.schemas import EvidenceOut, Page

MIB = 1024 * 1024
FILE_MAX_BYTES = EVIDENCE_FILE_MAX          # 2 MiB
FILES_PER_STEP = 5
PROJECT_MAX_BYTES = 25 * MIB
DEFAULT_TOTAL_MAX_MIB = 100
NAME_INPUT_MAX = 255                        # the name as sent; cleaned to at most 120
# Arbitrary fixed key that identifies "evidence uploads" among Postgres advisory locks.
UPLOAD_LOCK_KEY = 413_413_0005
# At most this many uploads hold their file in memory, and this many downloads read one.
_upload_slots = threading.BoundedSemaphore(4)
_download_slots = threading.BoundedSemaphore(4)
SLOT_WAIT_SECONDS = 15


def total_max_bytes(env=os.environ) -> int:
    """The cap for all evidence in the tracker, from EVIDENCE_TOTAL_MAX_MIB (default 100).
    Anything but a positive whole number stops the app at startup."""
    raw = env.get("EVIDENCE_TOTAL_MAX_MIB", "").strip()
    if not raw:
        return DEFAULT_TOTAL_MAX_MIB * MIB
    if not re.fullmatch(r"[0-9]{1,7}", raw) or int(raw) < 1:
        raise ValueError(
            "EVIDENCE_TOTAL_MAX_MIB must be a positive whole number of MiB "
            f"(default {DEFAULT_TOTAL_MAX_MIB})."
        )
    return int(raw) * MIB


TOTAL_MAX_BYTES = total_max_bytes()

router = APIRouter(prefix="/api", tags=["evidence"], dependencies=[Depends(auth.current_user)])


# --- Type and name checks -----------------------------------------------------------

# content type -> (label, extensions the name may end in)
TYPES = {
    "image/png": ("PNG", ("png",)),
    "image/jpeg": ("JPEG", ("jpg", "jpeg")),
    "application/pdf": ("PDF", ("pdf",)),
}


def detect_type(content: bytes) -> str | None:
    """The file's type from its first bytes, or None if it is not PNG, JPEG or PDF."""
    if content.startswith(b"\x89PNG\r\n\x1a\n") and content[12:16] == b"IHDR":
        return "image/png"
    if content.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if re.match(rb"%PDF-[12]\.[0-9]", content[:8]):
        return "application/pdf"
    return None


def clean_filename(name: str) -> str:
    """A safe display and download name: no folders, no control or format characters
    (so no newlines or right-to-left tricks), only letters, digits, space and . - _ ( );
    anything else becomes _. At most 120 characters, extension kept."""
    base = re.split(r"[\\/]", unicodedata.normalize("NFC", name))[-1]
    chars = []
    for ch in base:
        category = unicodedata.category(ch)
        if ch.isalnum() or ch in " .-_()":
            chars.append(ch)
        elif category == "Zs":
            chars.append(" ")
        elif category[0] != "C":
            chars.append("_")
    cleaned = re.sub(r"\s+", " ", "".join(chars)).strip(" .")
    stem, dot, extension = cleaned.rpartition(".")
    if not dot:
        stem, extension = cleaned, ""
    extension = extension.lower()[:10]
    stem = stem.strip(" .") or "evidence"
    room = EVIDENCE_NAME_MAX - (len(extension) + 1 if extension else 0)
    return stem[:room].rstrip(" .") + ("." + extension if extension else "")


def check_file(content: bytes, name: str) -> tuple[str, str]:
    """(content type, cleaned name) for an upload, or the HTTP error the user sees."""
    if not content:
        raise HTTPException(422, "The file is empty.")
    if len(content) > FILE_MAX_BYTES:
        raise HTTPException(413, "The file is larger than 2 MiB.")
    content_type = detect_type(content)
    if content_type is None:
        raise HTTPException(
            415, "Only PNG, JPEG and PDF files can be attached (checked from the file's contents)."
        )
    filename = clean_filename(name)
    label, extensions = TYPES[content_type]
    extension = filename.rpartition(".")[2] if "." in filename else ""
    if extension not in extensions:
        raise HTTPException(
            415, f"This file is a {label}, so its name must end in ." + " or .".join(extensions) + "."
        )
    return content_type, filename


def _size_text(size: int) -> str:
    return f"{size / MIB:.1f} MiB" if size >= MIB // 10 else f"{max(1, round(size / 1024))} KiB"


# --- Queries ------------------------------------------------------------------------

def _evidence_query():
    """Evidence metadata, by name of every column: never the contents (evidence_blobs)."""
    return (
        select(
            EvidenceFile.id,
            TestStepResult.test_run_id.label("run_id"),
            TestStepResult.position,
            EvidenceFile.filename,
            EvidenceFile.content_type,
            EvidenceFile.size_bytes,
            EvidenceFile.sha256,
            User.username.label("uploaded_by"),
            EvidenceFile.created_at,
        )
        .join(TestStepResult, TestStepResult.id == EvidenceFile.test_step_result_id)
        .join(User, User.id == EvidenceFile.uploaded_by)
    )


def _evidence_out(row) -> dict:
    return dict(row._mapping)


def _used(session: Session, project_id: int | None = None) -> int:
    stmt = select(func.coalesce(func.sum(EvidenceFile.size_bytes), 0))
    if project_id is not None:
        stmt = stmt.where(EvidenceFile.project_id == project_id)
    return session.scalar(stmt)


def _writable_run(session: Session, run: TestRun) -> None:
    """Evidence changes only on the latest run of a live test case in a live project."""
    test_case = session.get(TestCase, run.test_case_id)
    if test_case.archived_at is not None:
        raise HTTPException(409, "The test case is archived; unarchive it first.")
    _active_project(session, run.project_id)
    latest = session.scalar(select(func.max(TestRun.id)).where(TestRun.test_case_id == run.test_case_id))
    if latest != run.id:
        raise HTTPException(409, "Only the latest run takes evidence; start a new run to test again.")


def _writable_step(session: Session, user, run_id: int, position: int) -> TestStepResult:
    run = _allowed(session, user, TestRun, run_id, "Run", "evidence.write")
    _writable_run(session, run)
    step = session.scalar(
        select(TestStepResult).where(
            TestStepResult.test_run_id == run_id, TestStepResult.position == position
        )
    )
    if step is None:
        raise HTTPException(404, "This run has no step at that position.")
    return step


def _check_before_reading(session: Session, user, run_id: int, position: int) -> None:
    """Roles and run rules first, so a refused upload is never read into memory."""
    _writable_step(session, user, run_id, position)
    session.rollback()  # end the read-only transaction; nothing is held while the body arrives


def _store(session: Session, user, run_id: int, position: int, name: str, content: bytes) -> dict:
    content_type, filename = check_file(content, name)
    # One upload at a time from here to the commit: the caps cannot be passed by two at once.
    session.execute(select(func.pg_advisory_xact_lock(UPLOAD_LOCK_KEY)))
    step = _writable_step(session, user, run_id, position)  # again, under the lock
    run = session.get(TestRun, run_id)
    files = session.scalar(
        select(func.count()).where(EvidenceFile.test_step_result_id == step.id)
    )
    if files >= FILES_PER_STEP:
        raise HTTPException(409, f"This step already has {FILES_PER_STEP} files; remove one first.")
    size = len(content)
    project_used = _used(session, run.project_id)
    if project_used + size > PROJECT_MAX_BYTES:
        raise HTTPException(409, (
            f"This project's evidence is full: {project_used / MIB:.1f} of {PROJECT_MAX_BYTES // MIB} MiB "
            f"used, and this file needs {_size_text(size)}. Remove old evidence first."
        ))
    total_used = _used(session)
    if total_used + size > TOTAL_MAX_BYTES:
        raise HTTPException(409, (
            f"The tracker's evidence storage is full: {total_used / MIB:.1f} of {TOTAL_MAX_BYTES // MIB} MiB "
            f"used, and this file needs {_size_text(size)}. Remove old evidence first."
        ))
    evidence = EvidenceFile(
        project_id=run.project_id,
        test_step_result_id=step.id,
        filename=filename,
        content_type=content_type,
        size_bytes=size,
        sha256=hashlib.sha256(content).hexdigest(),
        uploaded_by=user.id,
    )
    session.add(evidence)
    session.flush()
    session.add(EvidenceBlob(evidence_id=evidence.id, content=content))
    _commit(session)
    return _evidence_out(session.execute(_evidence_query().where(EvidenceFile.id == evidence.id)).one())


# --- Endpoints ----------------------------------------------------------------------

UPLOAD_BODY = {
    "requestBody": {
        "required": True,
        "description": "The file itself (raw bytes, at most 2 MiB): PNG, JPEG or PDF.",
        "content": {"application/octet-stream": {"schema": {"type": "string", "format": "binary"}}},
    }
}


@router.post(
    "/runs/{run_id}/steps/{position}/evidence",
    status_code=201,
    response_model=EvidenceOut,
    openapi_extra=UPLOAD_BODY,
)
async def attach_evidence(
    run_id: int,
    position: int,
    request: Request,
    user: CurrentUser,
    session: SessionDep,
    name: Annotated[str, Query(min_length=1, max_length=NAME_INPUT_MAX, description="The file's name.")],
):
    """Attach a file to a step result of the latest run. The body is the raw file.
    The login, CSRF token and role are checked before the body is read."""
    await run_in_threadpool(_check_before_reading, session, user, run_id, position)
    if not await run_in_threadpool(_upload_slots.acquire, True, SLOT_WAIT_SECONDS):
        raise HTTPException(503, "Too many uploads at once; try again in a moment.")
    try:
        content = await request.body()  # app/body_limit.py stops it at 2 MiB
        return await run_in_threadpool(_store, session, user, run_id, position, name, content)
    finally:
        _upload_slots.release()


@router.get("/runs/{run_id}/evidence", response_model=Page[EvidenceOut])
def list_evidence(
    run_id: int, user: CurrentUser, session: SessionDep,
    limit: Limit = DEFAULT_LIMIT, after: After = None,
):
    """The run's evidence, metadata only, ordered by id (oldest first)."""
    _allowed(session, user, TestRun, run_id, "Run", "read")
    stmt = _evidence_query().where(TestStepResult.test_run_id == run_id)
    return _page_rows(session, stmt, EvidenceFile.id, limit, after, _evidence_out)


@router.get(
    "/evidence/{evidence_id}/file",
    response_class=Response,
    responses={200: {"description": "The file, as PNG, JPEG or PDF.",
                     "content": {t: {} for t in TYPES}}},
)
def download_evidence(evidence_id: int, user: CurrentUser, session: SessionDep):
    """The file itself. The only request that reads evidence_blobs."""
    evidence = _allowed(session, user, EvidenceFile, evidence_id, "Evidence", "read")
    if not _download_slots.acquire(timeout=SLOT_WAIT_SECONDS):
        raise HTTPException(503, "Too many downloads at once; try again in a moment.")
    try:
        content = session.scalar(
            select(EvidenceBlob.content).where(EvidenceBlob.evidence_id == evidence_id)
        )
    finally:
        _download_slots.release()
    if content is None:
        raise HTTPException(404, "Evidence not found.")
    disposition = "attachment" if evidence.content_type == "application/pdf" else "inline"
    ascii_name = evidence.filename.encode("ascii", "replace").decode("ascii").replace("?", "_")
    return Response(
        content,
        media_type=evidence.content_type,
        headers={
            "Content-Disposition": (
                f'{disposition}; filename="{ascii_name}"; '
                f"filename*=UTF-8''{quote(evidence.filename, safe='')}"
            ),
            "Content-Security-Policy": "sandbox; default-src 'none'; frame-ancestors 'none'",
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
        },
    )


@router.post("/evidence/{evidence_id}/remove", status_code=204)
def remove_evidence(evidence_id: int, user: CurrentUser, session: SessionDep):
    """Delete a file (QA only, on the latest run). Its space counts against the caps again."""
    evidence = _allowed(session, user, EvidenceFile, evidence_id, "Evidence", "evidence.write")
    step = session.get(TestStepResult, evidence.test_step_result_id)
    _writable_run(session, session.get(TestRun, step.test_run_id))
    session.execute(delete(EvidenceFile).where(EvidenceFile.id == evidence_id))
    _commit(session)
    return Response(status_code=204)
