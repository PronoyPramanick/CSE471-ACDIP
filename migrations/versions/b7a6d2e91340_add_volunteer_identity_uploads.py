"""Add private identification and photo uploads to volunteer applications.

Revision ID: b7a6d2e91340
Revises: c4f982a13b77
Create Date: 2026-12-13
"""
from alembic import op
import sqlalchemy as sa


revision = "b7a6d2e91340"
down_revision = "c4f982a13b77"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("volunteer_applications", sa.Column("identification_type", sa.String(length=30)))
    op.add_column("volunteer_applications", sa.Column("identification_pdf", sa.String(length=255)))
    op.add_column("volunteer_applications", sa.Column("profile_photo", sa.String(length=255)))


def downgrade():
    op.drop_column("volunteer_applications", "profile_photo")
    op.drop_column("volunteer_applications", "identification_pdf")
    op.drop_column("volunteer_applications", "identification_type")
