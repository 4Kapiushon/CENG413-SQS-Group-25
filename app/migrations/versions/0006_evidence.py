"""Evidence attachments (phase 5b, ADR-006): evidence_files (metadata) and evidence_blobs
(file contents, storage EXTERNAL because PNG, JPEG and PDF are already compressed).

Expand-only: two new tables, nothing existing changes, so phase 5a code keeps working
against this schema during a rolling update. Must match app/models.py; test_tracker.py
compares the two.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-16
"""
from alembic import op
import sqlalchemy as sa

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "evidence_files",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column(
            "project_id",
            sa.BigInteger,
            sa.ForeignKey("projects.id", name="fk_evidence_files_project_id"),
            nullable=False,
        ),
        sa.Column(
            "test_step_result_id",
            sa.BigInteger,
            sa.ForeignKey("test_step_results.id", name="fk_evidence_files_test_step_result_id"),
            nullable=False,
        ),
        sa.Column("filename", sa.String(120), nullable=False),
        sa.Column("content_type", sa.String(30), nullable=False),
        sa.Column("size_bytes", sa.Integer, nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column(
            "uploaded_by",
            sa.BigInteger,
            sa.ForeignKey("users.id", name="fk_evidence_files_uploaded_by"),
            nullable=False,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "content_type IN ('image/png', 'image/jpeg', 'application/pdf')",
            name="ck_evidence_files_content_type",
        ),
        sa.CheckConstraint("size_bytes BETWEEN 1 AND 2097152", name="ck_evidence_files_size_bytes"),
    )
    op.create_index("ix_evidence_files_test_step_result_id", "evidence_files", ["test_step_result_id"])
    op.create_index("ix_evidence_files_project_id", "evidence_files", ["project_id"])

    op.create_table(
        "evidence_blobs",
        sa.Column(
            "evidence_id",
            sa.BigInteger,
            sa.ForeignKey("evidence_files.id", name="fk_evidence_blobs_evidence_id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("content", sa.LargeBinary, nullable=False),
    )
    # A fixed statement, no values: store contents uncompressed, out of line.
    op.execute("ALTER TABLE evidence_blobs ALTER COLUMN content SET STORAGE EXTERNAL")


def downgrade() -> None:
    op.drop_table("evidence_blobs")
    op.drop_index("ix_evidence_files_project_id", table_name="evidence_files")
    op.drop_index("ix_evidence_files_test_step_result_id", table_name="evidence_files")
    op.drop_table("evidence_files")
