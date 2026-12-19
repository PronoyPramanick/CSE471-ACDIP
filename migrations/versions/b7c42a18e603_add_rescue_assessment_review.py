"""Store rescue assessment score and staff priority review.

Revision ID: b7c42a18e603
Revises: c1e28f09a642
"""
from alembic import op
import sqlalchemy as sa


revision = "b7c42a18e603"
down_revision = "c1e28f09a642"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("rescue_requests", sa.Column("assessment_score", sa.Integer(), nullable=True))
    op.add_column("rescue_requests", sa.Column("assessment_reasons", sa.Text(), nullable=True))
    op.add_column("rescue_requests", sa.Column("staff_priority_level", sa.String(length=20), nullable=True))


def downgrade():
    op.drop_column("rescue_requests", "staff_priority_level")
    op.drop_column("rescue_requests", "assessment_reasons")
    op.drop_column("rescue_requests", "assessment_score")
