"""Add official Volunteer IDs and email delivery diagnostics.

Revision ID: a94f05d87c31
Revises: b7c42a18e603
"""
from datetime import datetime
import secrets

from alembic import op
import sqlalchemy as sa


revision = "a94f05d87c31"
down_revision = "b7c42a18e603"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "volunteer_applications",
        sa.Column("official_volunteer_id", sa.String(length=32), nullable=True),
    )
    op.create_unique_constraint(
        "uq_volunteer_applications_official_id",
        "volunteer_applications",
        ["official_volunteer_id"],
    )
    op.add_column(
        "notification_logs",
        sa.Column("delivery_error", sa.Text(), nullable=True),
    )

    bind = op.get_bind()
    rows = bind.execute(sa.text(
        "SELECT id FROM volunteer_applications "
        "WHERE application_status = 'APPROVED' AND official_volunteer_id IS NULL"
    )).fetchall()
    year = datetime.now().year
    for (application_id,) in rows:
        while True:
            volunteer_id = f"SUR-VOL-{year}-{secrets.token_hex(4).upper()}"
            exists = bind.execute(sa.text(
                "SELECT 1 FROM volunteer_applications WHERE official_volunteer_id = :value"
            ), {"value": volunteer_id}).first()
            if not exists:
                break
        bind.execute(sa.text(
            "UPDATE volunteer_applications SET official_volunteer_id = :value WHERE id = :id"
        ), {"value": volunteer_id, "id": application_id})


def downgrade():
    op.drop_column("notification_logs", "delivery_error")
    op.drop_constraint(
        "uq_volunteer_applications_official_id",
        "volunteer_applications",
        type_="unique",
    )
    op.drop_column("volunteer_applications", "official_volunteer_id")
