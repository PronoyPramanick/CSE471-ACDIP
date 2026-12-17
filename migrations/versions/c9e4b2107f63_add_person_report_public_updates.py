"""Create public status-update comments for missing-person reports.

Revision ID: c9e4b2107f63
Revises: a12e7c4d6f90
"""
from alembic import op
import sqlalchemy as sa


revision = "c9e4b2107f63"
down_revision = "a12e7c4d6f90"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    if not sa.inspect(bind).has_table("person_report_updates"):
        op.create_table(
            "person_report_updates",
            sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
            sa.Column("person_report_id", sa.Uuid(as_uuid=True), nullable=False),
            sa.Column("author_role", sa.String(length=10), nullable=False),
            sa.Column("comment_text", sa.String(length=500), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.ForeignKeyConstraint(["person_report_id"], ["person_reports.id"],
                                    ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index(
            "ix_person_report_updates_report_created",
            "person_report_updates",
            ["person_report_id", "created_at"],
        )


def downgrade():
    # Keep publicly visible case updates available if app code is rolled back.
    pass
