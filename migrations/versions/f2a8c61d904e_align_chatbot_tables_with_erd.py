"""Align chatbot tables with the corrected PostgreSQL ERD.

Revision ID: f2a8c61d904e
Revises: f1d3a77c4b21
"""
import hashlib
import uuid

from alembic import op
import sqlalchemy as sa


revision = "f2a8c61d904e"
down_revision = "f1d3a77c4b21"
branch_labels = None
depends_on = None


def _create_sessions(bind):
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


def _create_messages():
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


def upgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    _create_sessions(bind)

    if not inspector.has_table("chatbot_messages"):
        _create_messages()
        return

    columns = {column["name"]: column for column in inspector.get_columns("chatbot_messages")}
    session_type = str(columns["session_id"]["type"]).upper()
    if "UUID" in session_type:
        return

    # The earlier migration used a text session token directly. Preserve those
    # conversations while moving them to the ERD's UUID/FK structure.
    legacy_name = "chatbot_messages_legacy_f1"
    if inspector.has_table(legacy_name):
        raise RuntimeError(f"Refusing to replace existing {legacy_name} table.")
    for index in inspector.get_indexes("chatbot_messages"):
        op.drop_index(index["name"], table_name="chatbot_messages")
    op.rename_table("chatbot_messages", legacy_name)
    _create_messages()

    metadata = sa.MetaData()
    old_messages = sa.Table(legacy_name, metadata, autoload_with=bind)
    new_sessions = sa.Table("chatbot_sessions", sa.MetaData(), autoload_with=bind)
    new_messages = sa.Table("chatbot_messages", sa.MetaData(), autoload_with=bind)
    old_rows = bind.execute(sa.select(old_messages).order_by(old_messages.c.created_at)).mappings().all()

    session_ids = {}
    session_times = {}
    for row in old_rows:
        token = row["session_id"]
        if token not in session_ids:
            session_ids[token] = uuid.uuid4()
            session_times[token] = [row["created_at"], row["created_at"]]
        else:
            session_times[token][1] = row["created_at"]

    if session_ids:
        bind.execute(sa.insert(new_sessions), [
            {
                "id": session_ids[token],
                "session_token_hash": hashlib.sha256(token.encode("utf-8")).hexdigest(),
                "language": "en",
                "started_at": times[0],
                "last_activity_at": times[1],
            }
            for token, times in session_times.items()
        ])
        bind.execute(sa.insert(new_messages), [
            {
                "id": uuid.uuid4(),
                "session_id": session_ids[row["session_id"]],
                "sender": row["sender"][:10],
                "message_text": row["message_text"],
                "created_at": row["created_at"],
            }
            for row in old_rows
        ])

    op.drop_table(legacy_name)


def downgrade():
    # Preserve sessions and conversation history during unrelated rollbacks.
    pass
