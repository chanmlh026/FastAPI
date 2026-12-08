import os
from secrets import token_hex

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from pydantic import SecretStr
from dotenv import load_dotenv
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from app.db.database import get_db
from app.main import app
from app.core.config import get_environment
from app.customers import pagination
from app.auth.constants import ApprovalStatus, UserRole
from app.auth.models import UserModel
from app.auth.tokens import create_access_token
from app.core.config import (
    DEFAULT_ACCESS_TOKEN_EXPIRE_MINUTES,
    MIN_JWT_KEY_BYTES,
    get_jwt_configuration,
)
from tests.database_safety import validate_database_urls

load_dotenv(".env.test")

TEST_DATABASE_URL = os.environ["TEST_DATABASE_URL"]

test_engine = create_engine(TEST_DATABASE_URL, hide_parameters=True)
TestSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=test_engine)


@pytest.fixture(scope="session", autouse=True)
def confirm_test_database():
    try:
        validate_database_urls(TEST_DATABASE_URL, get_environment().database_url)
    except ValueError as exc:
        pytest.exit(str(exc))
    test_url = make_url(TEST_DATABASE_URL)
    with test_engine.connect() as connection:
        if connection.scalar(text("SELECT current_database()")) != test_url.database:
            pytest.exit("Test database identity does not match configuration.")
        if not {"customers", "users"}.issubset(inspect(connection).get_table_names()):
            pytest.exit(
                "Create customers and users in the dedicated test database first."
            )
        user_columns = {
            column["name"] for column in inspect(connection).get_columns("users")
        }
        if not {"role", "approval_status"}.issubset(user_columns):
            pytest.exit(
                "Upgrade the dedicated test database to the latest revision first."
            )


@pytest.fixture(autouse=True)
def pagination_key(monkeypatch):
    monkeypatch.setattr(pagination, "saved_token_cipher", None)
    monkeypatch.setattr(
        get_environment(), "pagination_token_key", Fernet.generate_key().decode()
    )


def override_get_db():
    db = TestSessionLocal()

    try:
        yield db
    finally:
        db.close()


app.dependency_overrides[get_db] = override_get_db


@pytest.fixture
def db_session():
    db = TestSessionLocal()

    try:
        yield db
    finally:
        db.close()


@pytest.fixture
def customer_auth_user_factory(db_session, monkeypatch):
    """Create real eligible accounts/tokens, removing only fixture-owned users."""
    monkeypatch.setattr(
        get_environment(), "jwt_secret_key", SecretStr(token_hex(MIN_JWT_KEY_BYTES))
    )
    monkeypatch.setattr(
        get_environment(),
        "access_token_expire_minutes",
        DEFAULT_ACCESS_TOKEN_EXPIRE_MINUTES,
    )
    user_ids = []

    def create(role=UserRole.EMPLOYEE):
        user = UserModel(
            email=f"{token_hex()}@example.com",
            password_hash="unused-test-hash",
            is_active=True,
            role=role,
            approval_status=ApprovalStatus.APPROVED,
        )
        db_session.add(user)
        db_session.commit()
        user_ids.append(user.id)
        key, lifetime = get_jwt_configuration()
        token = create_access_token(user.id, key, lifetime)
        return user, {"Authorization": f"Bearer {token}"}

    yield create
    db_session.rollback()
    for user_id in user_ids:
        user = db_session.get(UserModel, user_id)
        if user is not None:
            db_session.delete(user)
    db_session.commit()


@pytest.fixture
def admin_customer_client(customer_auth_user_factory):
    _, headers = customer_auth_user_factory(UserRole.ADMIN)
    with TestClient(app, headers=headers) as client:
        yield client
