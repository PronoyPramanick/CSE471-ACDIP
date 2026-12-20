"""Add automated priority band to rescue requests.

Revision ID: c1e28f09a642
Revises: d93a6c7e1f24
"""
from alembic import op
import sqlalchemy as sa


revision = "c1e28f09a642"
down_revision = "d93a6c7e1f24"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "rescue_requests",
        sa.Column("priority_level", sa.String(length=20), nullable=False,
                  server_default="MEDIUM"),
    )
    op.alter_column("rescue_requests", "priority_level", server_default=None)


def downgrade():
    op.drop_column("rescue_requests", "priority_level")
