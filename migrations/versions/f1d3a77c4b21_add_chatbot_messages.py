"""Create chatbot session and message tables when they are missing.

Revision ID: f1d3a77c4b21
Revises: 3aae03360db1, b7a6d2e91340
"""
from alembic import op
import sqlalchemy as sa


revision = "f1d3a77c4b21"
down_revision = "b6c9d1e4a237"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    if not sa.inspect(bind).has_table("chatbot_sessions"):
        op.create_table(
            "chatbot_sessions",
            sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
            sa.Column("session_token_hash", sa.Text(), nullable=False),
            sa.Column("language", sa.String(length=10), nullable=False,
                      server_default="en"),
            sa.Column("started_at", sa.DateTime(timezone=True), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.Column("last_activity_at", sa.DateTime(timezone=True), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("session_token_hash"),
        )

    if not sa.inspect(bind).has_table("chatbot_messages"):
        op.create_table(
            "chatbot_messages",
            sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
            sa.Column("session_id", sa.Uuid(as_uuid=True), nullable=False),
            sa.Column("sender", sa.String(length=10), nullable=False),
            sa.Column("message_text", sa.Text(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.ForeignKeyConstraint(["session_id"], ["chatbot_sessions.id"]),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index(
            "ix_chatbot_messages_session_created",
            "chatbot_messages",
            ["session_id", "created_at"],
        )


def downgrade():
    # Preserve chatbot conversations when rolling back other app migrations.
    pass
