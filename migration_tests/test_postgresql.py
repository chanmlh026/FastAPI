"""PostgreSQL checks use verified test identity and rollback every DDL change."""

import os
from types import SimpleNamespace
from uuid import uuid4

import pytest
from alembic import command
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from alembic.util import CommandError
from dotenv import load_dotenv
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import get_environment
from migrations.safety import (
    BASELINE_REVISION,
    POSTGRESQL_DEFAULT_PORT,
    verify_baseline,
    verify_connection,
)
from migration_tests.test_migrations import baseline, migration_config
from tests.database_safety import validate_database_urls


@pytest.fixture
def connection():
    load_dotenv(".env.test")
    test_url = os.environ.get("MIGRATION_TEST_DATABASE_URL") or os.environ.get(
        "TEST_DATABASE_URL"
    )
    if not test_url:
        pytest.skip("Dedicated TEST_DATABASE_URL is not configured.")
    validate_database_urls(test_url, get_environment().database_url)
    engine = create_engine(test_url, hide_parameters=True)
    try:
        with engine.connect() as connection:
            verify_connection(connection, make_url(test_url))
            try:
                yield connection
            finally:
                connection.rollback()
    except SQLAlchemyError:
        pytest.fail(
            "Isolated PostgreSQL migration check failed; connection details withheld.",
            pytrace=False,
        )
    finally:
        engine.dispose()


@pytest.fixture
def fresh_schema(connection):
    schema = "migration_test_" + uuid4().hex
    # Identifier is generated locally; no user input or connection values enter SQL.
    connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
    connection.exec_driver_sql(f'SET LOCAL search_path TO "{schema}"')
    return schema


def test_fresh_baseline_matches_models_and_preserves_rows(connection, fresh_schema):
    context = MigrationContext.configure(connection)
    with Operations.context(context):
        baseline.upgrade()
    verify_baseline(connection, baseline.baseline_metadata(), schema=fresh_schema)
    connection.execute(text("INSERT INTO customers VALUES (101, 'Preserved customer')"))
    connection.execute(
        text(
            "INSERT INTO users (email, password_hash) VALUES ('keep@example.com', 'test-hash')"
        )
    )
    verify_baseline(connection, baseline.baseline_metadata(), schema=fresh_schema)
    assert connection.scalar(text("SELECT count(*) FROM customers")) == 1
    assert connection.scalar(text("SELECT is_active FROM users")) is True
    assert inspect(connection).get_columns("users")[0]["default"].startswith("nextval(")


@pytest.mark.parametrize(
    "alteration",
    [
        "ALTER TABLE customers ADD COLUMN extra TEXT",
        "DROP INDEX uq_users_email_lower",
        "ALTER TABLE users ALTER COLUMN is_active DROP DEFAULT",
        "ALTER TABLE customers ADD CHECK (customer_id > 0)",
        "ALTER TABLE customers DROP CONSTRAINT customers_pkey",
        "ALTER TABLE users ALTER COLUMN id DROP DEFAULT",
    ],
)
def test_schema_drift_blocks_onboarding(connection, fresh_schema, alteration):
    with Operations.context(MigrationContext.configure(connection)):
        baseline.upgrade()
    connection.exec_driver_sql(alteration)
    with pytest.raises(CommandError, match="Baseline verification failed"):
        verify_baseline(connection, baseline.baseline_metadata(), schema=fresh_schema)


def test_empty_schema_cannot_be_stamped(connection, fresh_schema):
    with pytest.raises(CommandError, match="missing tables"):
        verify_baseline(connection, baseline.baseline_metadata(), schema=fresh_schema)


def config_for_connection(connection, monkeypatch):
    url = connection.engine.url
    monkeypatch.setattr(
        get_environment(), "database_url", url.render_as_string(hide_password=False)
    )
    config = migration_config()
    config.attributes["connection"] = connection
    config.cmd_opts = SimpleNamespace(
        x=[
            f"database={url.database}",
            f"host={url.host}",
            f"port={url.port or POSTGRESQL_DEFAULT_PORT}",
        ]
    )
    return config


def test_existing_database_stamp_is_transactional_and_keeps_data(
    connection, monkeypatch
):
    if "alembic_version" in inspect(connection).get_table_names():
        pytest.skip("Onboarding check requires an unversioned dedicated test DB.")
    config = config_for_connection(connection, monkeypatch)
    original_rows = {
        "customers": "SELECT customer_id, name FROM customers ORDER BY customer_id",
        "users": "SELECT id, email, password_hash, is_active, created_at FROM users ORDER BY id",
    }
    before = {
        table: connection.execute(text(query)).all()
        for table, query in original_rows.items()
    }
    command.stamp(config, BASELINE_REVISION)
    assert (
        connection.scalar(text("SELECT version_num FROM alembic_version"))
        == BASELINE_REVISION
    )
    command.upgrade(config, "head")
    command.check(config)
    for table, rows in before.items():
        assert connection.execute(text(original_rows[table])).all() == rows
    assert (
        connection.scalar(
            text(
                "SELECT count(*) FROM users WHERE role <> 'employee' OR approval_status <> 'approved'"
            )
        )
        == 0
    )
    connection.rollback()
    assert "alembic_version" not in inspect(connection).get_table_names()


def test_rejected_stamp_rolls_back_version_table(connection, monkeypatch):
    if "alembic_version" in inspect(connection).get_table_names():
        pytest.skip("Onboarding check requires an unversioned dedicated test DB.")
    config = config_for_connection(connection, monkeypatch)
    # Transactional DDL changes only this connection and is rolled back by fixture.
    connection.exec_driver_sql("ALTER TABLE customers ADD COLUMN migration_drift TEXT")
    with pytest.raises(CommandError, match="Baseline verification failed"):
        command.stamp(config, BASELINE_REVISION)
    assert "alembic_version" not in inspect(connection).get_table_names()


def test_wrong_target_is_rejected_before_ddl(connection, monkeypatch):
    tables_before = inspect(connection).get_table_names()
    config = config_for_connection(connection, monkeypatch)
    config.cmd_opts.x = ["database=wrong", "host=localhost", "port=5432"]
    with pytest.raises(CommandError, match="target rejected"):
        command.stamp(config, BASELINE_REVISION)
    assert inspect(connection).get_table_names() == tables_before


def test_purge_cannot_erase_version_history(connection, monkeypatch):
    config = config_for_connection(connection, monkeypatch)
    tables_before = inspect(connection).get_table_names()
    with pytest.raises(CommandError, match="purge is disabled"):
        command.stamp(config, BASELINE_REVISION, purge=True)
    assert inspect(connection).get_table_names() == tables_before
