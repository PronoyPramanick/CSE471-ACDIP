"""Compatibility marker for the corrected ERD schema already in Neon.

Revision ID: b6c9d1e4a237
Revises: 3aae03360db1, b7a6d2e91340

The shared database already contains the corrected ERD tables. This marker
allows local Alembic history to recognize its recorded revision without
recreating or modifying those tables.
"""

revision = "b6c9d1e4a237"
down_revision = ("3aae03360db1", "b7a6d2e91340")
branch_labels = None
depends_on = None


def upgrade():
    pass


def downgrade():
    pass
