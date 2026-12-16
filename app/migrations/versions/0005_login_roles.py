"""Login and roles (phase 5a): users, sessions, project members, login attempts, and the
soft delete of requirements (ADR-005).

Expand-only: phase 4 code keeps working against this schema during a rolling update
(new tables, one new nullable column). Existing projects get no members here; the
CLAIM_UNOWNED_PROJECTS_FOR setting gives them a PM at that user's next login.
Must match app/models.py; test_tracker.py compares the two.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-16
"""
from alembic import op
import sqlalchemy as sa

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def _created_at() -> sa.Column:
    return sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def upgrade() -> None:
    op.add_column("requirements", sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True))

    op.create_table(
        "users",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("user_key", sa.String(100), nullable=False),
        sa.Column("username", sa.String(40), nullable=False),
        sa.Column("display_name", sa.String(100), nullable=True),
        sa.Column("password_hash", sa.String(200), nullable=True),
        _created_at(),
        sa.UniqueConstraint("user_key", name="uq_users_user_key"),
        sa.UniqueConstraint("username", name="uq_users_username"),
    )

    op.create_table(
        "user_sessions",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column(
            "user_id",
            sa.BigInteger,
            sa.ForeignKey("users.id", name="fk_user_sessions_user_id"),
            nullable=False,
        ),
        sa.Column("csrf_token", sa.String(64), nullable=False),
        _created_at(),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_user_sessions_user_id", "user_sessions", ["user_id"])
    op.create_index("ix_user_sessions_expires_at", "user_sessions", ["expires_at"])

    op.create_table(
        "project_members",
        sa.Column(
            "project_id",
            sa.BigInteger,
            sa.ForeignKey("projects.id", name="fk_project_members_project_id"),
            nullable=False,
        ),
        sa.Column(
            "user_id",
            sa.BigInteger,
            sa.ForeignKey("users.id", name="fk_project_members_user_id"),
            nullable=False,
        ),
        sa.Column("role", sa.String(2), nullable=False),
        _created_at(),
        sa.PrimaryKeyConstraint("project_id", "user_id", name="pk_project_members"),
        sa.CheckConstraint("role IN ('pm', 'ba', 'qa')", name="ck_project_members_role"),
    )
    op.create_index("ix_project_members_user_id", "project_members", ["user_id"])

    op.create_table(
        "login_attempts",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("key", sa.String(100), nullable=False),
        _created_at(),
    )
    op.create_index("ix_login_attempts_key_created_at", "login_attempts", ["key", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_login_attempts_key_created_at", table_name="login_attempts")
    op.drop_table("login_attempts")
    op.drop_index("ix_project_members_user_id", table_name="project_members")
    op.drop_table("project_members")
    op.drop_index("ix_user_sessions_expires_at", table_name="user_sessions")
    op.drop_index("ix_user_sessions_user_id", table_name="user_sessions")
    op.drop_table("user_sessions")
    op.drop_table("users")
    op.drop_column("requirements", "deleted_at")
