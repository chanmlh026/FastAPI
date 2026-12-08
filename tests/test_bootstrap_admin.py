from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from secrets import token_hex
import warnings

import pytest
from fastapi import status
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import event, func, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from app.auth import bootstrap, bootstrap_admin
from app.auth.bootstrap import BootstrapRefused, bootstrap_administrator
from app.auth.constants import (
    ApprovalStatus,
    MAX_PASSWORD_LENGTH,
    MIN_PASSWORD_LENGTH,
    UserRole,
)
from app.auth.models import UserModel
from app.auth.passwords import verify_password
from app.auth.schemas import UserCreate
from app.auth.service import register_user
from app.core.config import MIN_JWT_KEY_BYTES, get_environment
from app.customers.models import CustomerModel
from app.db import database
from app.main import app
from tests.conftest import TestSessionLocal, test_engine

EMAIL = "admin@example.com"
PASSWORD = "  a secure Unicode passphrase \U0001f512  "
_CONCURRENCY_TIMEOUT_SECONDS = 10
_TEST_CUSTOMER_ID = 101


@pytest.fixture(autouse=True)
def isolated_accounts(db_session):
    db_session.query(UserModel).delete()
    db_session.query(CustomerModel).delete()
    db_session.commit()
    yield
    db_session.rollback()
    db_session.query(UserModel).delete()
    db_session.query(CustomerModel).delete()
    db_session.commit()


def create_admin(email=EMAIL):
    with TestSessionLocal() as db:
        return bootstrap_administrator(db, UserCreate(email=email, password=PASSWORD))


def accounts(db_session):
    return db_session.execute(select(UserModel.__table__).order_by(UserModel.id)).all()


def test_first_admin_can_login_and_delete(db_session, monkeypatch, caplog):
    monkeypatch.setattr(
        get_environment(), "jwt_secret_key", SecretStr(token_hex(MIN_JWT_KEY_BYTES))
    )
    response = create_admin("  ADMIN@Example.com  ")
    user = db_session.get(UserModel, response.id)
    assert user.email == EMAIL
    assert user.role is UserRole.ADMIN
    assert user.approval_status is ApprovalStatus.APPROVED
    assert user.is_active is True
    assert user.password_hash.startswith("$argon2id$")
    assert user.password_hash != PASSWORD
    assert verify_password(PASSWORD, user.password_hash)
    assert not verify_password(PASSWORD.strip(), user.password_hash)
    assert PASSWORD not in caplog.text
    db_session.add(CustomerModel(customer_id=_TEST_CUSTOMER_ID, name="Bootstrap test"))
    db_session.commit()
    with TestClient(app) as client:
        login = client.post("/auth/login", json={"email": EMAIL, "password": PASSWORD})
        assert login.status_code == status.HTTP_200_OK
        deleted = client.delete(
            f"/customers/{_TEST_CUSTOMER_ID}",
            headers={"Authorization": f"Bearer {login.json()['access_token']}"},
        )
        assert deleted.status_code == status.HTTP_200_OK
        assert deleted.json() == {"message": "Customer deleted"}


@pytest.mark.parametrize("active", [True, False])
@pytest.mark.parametrize("approval", list(ApprovalStatus))
def test_any_existing_admin_refuses_without_changes(db_session, active, approval):
    db_session.add(
        UserModel(
            email="existing@example.com",
            password_hash="unchanged",
            role=UserRole.ADMIN,
            approval_status=approval,
            is_active=active,
        )
    )
    db_session.commit()
    before = accounts(db_session)
    with pytest.raises(BootstrapRefused, match="administrator already exists"):
        create_admin()
    assert accounts(db_session) == before


def test_repeated_bootstrap_refuses(db_session):
    create_admin()
    before = accounts(db_session)
    with pytest.raises(BootstrapRefused):
        create_admin("another@example.com")
    assert accounts(db_session) == before


def test_existing_employee_is_not_promoted(db_session):
    db_session.add(
        UserModel(
            email="Admin@Example.com",
            password_hash="unchanged",
            role=UserRole.EMPLOYEE,
            approval_status=ApprovalStatus.PENDING,
            is_active=False,
        )
    )
    db_session.commit()
    before = accounts(db_session)
    with pytest.raises(BootstrapRefused, match="Email already registered"):
        create_admin()
    assert accounts(db_session) == before


@pytest.mark.parametrize("default_isolation", ["READ COMMITTED", "REPEATABLE READ"])
def test_competing_bootstraps_only_create_one_admin(db_session, default_isolation):
    barrier = Barrier(2)
    lock_attempts = []

    def observe(connection, cursor, statement, parameters, context, executemany):
        if "pg_advisory_xact_lock" in statement:
            lock_attempts.append(statement)
            barrier.wait(timeout=_CONCURRENCY_TIMEOUT_SECONDS)

    def attempt(email):
        try:
            with TestSessionLocal(
                bind=test_engine.execution_options(isolation_level=default_isolation)
            ) as db:
                bootstrap_administrator(db, UserCreate(email=email, password=PASSWORD))
            return "created"
        except BootstrapRefused:
            return "refused"

    event.listen(test_engine, "before_cursor_execute", observe)
    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(
                executor.map(attempt, ["first@example.com", "second@example.com"])
            )
    finally:
        event.remove(test_engine, "before_cursor_execute", observe)
    assert sorted(results) == ["created", "refused"]
    assert len(lock_attempts) == 2
    assert db_session.scalar(select(func.count()).select_from(UserModel)) == 1
    assert db_session.scalar(select(UserModel.role)) == UserRole.ADMIN


def test_concurrent_registration_email_conflict_rolls_back(db_session, monkeypatch):
    original_hash = bootstrap.hash_password

    def register_before_bootstrap_insert(password):
        with TestSessionLocal() as other:
            register_user(other, UserCreate(email=EMAIL, password=PASSWORD))
        return original_hash(password)

    monkeypatch.setattr(bootstrap, "hash_password", register_before_bootstrap_insert)
    with pytest.raises(BootstrapRefused, match="Email already registered"):
        create_admin()
    users = db_session.scalars(select(UserModel)).all()
    assert len(users) == 1
    assert users[0].role is UserRole.EMPLOYEE
    assert users[0].approval_status is ApprovalStatus.PENDING
    assert verify_password(PASSWORD, users[0].password_hash)


@pytest.mark.parametrize("failure", ["flush", "commit", "interrupt"])
def test_transaction_failures_roll_back_and_release_lock(
    db_session, monkeypatch, failure
):
    with TestSessionLocal() as db:
        with monkeypatch.context() as patch:
            if failure == "flush":
                patch.setattr(bootstrap, "hash_password", lambda password: None)
                error = IntegrityError
            elif failure == "commit":

                def fail_commit(session):
                    raise SQLAlchemyError("private database failure")

                event.listen(db, "before_commit", fail_commit)
                error = SQLAlchemyError
            else:

                def interrupt(password):
                    raise KeyboardInterrupt()

                patch.setattr(bootstrap, "hash_password", interrupt)
                error = KeyboardInterrupt
            try:
                with pytest.raises(error):
                    bootstrap_administrator(
                        db, UserCreate(email=EMAIL, password=PASSWORD)
                    )
            finally:
                if failure == "commit":
                    event.remove(db, "before_commit", fail_commit)
        assert not db.in_transaction()
        assert db.is_active
    assert accounts(db_session) == []
    # A different PostgreSQL session must acquire the released transaction lock.
    create_admin()


@pytest.fixture
def cli(monkeypatch):
    monkeypatch.setattr(bootstrap_admin.sys, "argv", ["bootstrap_admin"])
    monkeypatch.setattr(database, "SessionLocal", TestSessionLocal)

    def run(email=EMAIL, password=PASSWORD, confirmation=PASSWORD):
        monkeypatch.setattr("builtins.input", lambda prompt: email)
        prompts = []
        values = iter([password, confirmation])

        def hidden_input(prompt):
            prompts.append(prompt)
            return next(values)

        monkeypatch.setattr(bootstrap_admin, "getpass", hidden_input)
        result = bootstrap_admin.main()
        assert prompts == ["Password: ", "Confirm password: "]
        return result

    return run


def test_cli_success(cli, capsys, db_session):
    assert cli() == 0
    output = capsys.readouterr()
    assert output.out == "Administrator created successfully.\n"
    assert output.err == ""
    assert PASSWORD not in output.out
    assert db_session.scalar(select(UserModel.role)) == UserRole.ADMIN


@pytest.mark.parametrize(
    "email,password,confirmation",
    [
        ("invalid-email", PASSWORD, PASSWORD),
        (EMAIL, "x" * (MIN_PASSWORD_LENGTH - 1), "x" * (MIN_PASSWORD_LENGTH - 1)),
        (EMAIL, "x" * (MAX_PASSWORD_LENGTH + 1), "x" * (MAX_PASSWORD_LENGTH + 1)),
        (EMAIL, PASSWORD, "different confirmation"),
    ],
)
def test_cli_validation_does_not_connect(
    cli, capsys, monkeypatch, email, password, confirmation
):
    def unexpected_session():
        pytest.fail("Invalid input must not open a database session")

    monkeypatch.setattr(database, "SessionLocal", unexpected_session)
    assert cli(email, password, confirmation) == 1
    output = capsys.readouterr()
    assert output.err
    for value in [email, password, confirmation]:
        assert value not in output.out + output.err


@pytest.mark.parametrize("stage", ["email", "password", "confirmation"])
@pytest.mark.parametrize("interruption", [EOFError, KeyboardInterrupt])
def test_cli_interruption(cli, monkeypatch, capsys, db_session, stage, interruption):
    def interrupted(prompt):
        raise interruption()

    monkeypatch.setattr(
        "builtins.input", interrupted if stage == "email" else lambda prompt: EMAIL
    )
    calls = []

    def get_password(prompt):
        calls.append(prompt)
        if stage == "password" or len(calls) == 2:
            raise interruption()
        return PASSWORD

    monkeypatch.setattr(bootstrap_admin, "getpass", get_password)
    assert bootstrap_admin.main() == 1
    assert capsys.readouterr().err == "Bootstrap cancelled.\n"
    assert accounts(db_session) == []


def test_cli_refusal_is_safe(cli, capsys):
    create_admin()
    assert cli() == 1
    output = capsys.readouterr()
    assert "administrator already exists" in output.err
    assert PASSWORD not in output.out + output.err


def test_cli_database_error_is_safe(cli, capsys, monkeypatch, caplog):
    private_details = "private-connection-and-password-details"

    def fail_session():
        raise SQLAlchemyError(private_details + PASSWORD)

    monkeypatch.setattr(database, "SessionLocal", fail_session)
    assert cli() == 1
    output = capsys.readouterr()
    assert "bootstrap failed" in output.err
    assert private_details not in output.out + output.err + caplog.text
    assert PASSWORD not in output.out + output.err + caplog.text


def test_cli_refuses_echoing_password_fallback(cli, monkeypatch, capsys):
    monkeypatch.setattr("builtins.input", lambda prompt: EMAIL)

    def insecure_getpass(prompt):
        warnings.warn("Password input may be echoed.", bootstrap_admin.GetPassWarning)
        pytest.fail("Echo fallback must never be reached")

    monkeypatch.setattr(bootstrap_admin, "getpass", insecure_getpass)
    assert bootstrap_admin.main() == 1
    assert "Secure password input unavailable" in capsys.readouterr().err


def test_cli_rejects_arguments(cli, monkeypatch, capsys):
    monkeypatch.setattr(bootstrap_admin.sys, "argv", ["bootstrap_admin", PASSWORD])
    assert bootstrap_admin.main() == 1
    output = capsys.readouterr()
    assert "takes no arguments" in output.err
    assert PASSWORD not in output.out + output.err
