"""Fail closed before migration writes; errors never contain connection details."""

from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext, MigrationInfo
from alembic.util import CommandError
from sqlalchemy import MetaData, inspect, text
from sqlalchemy.engine import Connection, URL, make_url
from sqlalchemy.exc import ArgumentError

BASELINE_REVISION = "0001_existing_schema"
MIGRATION_SCHEMA = "public"
POSTGRESQL_DEFAULT_PORT = 5432


def validate_target(database_url: str, arguments: dict[str, str]) -> URL:
    try:
        url = make_url(database_url)
        matches = (
            url.drivername == "postgresql+psycopg"
            and bool(url.database)
            and bool(url.host)
            and not {
                "dbname",
                "service",
                "options",
                "host",
                "hostaddr",
                "port",
            }.intersection(url.query)
            and arguments.get("database") == url.database
            and arguments.get("host") == url.host
            and arguments.get("port") == str(url.port or POSTGRESQL_DEFAULT_PORT)
        )
    except ValueError, TypeError, ArgumentError:
        matches = False
    if not matches:
        raise CommandError(
            "Migration target rejected. Use an explicit postgresql+psycopg URL, "
            "no routing/search-path overrides, and independently confirm "
            "-x database=NAME -x host=HOST -x port=PORT."
        ) from None
    return url


def verify_connection(connection: Connection, url: URL) -> None:
    identity = connection.execute(
        text("SELECT current_database(), current_schema()")
    ).one()
    if identity != (url.database, MIGRATION_SCHEMA):
        raise CommandError("Connected database or schema does not match the target.")


def verify_baseline(
    connection: Connection, metadata: MetaData, schema: str = MIGRATION_SCHEMA
) -> None:
    """Read-only verification; never print differences that may contain defaults."""
    inspector = inspect(connection)
    tables = set(inspector.get_table_names()) - {"alembic_version"}
    if tables != set(metadata.tables):
        raise CommandError(
            "Baseline verification failed: unexpected or missing tables."
        )
    migration_context = MigrationContext.configure(
        connection, opts={"compare_type": True, "compare_server_default": True}
    )
    if compare_metadata(migration_context, metadata):
        raise CommandError(
            "Baseline verification failed: schema differs from baseline."
        )
    # Autogenerate does not reliably detect changes in primary/check constraints.
    for table in metadata.sorted_tables:
        primary_key = inspector.get_pk_constraint(table.name)["constrained_columns"]
        if (
            primary_key != [column.name for column in table.primary_key]
            or inspector.get_check_constraints(table.name)
            or inspector.get_foreign_keys(table.name)
        ):
            raise CommandError("Baseline verification failed: unexpected constraints.")
    # SERIAL generation must exist for users.id, but never for customers.customer_id.
    for table, column, needs_sequence in (
        ("users", "id", True),
        ("customers", "customer_id", False),
    ):
        sequence = connection.scalar(
            text("SELECT pg_get_serial_sequence(:table_name, :column_name)"),
            {"table_name": f"{schema}.{table}", "column_name": column},
        )
        reflected = next(c for c in inspector.get_columns(table) if c["name"] == column)
        has_serial_default = (reflected["default"] or "").startswith("nextval(")
        if bool(sequence) != needs_sequence or has_serial_default != needs_sequence:
            raise CommandError("Baseline verification failed: ID generation differs.")


def verify_stamp(
    step: MigrationInfo,
    initial_heads: tuple[str, ...],
    connection: Connection,
    metadata: MetaData,
) -> None:
    if not step.is_stamp:
        return
    if initial_heads or step.destination_revision_ids != (BASELINE_REVISION,):
        raise CommandError("Stamp is allowed only for initial baseline onboarding.")
    verify_baseline(connection, metadata)
