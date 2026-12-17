"""Track citizen ownership and retire report-level Verified status.

Revision ID: e7b4c19a2d60
Revises: d4f7a2c91b60
"""
from alembic import op
import sqlalchemy as sa


revision = "e7b4c19a2d60"
down_revision = "d4f7a2c91b60"
branch_labels = None
depends_on = None


def upgrade():
    columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("person_reports")}
    if "reporter_user_id" not in columns:
        op.add_column("person_reports", sa.Column("reporter_user_id", sa.Integer(), nullable=True))
        op.create_foreign_key(
            "fk_person_reports_reporter_user_id_users",
            "person_reports", "users", ["reporter_user_id"], ["id"],
        )

    # Old report-level Verified records go back to active review. The case's
    # separate public state remains as it was, except for the retired label.
    op.execute(sa.text("UPDATE person_reports SET report_status = 'PENDING' WHERE report_status = 'VERIFIED'"))
    op.execute(sa.text("UPDATE person_reports SET public_case_status = 'SEARCHING' WHERE public_case_status = 'VERIFIED'"))
    op.execute(sa.text("UPDATE person_report_matches SET match_status = 'IDENTITY_CHECKED' WHERE match_status = 'IDENTITY_VERIFIED'"))


def downgrade():
    # Keep ownership and normalized states so rolling back code cannot expose
    # reports as verified again or discard citizen ownership.
    pass
