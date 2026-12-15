"""Tracker tables (phases 2 and 3). Must match the migrations exactly; a test compares them.

No hard deletes before login exists (docs/DECISIONS.md, ADR-002): projects, epics
and test cases are archived (archived_at set), requirements and runs are never
deleted, so the foreign keys do not cascade. The narrow exceptions (ADR-003): a test
case's steps are replaced as a list, and a test case can be unlinked from a requirement.

No status is stored anywhere: it is computed when read (app/status.py).
"""
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    Integer,
    PrimaryKeyConstraint,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

PRIORITIES = ("low", "medium", "high", "critical")
STEP_RESULTS = ("passed", "failed", "not_run")
TITLE_MAX = 200
TESTER_NAME_MAX = 100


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
