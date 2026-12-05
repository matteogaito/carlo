import importlib.util
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, text


def test_retirement_preserves_other_packages_profiles_and_historical_evidence():
    path = Path(__file__).parents[1] / "alembic/versions/c0d1e2f3a4b5_retire_superpowers.py"
    spec = importlib.util.spec_from_file_location("retire_superpowers", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    engine = create_engine("postgresql+psycopg:///carlo_test")
    try:
        with engine.begin() as connection:
            statements = [
                "CREATE TEMP TABLE pi_packages (id integer PRIMARY KEY, identity text, source text, enabled boolean, is_default boolean, active_version text, active_artifact_path text) ON COMMIT DROP",
                "CREATE TEMP TABLE agent_profiles (id integer PRIMARY KEY, name text, default_packages jsonb, default_skills jsonb, available_model_id integer) ON COMMIT DROP",
                "CREATE TEMP TABLE pi_runtime_settings (id integer PRIMARY KEY, default_packages jsonb DEFAULT '[\"superpowers\",\"ponytail\"]') ON COMMIT DROP",
                "CREATE TEMP TABLE agent_profile_packages (agent_profile_id integer, package_id integer) ON COMMIT DROP",
                "CREATE TEMP TABLE events (payload jsonb) ON COMMIT DROP",
                """INSERT INTO pi_packages VALUES
                    (1, 'superpowers', 'git:github.com/obra/superpowers', true, false, 'old-version', '/retained/original'),
                    (2, 'git:github.com/matteogaito/carlo-superpowers', 'git:github.com/matteogaito/carlo-superpowers', true, true, 'fork-version', '/retained/fork'),
                    (3, 'ponytail', 'npm:ponytail', true, true, 'kept', '/retained/ponytail'),
                    (4, 'custom', 'git:github.com/example/custom', false, false, 'custom', '/retained/custom')""",
                """INSERT INTO agent_profiles VALUES
                    (1, 'plan', '["superpowers","ponytail","custom"]', '["carlo-planning"]', 42),
                    (2, 'implementation', '["git:github.com/matteogaito/carlo-superpowers","custom","ponytail"]', '["carlo-runtime"]', 99)""",
                """INSERT INTO pi_runtime_settings VALUES (1, '["custom","superpowers","git:github.com/matteogaito/carlo-superpowers","ponytail"]')""",
                "INSERT INTO agent_profile_packages VALUES (1, 1), (2, 2), (1, 3), (2, 4)",
                """INSERT INTO events VALUES ('{"packages":{"superpowers":"old-version"},"profile":"implementation"}')""",
            ]
            for statement in statements:
                connection.execute(text(statement))
            historical = connection.execute(text("SELECT payload FROM events")).scalar_one()
            with Operations.context(MigrationContext.configure(connection)):
                migration.upgrade()
                migration.upgrade()  # Safe if an operator repeats the retirement.
            assert connection.execute(text("SELECT id, enabled, is_default, active_version, active_artifact_path FROM pi_packages ORDER BY id")).all() == [
                (1, False, False, "old-version", "/retained/original"),
                (2, False, False, "fork-version", "/retained/fork"),
                (3, True, True, "kept", "/retained/ponytail"),
                (4, False, False, "custom", "/retained/custom"),
            ]
            assert connection.execute(text("SELECT name, default_packages, default_skills, available_model_id FROM agent_profiles ORDER BY id")).all() == [
                ("plan", ["ponytail", "custom"], ["carlo-planning"], 42),
                ("implementation", ["custom", "ponytail"], ["carlo-runtime"], 99),
            ]
            assert connection.execute(text("SELECT * FROM agent_profile_packages ORDER BY agent_profile_id")).all() == [(1, 3), (2, 4)]
            assert connection.execute(text("SELECT default_packages FROM pi_runtime_settings")).scalar_one() == ["custom", "ponytail"]
            connection.execute(text("INSERT INTO pi_runtime_settings (id) VALUES (2)"))
            assert connection.execute(text("SELECT default_packages FROM pi_runtime_settings WHERE id=2")).scalar_one() == ["ponytail"]
            with Operations.context(MigrationContext.configure(connection)):
                migration.downgrade()
            assert connection.execute(text("SELECT payload FROM events")).scalar_one() == historical
            assert connection.execute(text("SELECT enabled FROM pi_packages WHERE id=2")).scalar_one() is False
    finally:
        engine.dispose()
