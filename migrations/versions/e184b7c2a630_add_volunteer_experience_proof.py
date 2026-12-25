"""Add previous work experience and private proof to volunteer applications.

Revision ID: e184b7c2a630
Revises: c8d41b6a902e
Create Date: 2026-12-25
"""
from alembic import op
import sqlalchemy as sa


revision = "e184b7c2a630"
down_revision = "c8d41b6a902e"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "volunteer_applications",
        sa.Column("previous_experience", sa.Text(), nullable=True),
    )
    op.add_column(
        "volunteer_applications",
        sa.Column("experience_proof_pdf", sa.String(length=255), nullable=True),
    )


def downgrade():
    op.drop_column("volunteer_applications", "experience_proof_pdf")
    op.drop_column("volunteer_applications", "previous_experience")
