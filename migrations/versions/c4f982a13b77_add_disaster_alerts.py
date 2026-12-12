"""Add app dashboard disaster alerts

Revision ID: c4f982a13b77
Revises: a18c43d90f12
Create Date: 2026-12-10

"""
from alembic import op
import sqlalchemy as sa


revision = "c4f982a13b77"
down_revision = "a18c43d90f12"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "app_disaster_alerts",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(length=160), nullable=False),
        sa.Column("category", sa.String(length=40), nullable=False),
        sa.Column("severity", sa.String(length=20), nullable=False),
        sa.Column("location", sa.String(length=160), nullable=False),
        sa.Column("details", sa.Text(), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("created_by_id", sa.Integer(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column("resolved_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(
            ["created_by_id"], ["users.id"], ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_app_disaster_alerts_active_created",
        "app_disaster_alerts",
        ["is_active", "created_at"],
        unique=False,
    )


def downgrade():
    op.drop_index(
        "ix_app_disaster_alerts_active_created", table_name="app_disaster_alerts"
    )
    op.drop_table("app_disaster_alerts")
