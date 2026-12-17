"""Add verified alert workflow and affected district situation history.

Revision ID: c83d1f5a6b70
Revises: b27c48d19e30
"""
from alembic import op
import sqlalchemy as sa


revision = "c83d1f5a6b70"
down_revision = "b27c48d19e30"
branch_labels = None
depends_on = None


def upgrade():
    op.alter_column("app_disaster_alerts", "location", existing_type=sa.String(length=160), type_=sa.Text(), existing_nullable=False)
    op.add_column("app_disaster_alerts", sa.Column("source", sa.String(length=500), nullable=True))
    op.add_column("app_disaster_alerts", sa.Column("expires_at", sa.DateTime(), nullable=True))
    op.add_column("app_disaster_alerts", sa.Column("verified_at", sa.DateTime(), nullable=True))
    op.add_column("app_disaster_alerts", sa.Column("verified_by_id", sa.Integer(), nullable=True))
    op.create_foreign_key("fk_app_disaster_alerts_verified_by_users", "app_disaster_alerts", "users", ["verified_by_id"], ["id"], ondelete="SET NULL")
    # Preserve legacy alerts for staff review, but require a source and an explicit publish action.
    op.execute("UPDATE app_disaster_alerts SET verified_at = created_at, verified_by_id = created_by_id, status = 'verified', is_active = false WHERE status = 'published'")
    op.execute("UPDATE app_disaster_alerts SET status = 'cancelled' WHERE status = 'resolved'")

    op.create_table(
        "app_disaster_alert_areas",
        sa.Column("alert_id", sa.Integer(), nullable=False),
        sa.Column("area_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(["alert_id"], ["app_disaster_alerts.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["area_id"], ["administrative_areas.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("alert_id", "area_id"),
    )
    op.execute(sa.text("""
        INSERT INTO app_disaster_alert_areas (alert_id, area_id)
        SELECT DISTINCT alerts.id, areas.id
        FROM app_disaster_alerts AS alerts
        JOIN administrative_areas AS areas
          ON lower(alerts.location) LIKE '%' || lower(areas.area_name) || '%'
        WHERE areas.area_type = 'DISTRICT' OR areas.area_type IS NULL
        ON CONFLICT DO NOTHING
    """))

    op.add_column("affected_area_records", sa.Column("upazilas", sa.Text(), nullable=True))
    op.add_column("affected_area_records", sa.Column("affected_population", sa.Integer(), nullable=True))
    op.add_column("affected_area_records", sa.Column("disruptions", sa.Text(), nullable=True))
    op.execute("UPDATE affected_area_records SET severity = 'low' WHERE severity = 'information'")
    op.create_table(
        "affected_area_history",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("affected_area_id", sa.Integer(), nullable=False),
        sa.Column("severity", sa.String(length=20), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("upazilas", sa.Text(), nullable=True),
        sa.Column("affected_population", sa.Integer(), nullable=True),
        sa.Column("disruptions", sa.Text(), nullable=True),
        sa.Column("recorded_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.Column("recorded_by_id", sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(["affected_area_id"], ["affected_area_records.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["recorded_by_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_affected_area_history_recorded", "affected_area_history", ["affected_area_id", "recorded_at"], unique=False)
    op.execute(sa.text("""
        INSERT INTO affected_area_history
            (affected_area_id, severity, description, upazilas, affected_population, disruptions, recorded_at, recorded_by_id)
        SELECT id, severity, description, upazilas, affected_population, disruptions, updated_at, updated_by_id
        FROM affected_area_records
    """))


def downgrade():
    op.drop_index("ix_affected_area_history_recorded", table_name="affected_area_history")
    op.drop_table("affected_area_history")
    op.drop_column("affected_area_records", "disruptions")
    op.drop_column("affected_area_records", "affected_population")
    op.drop_column("affected_area_records", "upazilas")
    op.drop_table("app_disaster_alert_areas")
    op.drop_constraint("fk_app_disaster_alerts_verified_by_users", "app_disaster_alerts", type_="foreignkey")
    op.drop_column("app_disaster_alerts", "verified_by_id")
    op.drop_column("app_disaster_alerts", "verified_at")
    op.drop_column("app_disaster_alerts", "expires_at")
    op.drop_column("app_disaster_alerts", "source")
    op.alter_column("app_disaster_alerts", "location", existing_type=sa.Text(), type_=sa.String(length=160), existing_nullable=False)
