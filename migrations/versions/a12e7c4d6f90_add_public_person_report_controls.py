"""Add reporter-selected case status and explicit photo consent.

Revision ID: a12e7c4d6f90
Revises: f2a8c61d904e
"""
from alembic import op
import sqlalchemy as sa


revision = "a12e7c4d6f90"
down_revision = "f2a8c61d904e"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    columns = {column["name"] for column in sa.inspect(bind).get_columns("person_reports")}
    if "public_case_status" not in columns:
        op.add_column(
            "person_reports",
            sa.Column("public_case_status", sa.String(length=20), nullable=False,
                      server_default="SEARCHING"),
        )
    if "public_photo_consent" not in columns:
        op.add_column(
            "person_reports",
            sa.Column("public_photo_consent", sa.Boolean(), nullable=False,
                      server_default=sa.false()),
        )


def downgrade():
    # Preserve reporter status and consent data when rolling back app code.
    pass
