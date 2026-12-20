"""Use volunteer_id as the approved volunteer identifier.

Revision ID: d8e5b731a4c2
Revises: a94f05d87c31
"""
from alembic import op
import sqlalchemy as sa


revision = "d8e5b731a4c2"
down_revision = "a94f05d87c31"
branch_labels = None
depends_on = None


def upgrade():
    # Rename in place so every already-issued ID is preserved.
    op.alter_column(
        "volunteer_applications",
        "official_volunteer_id",
        new_column_name="volunteer_id",
        existing_type=sa.String(length=32),
        existing_nullable=True,
    )
    op.execute(
        "ALTER TABLE volunteer_applications "
        "RENAME CONSTRAINT uq_volunteer_applications_official_id "
        "TO uq_volunteer_applications_volunteer_id"
    )


def downgrade():
    op.execute(
        "ALTER TABLE volunteer_applications "
        "RENAME CONSTRAINT uq_volunteer_applications_volunteer_id "
        "TO uq_volunteer_applications_official_id"
    )
    op.alter_column(
        "volunteer_applications",
        "volunteer_id",
        new_column_name="official_volunteer_id",
        existing_type=sa.String(length=32),
        existing_nullable=True,
    )
