"""Store global development and deployment standards."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "a20a94f6cb21"
down_revision = "f9a21cb330ae"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("pi_runtime_settings", sa.Column("standards", JSONB(), nullable=False, server_default="{}"))
    # The original pipeline migration omitted TimestampMixin's server defaults.
    for column in ("created_at", "updated_at"):
        op.alter_column("pipeline_resources", column, server_default=sa.func.now())


def downgrade() -> None:
    for column in ("created_at", "updated_at"):
        op.alter_column("pipeline_resources", column, server_default=None)
    op.drop_column("pi_runtime_settings", "standards")
