"""Projects, epics and requirements (phase 2).

No cascading deletes: nothing is hard-deleted before login exists (ADR-002).
Must match app/models.py; test_tracker.py compares the two.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-15
"""
from alembic import op
import sqlalchemy as sa

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def _timestamps():
    return [
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    ]


def upgrade() -> None:
    op.create_table(
        "projects",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("description", sa.Text, nullable=True),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
        *_timestamps(),
    )
    op.create_index(
        "uq_projects_name_lower", "projects", [sa.func.lower(sa.column("name"))], unique=True
    )

    op.create_table(
        "epics",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column(
            "project_id",
            sa.BigInteger,
            sa.ForeignKey("projects.id", name="fk_epics_project_id"),
            nullable=False,
        ),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("description", sa.Text, nullable=True),
        sa.Column("priority", sa.String(10), server_default="medium", nullable=False),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
        *_timestamps(),
        sa.UniqueConstraint("project_id", "id", name="uq_epics_project_id_id"),
        sa.CheckConstraint(
            "priority IN ('low', 'medium', 'high', 'critical')", name="ck_epics_priority"
        ),
    )

    op.create_table(
        "requirements",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column(
            "project_id",
            sa.BigInteger,
            sa.ForeignKey("projects.id", name="fk_requirements_project_id"),
            nullable=False,
        ),
        sa.Column("epic_id", sa.BigInteger, nullable=True),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("description", sa.Text, nullable=True),
        sa.Column("acceptance_criteria", sa.Text, nullable=True),
        *_timestamps(),
        sa.ForeignKeyConstraint(
            ["project_id", "epic_id"],
            ["epics.project_id", "epics.id"],
            name="fk_requirements_epic",
        ),
    )
    op.create_index("ix_requirements_project_id_id", "requirements", ["project_id", "id"])
    op.create_index("ix_requirements_epic_id", "requirements", ["epic_id"])


def downgrade() -> None:
    op.drop_table("requirements")
    op.drop_table("epics")
    op.drop_index("uq_projects_name_lower", table_name="projects")
    op.drop_table("projects")
