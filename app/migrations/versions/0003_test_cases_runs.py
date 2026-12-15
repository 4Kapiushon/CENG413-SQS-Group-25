"""Test cases, ordered steps, requirement links, runs and step results (phase 3).

No status column anywhere: statuses are computed when read (app/status.py).
Expand-only: phase 2 code keeps working against this schema during a rolling update.
Must match app/models.py; test_tracker.py compares the two.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-15
"""
from alembic import op
import sqlalchemy as sa

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def _timestamps():
    return [
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    ]


def upgrade() -> None:
    # Requirements: the plain (project_id, id) index becomes a unique constraint, so
    # test case links can reference (project_id, id).
    op.create_unique_constraint(
        "uq_requirements_project_id_id", "requirements", ["project_id", "id"]
    )
    op.drop_index("ix_requirements_project_id_id", table_name="requirements")

    op.create_table(
        "test_cases",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column(
            "project_id",
            sa.BigInteger,
            sa.ForeignKey("projects.id", name="fk_test_cases_project_id"),
            nullable=False,
        ),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("description", sa.Text, nullable=True),
        sa.Column(
            "copied_from_id",
            sa.BigInteger,
            sa.ForeignKey("test_cases.id", name="fk_test_cases_copied_from_id"),
            nullable=True,
        ),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
        *_timestamps(),
        sa.UniqueConstraint("project_id", "id", name="uq_test_cases_project_id_id"),
    )

    op.create_table(
        "test_steps",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column(
            "test_case_id",
            sa.BigInteger,
            sa.ForeignKey("test_cases.id", name="fk_test_steps_test_case_id"),
            nullable=False,
        ),
        sa.Column("position", sa.Integer, nullable=False),
        sa.Column("action", sa.Text, nullable=False),
        sa.Column("expected_result", sa.Text, nullable=False),
        *_timestamps(),
        sa.UniqueConstraint("test_case_id", "position", name="uq_test_steps_case_position"),
        sa.CheckConstraint("position > 0", name="ck_test_steps_position"),
    )

    op.create_table(
        "test_case_requirements",
        sa.Column("project_id", sa.BigInteger, nullable=False),
        sa.Column("test_case_id", sa.BigInteger, nullable=False),
        sa.Column("requirement_id", sa.BigInteger, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("test_case_id", "requirement_id", name="pk_test_case_requirements"),
        sa.ForeignKeyConstraint(
            ["project_id", "test_case_id"],
            ["test_cases.project_id", "test_cases.id"],
            name="fk_test_case_requirements_test_case",
        ),
        sa.ForeignKeyConstraint(
            ["project_id", "requirement_id"],
            ["requirements.project_id", "requirements.id"],
            name="fk_test_case_requirements_requirement",
        ),
    )
    op.create_index(
        "ix_test_case_requirements_requirement_id", "test_case_requirements", ["requirement_id"]
    )

    op.create_table(
        "test_runs",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("project_id", sa.BigInteger, nullable=False),
        sa.Column("test_case_id", sa.BigInteger, nullable=False),
        sa.Column("tester_name", sa.String(100), nullable=True),
        sa.Column("note", sa.Text, nullable=True),
        *_timestamps(),
        sa.ForeignKeyConstraint(
            ["project_id", "test_case_id"],
            ["test_cases.project_id", "test_cases.id"],
            name="fk_test_runs_test_case",
        ),
    )
    op.create_index("ix_test_runs_test_case_id_id", "test_runs", ["test_case_id", "id"])
    op.create_index("ix_test_runs_project_id_created_at", "test_runs", ["project_id", "created_at"])

    op.create_table(
        "test_step_results",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column(
            "test_run_id",
            sa.BigInteger,
            sa.ForeignKey("test_runs.id", name="fk_test_step_results_test_run_id"),
            nullable=False,
        ),
        sa.Column("position", sa.Integer, nullable=False),
        sa.Column("action", sa.Text, nullable=False),
        sa.Column("expected_result", sa.Text, nullable=False),
        sa.Column("result", sa.String(10), server_default="not_run", nullable=False),
        sa.Column("actual_result", sa.Text, nullable=True),
        *_timestamps(),
        sa.UniqueConstraint("test_run_id", "position", name="uq_test_step_results_run_position"),
        sa.CheckConstraint(
            "result IN ('passed', 'failed', 'not_run')", name="ck_test_step_results_result"
        ),
    )


def downgrade() -> None:
    op.drop_table("test_step_results")
    op.drop_index("ix_test_runs_project_id_created_at", table_name="test_runs")
    op.drop_index("ix_test_runs_test_case_id_id", table_name="test_runs")
    op.drop_table("test_runs")
    op.drop_index("ix_test_case_requirements_requirement_id", table_name="test_case_requirements")
    op.drop_table("test_case_requirements")
    op.drop_table("test_steps")
    op.drop_table("test_cases")
    op.create_index("ix_requirements_project_id_id", "requirements", ["project_id", "id"])
    op.drop_constraint("uq_requirements_project_id_id", "requirements", type_="unique")
