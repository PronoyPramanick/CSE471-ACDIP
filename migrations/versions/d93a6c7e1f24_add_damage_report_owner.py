"""Track ownership for citizen damage report updates.

Revision ID: d93a6c7e1f24
Revises: c83d1f5a6b70
"""
from alembic import op
import sqlalchemy as sa


revision = "d93a6c7e1f24"
down_revision = "c83d1f5a6b70"
branch_labels = None
depends_on = None


def upgrade():
    columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("damage_reports")}
    if "reporter_user_id" not in columns:
        op.add_column("damage_reports", sa.Column("reporter_user_id", sa.Integer(), nullable=True))
        op.create_foreign_key(
            "fk_damage_reports_reporter_user_id_users",
            "damage_reports", "users", ["reporter_user_id"], ["id"],
        )


def downgrade():
    # Keep ownership data if application code is rolled back.
    pass
