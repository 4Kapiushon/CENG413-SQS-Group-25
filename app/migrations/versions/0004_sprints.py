"""Sprints and the requirements planned in them (phase 4).

The board's columns are not stored: they come from the requirements' derived status
(app/status.py). status_at_close is a snapshot taken when a sprint closes (ADR-004).
Expand-only: phase 3 code keeps working against this schema during a rolling update.
Must match app/models.py; test_tracker.py compares the two.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-15
"""
from alembic import op
import sqlalchemy as sa

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "sprints",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column(
            "project_id",
            sa.BigInteger,
            sa.ForeignKey("projects.id", name="fk_sprints_project_id"),
            nullable=False,
        ),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("goal", sa.Text, nullable=True),
        sa.Column("start_date", sa.Date, nullable=True),
        sa.Column("end_date", sa.Date, nullable=True),
        sa.Column("state", sa.String(10), server_default="planned", nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("project_id", "id", name="uq_sprints_project_id_id"),
        sa.CheckConstraint("state IN ('planned', 'active', 'closed')", name="ck_sprints_state"),
        sa.CheckConstraint("end_date >= start_date", name="ck_sprints_dates"),
    )
    op.create_index(
        "uq_sprints_project_name_lower",
        "sprints",
        [sa.column("project_id"), sa.func.lower(sa.column("name"))],
        unique=True,
    )
    op.create_index(
        "uq_sprints_one_active_per_project",
        "sprints",
        ["project_id"],
        unique=True,
        postgresql_where=sa.column("state") == "active",
    )

    op.create_table(
        "sprint_requirements",
        sa.Column("project_id", sa.BigInteger, nullable=False),
        sa.Column("sprint_id", sa.BigInteger, nullable=False),
        sa.Column("requirement_id", sa.BigInteger, nullable=False),
        sa.Column("added_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("status_at_close", sa.String(20), nullable=True),
        sa.PrimaryKeyConstraint("sprint_id", "requirement_id", name="pk_sprint_requirements"),
        sa.ForeignKeyConstraint(
            ["project_id", "sprint_id"],
            ["sprints.project_id", "sprints.id"],
            name="fk_sprint_requirements_sprint",
        ),
        sa.ForeignKeyConstraint(
            ["project_id", "requirement_id"],
            ["requirements.project_id", "requirements.id"],
            name="fk_sprint_requirements_requirement",
        ),
        sa.CheckConstraint(
            "status_at_close IN ('waiting_for_tests', 'failed', 'verified')",
            name="ck_sprint_requirements_status_at_close",
        ),
    )
    op.create_index(
        "ix_sprint_requirements_requirement_id", "sprint_requirements", ["requirement_id"]
    )


def downgrade() -> None:
    op.drop_index("ix_sprint_requirements_requirement_id", table_name="sprint_requirements")
    op.drop_table("sprint_requirements")
    op.drop_index("uq_sprints_one_active_per_project", table_name="sprints")
    op.drop_index("uq_sprints_project_name_lower", table_name="sprints")
    op.drop_table("sprints")
