"""Independent of API fixtures: unit checks never need a database."""

from importlib import import_module
from io import StringIO
from pathlib import Path
from types import SimpleNamespace

import pytest
from alembic import command, util
from alembic.config import Config
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from alembic.util import CommandError
from mako.template import Template
from sqlalchemy import MetaData

from migrations.safety import BASELINE_REVISION, validate_target, verify_stamp

ROOT = Path(__file__).resolve().parents[1]
TARGET_URL = "postgresql+psycopg://localhost/customer_api_test"
TARGET_ARGUMENTS = {
    "database": "customer_api_test",
    "host": "localhost",
    "port": "5432",
}
baseline = import_module("migrations.versions.0001_existing_schema")
roles_revision = import_module("migrations.versions.0002_user_roles_approval")


def migration_config() -> Config:
    return Config(str(ROOT / "alembic.ini"))


def test_revision_graph_and_template():
    config = migration_config()
    scripts = ScriptDirectory.from_config(config)
    assert scripts.get_heads() == [roles_revision.revision]
    assert (
        scripts.get_revision(roles_revision.revision).down_revision == BASELINE_REVISION
    )
    assert scripts.get_revision(BASELINE_REVISION).down_revision is None
    source = Template(
        (ROOT / "migrations/script.py.mako").read_text(encoding="utf-8")
    ).render(
        message="Test revision",
        up_revision="test_revision",
        down_revision=None,
        imports="",
        branch_labels=None,
        depends_on=None,
        upgrades="pass",
        comma=util.format_as_comma,
    )
    compile(source, "generated_revision.py", "exec")


def test_target_requires_independent_confirmation():
    assert validate_target(TARGET_URL, TARGET_ARGUMENTS).database == "customer_api_test"
    for field in TARGET_ARGUMENTS:
        with pytest.raises(CommandError, match="target rejected"):
            validate_target(TARGET_URL, {**TARGET_ARGUMENTS, field: "wrong"})
    with pytest.raises(CommandError):
        validate_target(TARGET_URL, {})


@pytest.mark.parametrize(
    "override", ["dbname", "service", "options", "host", "hostaddr", "port"]
)
def test_routing_overrides_rejected_without_exposing_secrets(override):
    with pytest.raises(CommandError) as error:
        validate_target(TARGET_URL + f"?{override}=secret", TARGET_ARGUMENTS)
    assert "secret" not in str(error.value)


@pytest.mark.parametrize(
    "url", ["invalid", "sqlite:///example", "postgresql+psycopg:///customer_api_test"]
)
def test_ambiguous_urls_rejected(url):
    with pytest.raises(CommandError):
        validate_target(url, TARGET_ARGUMENTS)


def test_stamp_cannot_rewrite_version_history():
    step = SimpleNamespace(is_stamp=True, destination_revision_ids=(BASELINE_REVISION,))
    with pytest.raises(CommandError, match="initial baseline"):
        verify_stamp(step, (BASELINE_REVISION,), None, MetaData())
    step.destination_revision_ids = ()
    with pytest.raises(CommandError, match="initial baseline"):
        verify_stamp(step, (), None, MetaData())


def test_baseline_upgrade_sql_and_no_destructive_downgrade(monkeypatch):
    output = StringIO()
    context = MigrationContext.configure(
        dialect_name="postgresql", opts={"as_sql": True, "output_buffer": output}
    )
    monkeypatch.setattr(
        baseline.sa, "inspect", lambda _: SimpleNamespace(get_table_names=lambda: [])
    )
    with Operations.context(context):
        baseline.upgrade()
        with pytest.raises(CommandError, match="data must be preserved"):
            baseline.downgrade()
    sql = output.getvalue()
    assert "customer_id INTEGER NOT NULL" in sql
    assert "id SERIAL NOT NULL" in sql
    assert "VARCHAR(50)" in sql and "VARCHAR(254)" in sql
    assert "CREATE UNIQUE INDEX uq_users_email_lower ON users (lower(email))" in sql
    assert "INSERT" not in sql and "DROP" not in sql


def test_baseline_upgrade_refuses_existing_tables(monkeypatch):
    monkeypatch.setattr(
        baseline.sa,
        "inspect",
        lambda _: SimpleNamespace(get_table_names=lambda: ["customers"]),
    )
    context = MigrationContext.configure(dialect_name="postgresql")
    with (
        Operations.context(context),
        pytest.raises(CommandError, match="empty public schema"),
    ):
        baseline.upgrade()


def test_offline_commands_cannot_bypass_live_verification():
    with pytest.raises(CommandError, match="Offline SQL is disabled"):
        command.upgrade(migration_config(), "head", sql=True)
