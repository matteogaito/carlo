"""Rename the diagnostic profile while preserving its configuration and references.

Revision ID: b9c0d1e2f3a4
Revises: a8b9c0d1e2f3
"""
from alembic import op

revision = "b9c0d1e2f3a4"
down_revision = "a8b9c0d1e2f3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("UPDATE agent_profiles SET name = 'advisor' WHERE name = 'escalation'")


def downgrade() -> None:
    op.execute("UPDATE agent_profiles SET name = 'escalation' WHERE name = 'advisor'")
