"""Add a separate approved-volunteer assignment to rescue requests.

Revision ID: c8d41b6a902e
Revises: 8d31c4a7f209
"""
from alembic import op
import sqlalchemy as sa


revision = "c8d41b6a902e"
down_revision = "8d31c4a7f209"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    columns = {column["name"] for column in sa.inspect(bind).get_columns("rescue_requests")}
    if "assigned_volunteer_id" not in columns:
        op.add_column(
            "rescue_requests",
            sa.Column("assigned_volunteer_id", sa.Uuid(), nullable=True),
        )
        op.create_foreign_key(
            "fk_rescue_requests_assigned_volunteer_id_volunteer_applications",
            "rescue_requests",
            "volunteer_applications",
            ["assigned_volunteer_id"],
            ["id"],
        )


def downgrade():
    bind = op.get_bind()
    columns = {column["name"] for column in sa.inspect(bind).get_columns("rescue_requests")}
    if "assigned_volunteer_id" in columns:
        constraints = sa.inspect(bind).get_foreign_keys("rescue_requests")
        constraint_name = "fk_rescue_requests_assigned_volunteer_id_volunteer_applications"
        if any(item.get("name") == constraint_name for item in constraints):
            op.drop_constraint(constraint_name, "rescue_requests", type_="foreignkey")
        op.drop_column("rescue_requests", "assigned_volunteer_id")
