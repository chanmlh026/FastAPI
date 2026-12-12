"""Exercise authentication through a private app; production routes stay unchanged."""

from datetime import UTC, datetime, timedelta
from contextlib import nullcontext
from secrets import token_bytes, token_hex
from typing import Annotated
from unittest.mock import Mock

import jwt
import pytest
from fastapi import Depends, FastAPI, status
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import event, select
from sqlalchemy.exc import SQLAlchemyError

from app.auth.constants import ApprovalStatus, JWT_ALGORITHM, UserRole
from app.auth.dependencies import get_current_user
from app.auth.models import UserModel
from app.auth.tokens import create_access_token
from app.core.config import (
    DEFAULT_ACCESS_TOKEN_EXPIRE_MINUTES,
    MIN_JWT_KEY_BYTES,
    get_environment,
    get_jwt_configuration,
)
from app.db.database import get_db
from app.db.dependencies import DatabaseSession
from tests.conftest import override_get_db, test_engine

_TEMPORAL_OFFSET = timedelta(minutes=5)


@pytest.fixture(autouse=True)
def jwt_settings(monkeypatch):
    monkeypatch.setattr(
        get_environment(), "jwt_secret_key", SecretStr(token_hex(MIN_JWT_KEY_BYTES))
    )
    monkeypatch.setattr(
        get_environment(),
        "access_token_expire_minutes",
        DEFAULT_ACCESS_TOKEN_EXPIRE_MINUTES,
    )


@pytest.fixture
def private_app():
    app = FastAPI()
    app.dependency_overrides[get_db] = override_get_db

    @app.get("/current-user")
    def current_user(user: Annotated[UserModel, Depends(get_current_user)]):
        assert isinstance(user, UserModel)
        return {"id": user.id, "role": user.role}

    return app


@pytest.fixture
def client(private_app):
    with TestClient(private_app) as client:
        yield client


@pytest.fixture
def user(db_session):
    user = UserModel(
        email=f"{token_hex()}@example.com",
        password_hash="unused-test-hash",
        is_active=True,
        role=UserRole.EMPLOYEE,
        approval_status=ApprovalStatus.APPROVED,
    )
    db_session.add(user)
    db_session.commit()
    yield user
    db_session.rollback()
    remaining = db_session.get(UserModel, user.id)
    if remaining is not None:
        db_session.delete(remaining)
        db_session.commit()


@pytest.fixture
def token(user):
    key, lifetime = get_jwt_configuration()
    return create_access_token(user.id, key, lifetime)


def headers(token):
    return {"Authorization": f"Bearer {token}"}


def test_shared_database_dependency_reuses_overridden_session(
    private_app, user, token, monkeypatch
):
    sessions = []

    def observed_get_db():
        for db in override_get_db():
            sessions.append(db)
            yield db

    monkeypatch.setitem(private_app.dependency_overrides, get_db, observed_get_db)

    @private_app.get("/shared-session")
    def shared_session(
        db: DatabaseSession,
        current_user: Annotated[UserModel, Depends(get_current_user)],
    ):
        assert current_user in db
        assert db is sessions[0]
        return {"id": current_user.id}

    with TestClient(private_app) as client:
        response = client.get("/shared-session", headers=headers(token))
    assert response.status_code == status.HTTP_200_OK
    assert response.json() == {"id": user.id}
    assert len(sessions) == 1


def assert_unauthorized(response):
    assert response.status_code == status.HTTP_401_UNAUTHORIZED
    assert response.json() == {"detail": "Could not validate credentials"}
    assert response.headers["www-authenticate"] == "Bearer"


@pytest.mark.parametrize("role", list(UserRole))
def test_eligible_users_and_no_writes(client, user, token, db_session, role):
    user.role = role
    db_session.commit()
    before = db_session.execute(select(UserModel.__table__)).all()
    statements = []

    def observe(connection, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(test_engine, "before_cursor_execute", observe)
    try:
        response = client.get("/current-user", headers=headers(token))
    finally:
        event.remove(test_engine, "before_cursor_execute", observe)
    assert response.status_code == status.HTTP_200_OK
    assert response.json() == {"id": user.id, "role": role.value}
    assert len(statements) == 1
    assert statements[0].lstrip().upper().startswith("SELECT")
    assert db_session.execute(select(UserModel.__table__)).all() == before


@pytest.mark.parametrize(
    "authorization",
    [
        None,
        "Basic abc",
        "Bearer",
        "Bearer ",
        "Bearer a.b.c",
        "Bearer a b",
        "Bearer\tabc",
    ],
)
def test_bad_headers(client, authorization):
    request_headers = {} if authorization is None else {"Authorization": authorization}
    assert_unauthorized(client.get("/current-user", headers=request_headers))


@pytest.mark.parametrize(
    "failure",
    ["signature", "algorithm", "unsigned", "expired", "future", "nbf", "order"],
)
def test_invalid_jwts(client, private_app, user, failure, caplog):
    db = Mock()
    private_app.dependency_overrides[get_db] = lambda: db
    key, lifetime = get_jwt_configuration()
    now = int(datetime.now(UTC).timestamp())
    offset = int(_TEMPORAL_OFFSET.total_seconds())
    claims = {
        "sub": str(user.id),
        "iat": now,
        "exp": now + int(lifetime.total_seconds()),
    }
    algorithm = JWT_ALGORITHM
    if failure == "signature":
        key = token_bytes(MIN_JWT_KEY_BYTES)
    elif failure == "algorithm":
        algorithm = "HS384"
        key = token_bytes(
            48
        )  # HS384's minimum key length for a well-formed wrong-algorithm token.
    elif failure == "unsigned":
        algorithm, key = "none", None
    elif failure == "expired":
        claims.update(iat=now - 2 * offset, exp=now - offset)
    elif failure == "future":
        claims["iat"] = now + offset
    elif failure == "nbf":
        claims["nbf"] = now + offset
    else:
        claims.update(iat=now - offset, exp=now - 2 * offset)
    token = jwt.encode(claims, key, algorithm=algorithm)
    response = client.get("/current-user", headers=headers(token))
    assert_unauthorized(response)
    db.scalar.assert_not_called()
    assert token not in response.text + caplog.text
    assert (
        get_environment().jwt_secret_key.get_secret_value()
        not in response.text + caplog.text
    )


@pytest.mark.parametrize("claim", ["sub", "iat", "exp"])
def test_missing_claims(client, user, claim):
    key, lifetime = get_jwt_configuration()
    now = int(datetime.now(UTC).timestamp())
    claims = {
        "sub": str(user.id),
        "iat": now,
        "exp": now + int(lifetime.total_seconds()),
    }
    del claims[claim]
    assert_unauthorized(
        client.get(
            "/current-user",
            headers=headers(jwt.encode(claims, key, algorithm=JWT_ALGORITHM)),
        )
    )


@pytest.mark.parametrize("claim", ["sub", "iat", "exp"])
@pytest.mark.parametrize("value", [None, True, False, [], {}, 1.5, "123", "NaN"])
def test_wrong_claim_types(client, user, claim, value):
    key, lifetime = get_jwt_configuration()
    now = int(datetime.now(UTC).timestamp())
    claims = {
        "sub": str(user.id),
        "iat": now,
        "exp": now + int(lifetime.total_seconds()),
    }
    # A numeric string is the valid subject format; test non-string sub separately.
    if claim == "sub" and isinstance(value, str):
        value = 123
    claims[claim] = value
    assert_unauthorized(
        client.get(
            "/current-user",
            headers=headers(jwt.encode(claims, key, algorithm=JWT_ALGORITHM)),
        )
    )


@pytest.mark.parametrize(
    "subject",
    ["abc", "0", "-1", "+1", " 1", "1.0", "01", "١", str(2**31), "9" * 5000, ""],
)
def test_invalid_subject(client, subject):
    key, lifetime = get_jwt_configuration()
    now = int(datetime.now(UTC).timestamp())
    token = jwt.encode(
        {"sub": subject, "iat": now, "exp": now + int(lifetime.total_seconds())},
        key,
        algorithm=JWT_ALGORITHM,
    )
    assert_unauthorized(client.get("/current-user", headers=headers(token)))


@pytest.mark.parametrize(
    "change", ["deleted", "inactive", "pending", "rejected", "role"]
)
def test_committed_account_changes_apply_to_same_token(
    client, user, token, db_session, change
):
    assert (
        client.get("/current-user", headers=headers(token)).status_code
        == status.HTTP_200_OK
    )
    if change == "deleted":
        db_session.delete(user)
    elif change == "inactive":
        user.is_active = False
    elif change == "role":
        user.role = UserRole.ADMIN
    else:
        user.approval_status = ApprovalStatus(change)
    db_session.commit()
    response = client.get("/current-user", headers=headers(token))
    if change == "role":
        assert response.json() == {"id": user.id, "role": UserRole.ADMIN.value}
    else:
        assert_unauthorized(response)


@pytest.mark.parametrize(
    "setting,value",
    [
        ("jwt_secret_key", None),
        ("jwt_secret_key", SecretStr("invalid-secret")),
        ("access_token_expire_minutes", "invalid"),
        ("access_token_expire_minutes", 0),
    ],
)
def test_configuration_failure(client, token, monkeypatch, setting, value, caplog):
    monkeypatch.setattr(get_environment(), setting, value)
    response = client.get("/current-user", headers=headers(token))
    assert response.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
    assert response.json() == {"detail": "Authentication unavailable"}
    assert token not in response.text + caplog.text
    assert "invalid-secret" not in response.text + caplog.text


def test_database_failure_is_not_invalid_credentials(private_app, token):
    db = Mock()
    db.no_autoflush = nullcontext()
    db.scalar.side_effect = SQLAlchemyError("private database details")
    private_app.dependency_overrides[get_db] = lambda: db
    with TestClient(private_app, raise_server_exceptions=False) as client:
        response = client.get("/current-user", headers=headers(token))
    assert response.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR
    assert "private database details" not in response.text


def test_nonexistent_user(client):
    key, lifetime = get_jwt_configuration()
    # Fresh disposable database fixtures cannot allocate the maximum SERIAL ID.
    token = create_access_token(2**31 - 1, key, lifetime)
    assert_unauthorized(client.get("/current-user", headers=headers(token)))


@pytest.mark.parametrize("claim", ["iat", "exp"])
@pytest.mark.parametrize("coerce", [str, float])
def test_rejects_coercible_dates_even_when_temporally_valid(
    client, user, claim, coerce
):
    key, lifetime = get_jwt_configuration()
    now = int(datetime.now(UTC).timestamp())
    claims = {
        "sub": str(user.id),
        "iat": now,
        "exp": now + int(lifetime.total_seconds()),
    }
    claims[claim] = coerce(claims[claim])
    assert_unauthorized(
        client.get(
            "/current-user",
            headers=headers(jwt.encode(claims, key, algorithm=JWT_ALGORITHM)),
        )
    )
