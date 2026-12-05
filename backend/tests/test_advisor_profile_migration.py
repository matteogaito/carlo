import importlib.util
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError


def advisor_migration():
    path = Path(__file__).parents[1] / "alembic/versions/b9c0d1e2f3a4_advisor_profile.py"
    spec = importlib.util.spec_from_file_location("advisor_profile_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    return migration


def test_advisor_rename_preserves_profile_configuration_references_and_history() -> None:
    migration = advisor_migration()
    assert migration.down_revision == "a8b9c0d1e2f3"
    engine = create_engine("postgresql+psycopg:///carlo_test")
    try:
        with engine.begin() as connection:
            connection.execute(text("""
                CREATE TEMP TABLE agent_profiles (
                    id integer PRIMARY KEY, name text UNIQUE, provider text, effort text,
                    permissions jsonb, default_skills jsonb, default_packages jsonb,
                    context_policy jsonb, execution_policy jsonb, active boolean,
                    available_model_id integer, created_at timestamptz, updated_at timestamptz
                ) ON COMMIT DROP
            """))
            connection.execute(text("""
                INSERT INTO agent_profiles VALUES (
                    8, 'escalation', 'pi', 'high', '{"tools":["read"]}',
                    '["carlo-runtime"]', '["npm:custom"]', '{"reserve_tokens": 8192}',
                    '{"max_attempts": 1,"max_cost_usd":"3.00"}', false, 651,
                    '2026-01-01 00:00:00+00', '2026-02-01 00:00:00+00'
                ), (
                    9, 'implementation', 'pi', NULL, '{}', '[]', '[]', '{}', '{}',
                    true, 500, '2026-01-01 00:00:00+00', '2026-02-01 00:00:00+00'
                )
            """))
            connection.execute(text("""
                CREATE TEMP TABLE profile_references (
                    task_profile_id integer REFERENCES agent_profiles(id),
                    attempt_profile_id integer REFERENCES agent_profiles(id),
                    discovery_profile_id integer REFERENCES agent_profiles(id),
                    package_profile_id integer REFERENCES agent_profiles(id),
                    historical_event jsonb
                ) ON COMMIT DROP
            """))
            connection.execute(text("""
                INSERT INTO profile_references VALUES
                    (8, 8, 8, 8, '{"profile":"escalation","profile_id": 8}')
            """))
            rows = lambda: connection.execute(text(
                "SELECT to_jsonb(agent_profiles) FROM agent_profiles ORDER BY id"
            )).scalars().all()
            before = rows()
            references = connection.execute(text("SELECT * FROM profile_references")).all()
            with Operations.context(MigrationContext.configure(connection)):
                migration.upgrade()
            assert rows() == [{**before[0], "name": "advisor"}, before[1]]
            assert connection.execute(text("SELECT * FROM profile_references")).all() == references
            with Operations.context(MigrationContext.configure(connection)):
                migration.downgrade()
            assert rows() == before
    finally:
        engine.dispose()


@pytest.mark.parametrize("operation", ["upgrade", "downgrade"])
def test_advisor_rename_rejects_existing_destination_profile(operation: str) -> None:
    migration = advisor_migration()
    engine = create_engine("postgresql+psycopg:///carlo_test")
    try:
        with engine.begin() as connection:
            connection.execute(text(
                "CREATE TEMP TABLE agent_profiles (id integer PRIMARY KEY, name text UNIQUE) ON COMMIT DROP"
            ))
            connection.execute(text(
                "INSERT INTO agent_profiles VALUES (8, 'escalation'), (9, 'advisor')"
            ))
            with pytest.raises(IntegrityError), connection.begin_nested():
                with Operations.context(MigrationContext.configure(connection)):
                    getattr(migration, operation)()
            assert connection.execute(text(
                "SELECT id, name FROM agent_profiles ORDER BY id"
            )).all() == [(8, "escalation"), (9, "advisor")]
    finally:
        engine.dispose()
