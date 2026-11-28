"""Use application settings and synchronous metadata without startup DDL."""

from importlib import import_module

from alembic import context
from alembic.util import CommandError
from sqlalchemy import create_engine, pool
from sqlalchemy.engine import Connection, URL
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import get_environment
from app.auth.models import UserModel  # noqa: F401 -- registers metadata
from app.customers.models import CustomerModel  # noqa: F401
from app.db.database import Base
from migrations.safety import validate_target, verify_connection, verify_stamp

target_metadata = Base.metadata
baseline_metadata = import_module(
    "migrations.versions.0001_existing_schema"
).baseline_metadata()


def run_on_connection(connection: Connection, url: URL) -> None:
    # Programmatic callers may own an outer transaction (e.g. rollback-only tests).
    transaction = (
        connection.begin_nested() if connection.in_transaction() else connection.begin()
    )
    with transaction:
        verify_connection(connection, url)
        connection.exec_driver_sql("SET LOCAL search_path TO public")

        def check_step(ctx, step, heads, run_args):
            verify_stamp(step, initial_heads, connection, baseline_metadata)

        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
            compare_server_default=True,
            on_version_apply=check_step,
        )
        migration_context = context.get_context()
        if migration_context.opts.get("purge"):
            raise CommandError("Stamp --purge is disabled to preserve version history.")
        initial_heads = migration_context.get_current_heads()
        context.run_migrations()


def run_migrations() -> None:
    if context.is_offline_mode():
        raise CommandError(
            "Offline SQL is disabled: live target verification is required."
        )
    arguments = context.get_x_argument(as_dictionary=True)
    url = validate_target(get_environment().database_url, arguments)
    engine = None
    try:
        supplied_connection = context.config.attributes.get("connection")
        if supplied_connection is not None:
            if supplied_connection.engine.url != url:
                raise CommandError("Supplied connection does not match DATABASE_URL.")
            run_on_connection(supplied_connection, url)
        else:
            engine = create_engine(url, poolclass=pool.NullPool, hide_parameters=True)
            with engine.connect() as connection:
                run_on_connection(connection, url)
    except SQLAlchemyError:
        raise CommandError(
            "Migration database operation failed; transaction rolled back. "
            "Check connectivity, permissions and schema using your database client."
        ) from None
    finally:
        if engine is not None:
            engine.dispose()


run_migrations()
