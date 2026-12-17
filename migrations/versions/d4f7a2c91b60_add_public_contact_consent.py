"""Add explicit consent for showing a report contact publicly.

Revision ID: d4f7a2c91b60
Revises: c9e4b2107f63
"""
from alembic import op
import sqlalchemy as sa


revision = "d4f7a2c91b60"
down_revision = "c9e4b2107f63"
branch_labels = None
depends_on = None


def upgrade():
    columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("person_reports")}
    if "public_contact_consent" not in columns:
        op.add_column(
            "person_reports",
            sa.Column("public_contact_consent", sa.Boolean(), nullable=False,
                      server_default=sa.false()),
        )


def downgrade():
    # Preserve the reporter's consent choice if application code is rolled back.
    pass
