"""Add an interactive profile for planning and implementation.

Revision ID: d0e1f2a3b4c5
Revises: c0d1e2f3a4b5
"""

from alembic import op


revision = "d0e1f2a3b4c5"
down_revision = "c0d1e2f3a4b5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        INSERT INTO agent_profiles (
            name, provider, effort, permissions, default_skills, default_packages,
            context_policy, execution_policy, active, available_model_id
        )
        SELECT 'complete', 'pi',
               CASE WHEN plan.available_model_id IS NOT NULL THEN plan.effort ELSE implementation.effort END,
               implementation.permissions, '[]'::jsonb,
               implementation.default_packages || COALESCE(plan.default_packages, '[]'::jsonb),
               CASE WHEN plan.available_model_id IS NOT NULL THEN plan.context_policy ELSE implementation.context_policy END,
               implementation.execution_policy, true,
               COALESCE(plan.available_model_id, implementation.available_model_id)
        FROM agent_profiles AS implementation
        LEFT JOIN agent_profiles AS plan ON plan.name = 'plan'
        WHERE implementation.name = 'implementation'
        ON CONFLICT (name) DO NOTHING
        """
    )
    op.execute(
        """
        INSERT INTO agent_profile_packages (agent_profile_id, package_id)
        SELECT complete.id, assignments.package_id
        FROM agent_profiles AS complete
        JOIN agent_profiles AS source ON source.name IN ('plan', 'implementation')
        JOIN agent_profile_packages AS assignments ON assignments.agent_profile_id = source.id
        WHERE complete.name = 'complete'
        ON CONFLICT DO NOTHING
        """
    )


def downgrade() -> None:
    op.execute("DELETE FROM agent_profiles WHERE name = 'complete'")
