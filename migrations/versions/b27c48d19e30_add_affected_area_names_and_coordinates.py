"""Add map labels and coordinates to affected-area records.

Revision ID: b27c48d19e30
Revises: fa61b2c3d4e5
"""
from alembic import op
import sqlalchemy as sa


revision = "b27c48d19e30"
down_revision = "fa61b2c3d4e5"
branch_labels = None
depends_on = None


def upgrade():
    op.alter_column("affected_area_records", "area_id", existing_type=sa.Uuid(), nullable=True)
    op.add_column("affected_area_records", sa.Column("area_name", sa.String(length=160), nullable=True))
    op.add_column("affected_area_records", sa.Column("latitude", sa.Float(), nullable=True))
    op.add_column("affected_area_records", sa.Column("longitude", sa.Float(), nullable=True))


def downgrade():
    op.drop_column("affected_area_records", "longitude")
    op.drop_column("affected_area_records", "latitude")
    op.drop_column("affected_area_records", "area_name")
    op.alter_column("affected_area_records", "area_id", existing_type=sa.Uuid(), nullable=False)
