"""Add lifecycle fields to alerts and independent affected-area records.

Revision ID: fa61b2c3d4e5
Revises: e7b4c19a2d60
"""
from alembic import op
import sqlalchemy as sa


revision = "fa61b2c3d4e5"
down_revision = "e7b4c19a2d60"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("app_disaster_alerts", sa.Column("status", sa.String(length=20), nullable=False, server_default="published"))
    op.add_column("app_disaster_alerts", sa.Column("published_at", sa.DateTime(), nullable=True))
    op.execute("UPDATE app_disaster_alerts SET status = CASE WHEN is_active THEN 'published' ELSE 'resolved' END")
    op.execute("UPDATE app_disaster_alerts SET published_at = created_at WHERE status = 'published'")
    op.create_index("ix_app_disaster_alerts_status_published", "app_disaster_alerts", ["status", "published_at"], unique=False)
    op.create_table(
        "affected_area_records",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("area_id", sa.Uuid(), nullable=False),
        sa.Column("disaster_type", sa.String(length=40), nullable=False),
        sa.Column("severity", sa.String(length=20), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.Column("updated_by_id", sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(["area_id"], ["administrative_areas.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["updated_by_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_affected_area_records_area_type", "affected_area_records", ["area_id", "disaster_type"], unique=False)


def downgrade():
    op.drop_index("ix_affected_area_records_area_type", table_name="affected_area_records")
    op.drop_table("affected_area_records")
    op.drop_index("ix_app_disaster_alerts_status_published", table_name="app_disaster_alerts")
    op.drop_column("app_disaster_alerts", "published_at")
    op.drop_column("app_disaster_alerts", "status")
