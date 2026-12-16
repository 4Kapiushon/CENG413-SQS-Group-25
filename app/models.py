"""Tracker tables (phases 2 to 5b). Must match the migrations exactly; a test compares them.

Archive instead of delete (docs/DECISIONS.md, ADR-002): projects, epics and test cases
are archived (archived_at set) and runs are never deleted, so the foreign keys do not
cascade. Requirements are deleted softly (deleted_at, ADR-005): a deleted one disappears
from the tracker but stays on closed sprints' boards. The narrow exceptions (ADR-003): a test
case's steps are replaced as a list, and a test case can be unlinked from a requirement;
a requirement can be removed from an open sprint (ADR-004).

No live status is stored anywhere: it is computed when read (app/status.py). A sprint's
state is the PM's decision, so it is stored; status_at_close is a historical snapshot.
"""
from datetime import datetime

from datetime import date

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    Integer,
    LargeBinary,
    PrimaryKeyConstraint,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

PRIORITIES = ("low", "medium", "high", "critical")
STEP_RESULTS = ("passed", "failed", "not_run")
SPRINT_STATES = ("planned", "active", "closed")
MAX_SPRINT_REQUIREMENTS = 200
TITLE_MAX = 200
TESTER_NAME_MAX = 100
ROLES = ("pm", "ba", "qa")
USERNAME_MAX = 40
DISPLAY_NAME_MAX = 100
EVIDENCE_TYPES = ("image/png", "image/jpeg", "application/pdf")
EVIDENCE_FILE_MAX = 2 * 1024 * 1024
EVIDENCE_NAME_MAX = 120


class Base(DeclarativeBase):
    pass


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class Project(TimestampMixin, Base):
    __tablename__ = "projects"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    name: Mapped[str] = mapped_column(String(TITLE_MAX))
    description: Mapped[str | None] = mapped_column(Text)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


# Project names are unique regardless of case.
Index("uq_projects_name_lower", func.lower(Project.name), unique=True)


class Epic(TimestampMixin, Base):
    __tablename__ = "epics"
    __table_args__ = (
        # Lets requirements reference (project_id, id), so the database itself
        # refuses a requirement under another project's epic.
        UniqueConstraint("project_id", "id", name="uq_epics_project_id_id"),
        CheckConstraint(
            "priority IN ('low', 'medium', 'high', 'critical')", name="ck_epics_priority"
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    project_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("projects.id", name="fk_epics_project_id")
    )
    title: Mapped[str] = mapped_column(String(TITLE_MAX))
    description: Mapped[str | None] = mapped_column(Text)
    priority: Mapped[str] = mapped_column(String(10), default="medium", server_default="medium")
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Requirement(TimestampMixin, Base):
    __tablename__ = "requirements"
    __table_args__ = (
        ForeignKeyConstraint(
            ["project_id", "epic_id"],
            ["epics.project_id", "epics.id"],
            name="fk_requirements_epic",
        ),
        # Lets test case links reference (project_id, id): same-project links only.
        UniqueConstraint("project_id", "id", name="uq_requirements_project_id_id"),
        Index("ix_requirements_epic_id", "epic_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    project_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("projects.id", name="fk_requirements_project_id")
    )
    epic_id: Mapped[int | None] = mapped_column(BigInteger)
    title: Mapped[str] = mapped_column(String(TITLE_MAX))
    description: Mapped[str | None] = mapped_column(Text)
    acceptance_criteria: Mapped[str | None] = mapped_column(Text)
    # Soft delete (ADR-005): hidden everywhere except closed sprints' boards.
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class TestCase(TimestampMixin, Base):
    __tablename__ = "test_cases"
    __test__ = False  # not a pytest test class
    __table_args__ = (
        UniqueConstraint("project_id", "id", name="uq_test_cases_project_id_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    project_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("projects.id", name="fk_test_cases_project_id")
    )
    title: Mapped[str] = mapped_column(String(TITLE_MAX))
    description: Mapped[str | None] = mapped_column(Text)
    # The test case this one was copied from, if any (FR copy).
    copied_from_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("test_cases.id", name="fk_test_cases_copied_from_id")
    )
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class TestStep(TimestampMixin, Base):
    __tablename__ = "test_steps"
    __test__ = False
    __table_args__ = (
        UniqueConstraint("test_case_id", "position", name="uq_test_steps_case_position"),
        CheckConstraint("position > 0", name="ck_test_steps_position"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    test_case_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("test_cases.id", name="fk_test_steps_test_case_id")
    )
    position: Mapped[int] = mapped_column(Integer)
    action: Mapped[str] = mapped_column(Text)
    expected_result: Mapped[str] = mapped_column(Text)


class TestCaseRequirement(Base):
    """A test case covers a requirement. Both must be in the same project (composite FKs)."""

    __tablename__ = "test_case_requirements"
    __test__ = False
    __table_args__ = (
        PrimaryKeyConstraint("test_case_id", "requirement_id", name="pk_test_case_requirements"),
        ForeignKeyConstraint(
            ["project_id", "test_case_id"],
            ["test_cases.project_id", "test_cases.id"],
            name="fk_test_case_requirements_test_case",
        ),
        ForeignKeyConstraint(
            ["project_id", "requirement_id"],
            ["requirements.project_id", "requirements.id"],
            name="fk_test_case_requirements_requirement",
        ),
        Index("ix_test_case_requirements_requirement_id", "requirement_id"),
    )

    project_id: Mapped[int] = mapped_column(BigInteger)
    test_case_id: Mapped[int] = mapped_column(BigInteger)
    requirement_id: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class TestRun(TimestampMixin, Base):
    """One execution of a test case. Runs are history: never deleted."""

    __tablename__ = "test_runs"
    __test__ = False
    __table_args__ = (
        ForeignKeyConstraint(
            ["project_id", "test_case_id"],
            ["test_cases.project_id", "test_cases.id"],
            name="fk_test_runs_test_case",
        ),
        # Latest run of a test case: one index lookup.
        Index("ix_test_runs_test_case_id_id", "test_case_id", "id"),
        Index("ix_test_runs_project_id_created_at", "project_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    project_id: Mapped[int] = mapped_column(BigInteger)
    test_case_id: Mapped[int] = mapped_column(BigInteger)
    tester_name: Mapped[str | None] = mapped_column(String(TESTER_NAME_MAX))
    note: Mapped[str | None] = mapped_column(Text)


class TestStepResult(TimestampMixin, Base):
    """A step's result in one run. The step text is copied when the run starts,
    so history keeps what was actually tested even if the steps change later."""

    __tablename__ = "test_step_results"
    __test__ = False
    __table_args__ = (
        UniqueConstraint("test_run_id", "position", name="uq_test_step_results_run_position"),
        CheckConstraint(
            "result IN ('passed', 'failed', 'not_run')", name="ck_test_step_results_result"
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    test_run_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("test_runs.id", name="fk_test_step_results_test_run_id")
    )
    position: Mapped[int] = mapped_column(Integer)
    action: Mapped[str] = mapped_column(Text)
    expected_result: Mapped[str] = mapped_column(Text)
    result: Mapped[str] = mapped_column(String(10), default="not_run", server_default="not_run")
    actual_result: Mapped[str | None] = mapped_column(Text)


class Sprint(TimestampMixin, Base):
    """planned -> active -> closed (close from planned cancels); no reopen (ADR-004)."""

    __tablename__ = "sprints"
    __table_args__ = (
        UniqueConstraint("project_id", "id", name="uq_sprints_project_id_id"),
        CheckConstraint("state IN ('planned', 'active', 'closed')", name="ck_sprints_state"),
        CheckConstraint("end_date >= start_date", name="ck_sprints_dates"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    project_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("projects.id", name="fk_sprints_project_id")
    )
    name: Mapped[str] = mapped_column(String(TITLE_MAX))
    goal: Mapped[str | None] = mapped_column(Text)
    start_date: Mapped[date | None] = mapped_column(Date)
    end_date: Mapped[date | None] = mapped_column(Date)
    state: Mapped[str] = mapped_column(String(10), default="planned", server_default="planned")
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


# Sprint names are unique per project regardless of case.
Index("uq_sprints_project_name_lower", Sprint.project_id, func.lower(Sprint.name), unique=True)
# At most one active sprint per project, enforced by the database.
Index(
    "uq_sprints_one_active_per_project",
    Sprint.project_id,
    unique=True,
    postgresql_where=Sprint.state == "active",
)


class SprintRequirement(Base):
    """A requirement planned in a sprint. Both must be in the same project (composite FKs)."""

    __tablename__ = "sprint_requirements"
    __table_args__ = (
        PrimaryKeyConstraint("sprint_id", "requirement_id", name="pk_sprint_requirements"),
        ForeignKeyConstraint(
            ["project_id", "sprint_id"],
            ["sprints.project_id", "sprints.id"],
            name="fk_sprint_requirements_sprint",
        ),
        ForeignKeyConstraint(
            ["project_id", "requirement_id"],
            ["requirements.project_id", "requirements.id"],
            name="fk_sprint_requirements_requirement",
        ),
        CheckConstraint(
            "status_at_close IN ('waiting_for_tests', 'failed', 'verified')",
            name="ck_sprint_requirements_status_at_close",
        ),
        Index("ix_sprint_requirements_requirement_id", "requirement_id"),
    )

    project_id: Mapped[int] = mapped_column(BigInteger)
    sprint_id: Mapped[int] = mapped_column(BigInteger)
    requirement_id: Mapped[int] = mapped_column(BigInteger)
    added_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # The requirement's status when the sprint closed: the closed board shows this (ADR-004).
    status_at_close: Mapped[str | None] = mapped_column(String(20))


# --- Login and roles (phase 5a, ADR-005) --------------------------------------------

class User(Base):
    """A person who can log in. user_key is the identity used for authorization: local
    accounts get "local:<uuid>", so a platform login (SSO) can be added later unchanged."""

    __tablename__ = "users"
    __table_args__ = (
        UniqueConstraint("user_key", name="uq_users_user_key"),
        UniqueConstraint("username", name="uq_users_username"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    user_key: Mapped[str] = mapped_column(String(100))
    username: Mapped[str] = mapped_column(String(USERNAME_MAX))  # stored lower case
    display_name: Mapped[str | None] = mapped_column(String(DISPLAY_NAME_MAX))
    # scrypt hash (app/auth.py); never the password. Null for a future SSO-only user.
    password_hash: Mapped[str | None] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class UserSession(Base):
    """A login. The cookie holds a random token; only its SHA-256 is stored here, so a
    copy of this table cannot be used to log in. Shared by every replica."""

    __tablename__ = "user_sessions"
    __table_args__ = (
        Index("ix_user_sessions_user_id", "user_id"),
        Index("ix_user_sessions_expires_at", "expires_at"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)  # sha256 hex of the token
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", name="fk_user_sessions_user_id")
    )
    csrf_token: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ProjectMember(Base):
    """One role per user per project: pm, ba or qa (course slide 3)."""

    __tablename__ = "project_members"
    __table_args__ = (
        PrimaryKeyConstraint("project_id", "user_id", name="pk_project_members"),
        CheckConstraint("role IN ('pm', 'ba', 'qa')", name="ck_project_members_role"),
        Index("ix_project_members_user_id", "user_id"),
    )

    project_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("projects.id", name="fk_project_members_project_id")
    )
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", name="fk_project_members_user_id")
    )
    role: Mapped[str] = mapped_column(String(2))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class LoginAttempt(Base):
    """A failed login or registration, for the rate limit (shared by every replica).
    key is "login:<username>" or "register"; never a password or code."""

    __tablename__ = "login_attempts"
    __table_args__ = (Index("ix_login_attempts_key_created_at", "key", "created_at"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    key: Mapped[str] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


# --- Evidence attachments (phase 5b, ADR-006) ----------------------------------------

class EvidenceFile(Base):
    """A file attached to a step result: metadata only. The contents are in EvidenceBlob,
    a separate table with no relationship from here, so listing or joining evidence never
    loads file contents (a test checks every list request). Removal is a real delete;
    the database deletes the blob with it (ON DELETE CASCADE)."""

    __tablename__ = "evidence_files"
    __table_args__ = (
        CheckConstraint(
            "content_type IN ('image/png', 'image/jpeg', 'application/pdf')",
            name="ck_evidence_files_content_type",
        ),
        CheckConstraint(
            f"size_bytes BETWEEN 1 AND {EVIDENCE_FILE_MAX}", name="ck_evidence_files_size_bytes"
        ),
        Index("ix_evidence_files_test_step_result_id", "test_step_result_id"),
        Index("ix_evidence_files_project_id", "project_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    project_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("projects.id", name="fk_evidence_files_project_id")
    )
    test_step_result_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("test_step_results.id", name="fk_evidence_files_test_step_result_id")
    )
    filename: Mapped[str] = mapped_column(String(EVIDENCE_NAME_MAX))
    content_type: Mapped[str] = mapped_column(String(30))
    size_bytes: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64))
    uploaded_by: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", name="fk_evidence_files_uploaded_by")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class EvidenceBlob(Base):
    """The contents of one evidence file. Only the download endpoint reads this table.
    Storage EXTERNAL (set in migration 0006): PNG, JPEG and PDF are already compressed."""

    __tablename__ = "evidence_blobs"

    evidence_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("evidence_files.id", name="fk_evidence_blobs_evidence_id", ondelete="CASCADE"),
        primary_key=True,
    )
    content: Mapped[bytes] = mapped_column(LargeBinary)
