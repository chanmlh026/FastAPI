"""Verify the immutable baseline -> roles revision using transactional schemas."""

import pytest
from alembic.autogenerate import compare_metadata
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from alembic.util import CommandError
from sqlalchemy import CheckConstraint, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth.constants import ApprovalStatus, UserRole
from app.auth.models import UserModel
from app.customers.models import CustomerModel  # noqa: F401
from app.db.database import Base
from migration_tests.test_migrations import baseline, roles_revision
from migration_tests.test_postgresql import connection, fresh_schema  # noqa: F401


def apply_revision(connection, revision):
    with Operations.context(MigrationContext.configure(connection)):
        revision.upgrade()


@pytest.fixture
def upgraded(connection, fresh_schema):
    apply_revision(connection, baseline)
    apply_revision(connection, roles_revision)
    return connection


def test_existing_accounts_preserved_and_approved(connection, fresh_schema):
    apply_revision(connection, baseline)
    connection.execute(text("INSERT INTO customers VALUES (101, 'Keep customer')"))
    connection.execute(
        text(
            "INSERT INTO users (id, email, password_hash, is_active, created_at) VALUES "
            "(41, 'active@example.com', 'preserve-hash-a', TRUE, '2024-01-02T03:04:05Z'), "
            "(57, 'inactive@example.com', 'preserve-hash-b', FALSE, '2024-06-07T08:09:10Z')"
        )
    )
    query = text(
        "SELECT id, email, password_hash, is_active, created_at FROM users ORDER BY id"
    )
    before = connection.execute(query).all()
    sequence = connection.execute(
        text("SELECT last_value, is_called FROM users_id_seq")
    ).one()
    object_id = connection.scalar(text("SELECT 'users'::regclass::oid"))
    apply_revision(connection, roles_revision)
    assert connection.execute(query).all() == before
    assert (
        connection.execute(text("SELECT last_value, is_called FROM users_id_seq")).one()
        == sequence
    )
    assert connection.scalar(text("SELECT 'users'::regclass::oid")) == object_id
    assert connection.execute(
        text("SELECT role, approval_status FROM users ORDER BY id")
    ).all() == [
        (UserRole.EMPLOYEE, ApprovalStatus.APPROVED),
        (UserRole.EMPLOYEE, ApprovalStatus.APPROVED),
    ]
    assert connection.execute(text("SELECT * FROM customers")).all() == [
        (101, "Keep customer")
    ]


def test_fresh_upgrade_matches_models_and_server_defaults(upgraded):
    context = MigrationContext.configure(
        upgraded,
        opts={
            "compare_type": True,
            "compare_server_default": True,
        },
    )
    assert compare_metadata(context, Base.metadata) == []
    checks = {
        check["name"] for check in inspect(upgraded).get_check_constraints("users")
    }
    assert checks == {
        constraint.name
        for constraint in UserModel.__table__.constraints
        if isinstance(constraint, CheckConstraint)
    }
    row = upgraded.execute(
        text(
            "INSERT INTO users (email, password_hash) VALUES ('default@example.com', 'hash') "
            "RETURNING role, approval_status"
        )
    ).one()
    assert row == (UserRole.EMPLOYEE, ApprovalStatus.PENDING)
    assert upgraded.scalar(text("SELECT count(*) FROM customers")) == 0


def test_orm_defaults_are_unprivileged(upgraded):
    with Session(upgraded, join_transaction_mode="create_savepoint") as session:
        user = UserModel(email="orm@example.com", password_hash="hash")
        session.add(user)
        session.flush()
        assert user.role is UserRole.EMPLOYEE
        assert user.approval_status is ApprovalStatus.PENDING


@pytest.mark.parametrize("role", list(UserRole))
@pytest.mark.parametrize("approval_status", list(ApprovalStatus))
def test_database_accepts_agreed_values(upgraded, role, approval_status):
    row = upgraded.execute(
        text(
            "INSERT INTO users (email, password_hash, role, approval_status) "
            "VALUES ('valid@example.com', 'hash', :role, :approval_status) RETURNING role, approval_status"
        ),
        {"role": role.value, "approval_status": approval_status.value},
    ).one()
    assert row == (role, approval_status)


@pytest.mark.parametrize(
    ("column", "value"),
    [
        ("role", "owner"),
        ("role", "EMPLOYEE"),
        ("role", ""),
        ("role", None),
        ("approval_status", "waiting"),
        ("approval_status", "APPROVED"),
        ("approval_status", ""),
        ("approval_status", None),
    ],
)
def test_database_rejects_unsupported_values(upgraded, column, value):
    # Column names are from the fixed parameter list, never external input.
    with pytest.raises(IntegrityError) as error, upgraded.begin_nested():
        upgraded.execute(
            text(
                f"INSERT INTO users (email, password_hash, {column}) VALUES ('invalid@example.com', 'hash', :value)"
            ),
            {"value": value},
        )
    if value is None:
        assert error.value.orig.sqlstate == "23502"  # PostgreSQL not_null_violation.
    else:
        assert error.value.orig.diag.constraint_name == f"ck_users_{column}"


def test_downgrade_cannot_discard_account_state(upgraded):
    with (
        Operations.context(MigrationContext.configure(upgraded)),
        pytest.raises(CommandError, match="account state must be preserved"),
    ):
        roles_revision.downgrade()
