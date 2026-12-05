"""Retire Superpowers assignments without deleting historical package artifacts."""
from alembic import op

revision = "c0d1e2f3a4b5"
down_revision = "b9c0d1e2f3a4"
branch_labels = None
depends_on = None

RETIRED = "('superpowers', 'carlo-superpowers', 'git:github.com/obra/superpowers', 'git:github.com/matteogaito/carlo-superpowers')"


def upgrade() -> None:
    op.execute(f"""
        DELETE FROM agent_profile_packages
        WHERE package_id IN (
            SELECT id FROM pi_packages WHERE identity IN {RETIRED} OR source IN {RETIRED}
        )
    """)
    for table in ("agent_profiles", "pi_runtime_settings"):
        op.execute(f"""
            UPDATE {table} SET default_packages = (
                SELECT coalesce(jsonb_agg(value ORDER BY position), '[]'::jsonb)
                FROM jsonb_array_elements_text(default_packages) WITH ORDINALITY AS items(value, position)
                WHERE value NOT IN {RETIRED}
                  AND value NOT IN (
                      SELECT identity FROM pi_packages WHERE identity IN {RETIRED} OR source IN {RETIRED}
                  )
            )
        """)
    op.execute(f"""
        UPDATE pi_packages SET enabled = false, is_default = false
        WHERE identity IN {RETIRED} OR source IN {RETIRED}
    """)
    op.alter_column("pi_runtime_settings", "default_packages", server_default="[\"ponytail\"]")


def downgrade() -> None:
    # Removed user assignments cannot be reconstructed; never re-enable packages implicitly.
    op.alter_column("pi_runtime_settings", "default_packages", server_default="[\"superpowers\", \"ponytail\"]")
