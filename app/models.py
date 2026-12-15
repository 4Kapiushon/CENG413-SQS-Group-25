"""Tracker tables (phase 2). Must match migration 0002 exactly; a test compares them.

No hard deletes before login exists (docs/DECISIONS.md, ADR-002): projects and
epics are archived (archived_at set), requirements are never deleted, so the
foreign keys do not cascade.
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
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

PRIORITIES = ("low", "medium", "high", "critical")
TITLE_MAX = 200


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
        Index("ix_requirements_project_id_id", "project_id", "id"),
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
