"""Route tasks through agent profiles instead of model overrides.

Revision ID: f7a8b9c0d1e2
Revises: e5f6a7b8c9d0
"""
from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "f7a8b9c0d1e2"
down_revision: str | None = "e5f6a7b8c9d0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Keep an explicit expert handoff, while discarding stale model choices.
    op.execute(
        """
        INSERT INTO events (task_id, type, payload, created_at)
        SELECT task.id, 'escalation.agent_selected',
               jsonb_build_object('profile_id', expert.id, 'profile', expert.name,
                                  'migrated_from', previous.sequence),
               previous.created_at
        FROM tasks AS task
        JOIN LATERAL (
            SELECT sequence, payload, created_at FROM events
            WHERE task_id = task.id AND type = 'escalation.model_upgraded'
            ORDER BY sequence DESC LIMIT 1
        ) AS previous ON true
        JOIN agent_profiles AS expert ON expert.name = 'coder-expert'
        WHERE previous.payload->>'profile' = expert.name
          AND previous.payload->>'available_model_id' = task.available_model_id::text
          AND NOT EXISTS (
              SELECT 1 FROM events AS reset
              WHERE reset.task_id = task.id AND reset.sequence > previous.sequence
                AND reset.type IN ('planning.technical.slice_advanced',
                                   'planning.technical.completed', 'task.retry.started',
                                   'task.rework.started', 'task.technical_replan.requested')
          )
        """
    )
    op.drop_constraint("fk_tasks_available_model_id", "tasks", type_="foreignkey")
    op.drop_column("tasks", "available_model_id")


def downgrade() -> None:
    op.add_column("tasks", sa.Column("available_model_id", sa.Integer(), nullable=True))
    op.create_foreign_key(
        "fk_tasks_available_model_id", "tasks", "available_models",
        ["available_model_id"], ["id"], ondelete="RESTRICT",
    )
