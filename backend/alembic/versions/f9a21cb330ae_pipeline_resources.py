"""Add the encrypted pipeline resource inventory."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "f9a21cb330ae"
down_revision = "e1f2a3b4c5d7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "pipeline_resources",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("name", sa.String(100), unique=True, nullable=False),
        sa.Column("kind", sa.String(24), nullable=False),
        sa.Column("properties", JSONB(), nullable=False),
        sa.Column("ciphertext", sa.LargeBinary()),
        sa.Column("nonce", sa.LargeBinary()),
        sa.Column("is_default", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("uq_pipeline_default", "pipeline_resources", ["kind"],
                    unique=True, postgresql_where=sa.text("is_default"))


def downgrade() -> None:
    op.drop_table("pipeline_resources")
