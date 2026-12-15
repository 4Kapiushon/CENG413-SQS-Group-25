"""Baseline: starts the migration history.

Creates no tables. Running it creates Alembic's `alembic_version` table and
records revision 0001, which proves the migrate-once-under-lock path works on
VibeHub. Phase 2 (projects, epics, requirements) adds the first real tables as
revision 0002.

Revision ID: 0001
Revises:
Create Date: 2026-12-15
"""

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
