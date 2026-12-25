"""Add in-kind donation offers submitted by citizens.

Revision ID: f91e2b7c6d40
Revises: f80d21a4c7e9
"""
from alembic import op
import sqlalchemy as sa


revision = "f91e2b7c6d40"
down_revision = "f80d21a4c7e9"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "donation_offers",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("donor_user_id", sa.Integer(), nullable=False),
        sa.Column("item_type", sa.String(length=150), nullable=False),
        sa.Column("quantity", sa.Numeric(12, 3), nullable=False),
        sa.Column("unit_name", sa.String(length=40), nullable=False),
        sa.Column("available_date", sa.Date(), nullable=False),
        sa.Column("donor_name", sa.String(length=100), nullable=False),
        sa.Column("donor_contact", sa.String(length=100), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False,
                  server_default="PENDING"),
        sa.Column("staff_notes", sa.Text(), nullable=True),
        sa.Column("reviewed_by", sa.Uuid(), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.CheckConstraint("quantity > 0", name="ck_donation_offers_positive_quantity"),
        sa.CheckConstraint("status IN ('PENDING', 'ACCEPTED', 'DECLINED')",
                           name="ck_donation_offers_status"),
        sa.ForeignKeyConstraint(["donor_user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["reviewed_by"], ["staff_users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_donation_offers_donor_created", "donation_offers",
                    ["donor_user_id", "created_at"])


def downgrade():
    op.drop_index("ix_donation_offers_donor_created", table_name="donation_offers")
    op.drop_table("donation_offers")
