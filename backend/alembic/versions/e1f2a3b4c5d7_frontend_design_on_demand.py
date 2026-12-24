"""Make the frontend-design skill opt-in for implementation.

Revision ID: e1f2a3b4c5d7
Revises: d0e1f2a3b4c5
"""

from alembic import op


revision = "e1f2a3b4c5d7"
down_revision = "d0e1f2a3b4c5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "UPDATE pi_runtime_settings SET default_skills = default_skills - 'frontend-design' "
        "WHERE default_skills ? 'frontend-design'"
    )
    op.execute(
        "UPDATE agent_profiles SET default_skills = default_skills - 'frontend-design' "
        "WHERE name = 'plan' AND default_skills ? 'frontend-design'"
    )


def downgrade() -> None:
    # Keep skill preferences chosen since the upgrade.
    pass
