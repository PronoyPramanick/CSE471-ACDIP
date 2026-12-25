"""Restore the merge revision already recorded by the shared database.

Revision ID: 8d31c4a7f209
Revises: f2a8c61d904e, f91e2b7c6d40

The database is already stamped at this revision. The source migration was
missing from this checkout, so this file restores the merge point between the
two migration branches present in the repository.
"""

revision = "8d31c4a7f209"
down_revision = ("f2a8c61d904e", "f91e2b7c6d40")
branch_labels = None
depends_on = None


def upgrade():
    pass


def downgrade():
    pass
