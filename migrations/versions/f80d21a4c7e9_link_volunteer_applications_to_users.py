"""Link applications to the account that submitted them.

Revision ID: f80d21a4c7e9
Revises: d8e5b731a4c2
"""
from alembic import op
import sqlalchemy as sa


revision = "f80d21a4c7e9"
down_revision = "d8e5b731a4c2"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "volunteer_applications",
        sa.Column("applicant_user_id", sa.Integer(), nullable=True),
    )
    op.create_foreign_key(
        "fk_volunteer_applications_applicant_user_id_users",
        "volunteer_applications",
        "users",
        ["applicant_user_id"],
        ["id"],
    )
    op.execute(sa.text(
        "UPDATE volunteer_applications AS application "
        "SET applicant_user_id = users.id "
        "FROM users "
        "WHERE application.applicant_user_id IS NULL "
        "AND lower(application.email) = lower(users.email)"
    ))


def downgrade():
    op.drop_constraint(
        "fk_volunteer_applications_applicant_user_id_users",
        "volunteer_applications",
        type_="foreignkey",
    )
    op.drop_column("volunteer_applications", "applicant_user_id")
