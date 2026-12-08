"""Customer permissions exercised with real JWT verification and PostgreSQL users."""

from datetime import timedelta

import jwt
import pytest
from fastapi import status
from fastapi.testclient import TestClient
from sqlalchemy import event, select

from app.auth.constants import ApprovalStatus, JWT_ALGORITHM, UserRole
from app.auth.tokens import create_access_token
from app.core.config import get_environment, get_jwt_configuration
from app.customers.models import CustomerModel
from app.main import app
from tests.conftest import test_engine

_CUSTOMER_ID = 101
_NEW_CUSTOMER_ID = 102
_OPERATIONS = ["list", "get", "create", "update", "delete"]


@pytest.fixture
def client():
    with TestClient(app) as client:
        yield client


@pytest.fixture(autouse=True)
def customer(db_session):
    db_session.query(CustomerModel).delete()
    db_session.add(CustomerModel(customer_id=_CUSTOMER_ID, name="Original"))
    db_session.commit()
    yield
    db_session.rollback()
    db_session.query(CustomerModel).delete()
    db_session.commit()


def request(client, operation, headers):
    if operation == "list":
        return client.get("/customers", headers=headers)
    if operation == "get":
        return client.get(f"/customers/{_CUSTOMER_ID}", headers=headers)
    if operation == "create":
        return client.post(
            "/customers",
            json={"customer_id": _NEW_CUSTOMER_ID, "name": "Created"},
            headers=headers,
        )
    if operation == "update":
        return client.patch(
            f"/customers/{_CUSTOMER_ID}", json={"name": "Updated"}, headers=headers
        )
    return client.delete(f"/customers/{_CUSTOMER_ID}", headers=headers)


def snapshot(db_session):
    return db_session.execute(
        select(CustomerModel.customer_id, CustomerModel.name).order_by(
            CustomerModel.customer_id
        )
    ).all()


def observe_statements():
    statements = []

    def observe(connection, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    return statements, observe


@pytest.mark.parametrize("operation", _OPERATIONS)
@pytest.mark.parametrize(
    "failure",
    ["missing", "invalid", "expired", "inactive", "pending", "rejected", "deleted"],
)
def test_authentication_failure_blocks_every_operation(
    client, customer_auth_user_factory, db_session, operation, failure
):
    user, headers = customer_auth_user_factory(UserRole.ADMIN)
    # Establish that the same previously issued token works before account changes.
    assert client.get("/customers", headers=headers).status_code == status.HTTP_200_OK
    if failure == "missing":
        headers = {}
    elif failure == "invalid":
        headers = {"Authorization": "Bearer invalid.jwt.token"}
    elif failure == "expired":
        key, _ = get_jwt_configuration()
        expired = create_access_token(user.id, key, -timedelta(minutes=1))
        headers = {"Authorization": f"Bearer {expired}"}
    elif failure == "deleted":
        db_session.delete(user)
        db_session.commit()
    else:
        if failure == "inactive":
            user.is_active = False
        else:
            user.approval_status = ApprovalStatus(failure)
        db_session.commit()
    before = snapshot(db_session)
    statements, observe = observe_statements()
    event.listen(test_engine, "before_cursor_execute", observe)
    try:
        response = request(client, operation, headers)
    finally:
        event.remove(test_engine, "before_cursor_execute", observe)
    assert response.status_code == status.HTTP_401_UNAUTHORIZED
    assert response.json() == {"detail": "Could not validate credentials"}
    assert response.headers["www-authenticate"] == "Bearer"
    assert all("customers" not in statement.lower() for statement in statements)
    assert snapshot(db_session) == before


@pytest.mark.parametrize("operation", _OPERATIONS)
@pytest.mark.parametrize("role", list(UserRole))
def test_permission_matrix(
    client, customer_auth_user_factory, db_session, role, operation
):
    _, headers = customer_auth_user_factory(role)
    before = snapshot(db_session)
    response = request(client, operation, headers)
    if operation == "delete" and role == UserRole.EMPLOYEE:
        assert response.status_code == status.HTTP_403_FORBIDDEN
        assert response.json() == {"detail": "Permission denied"}
        assert "www-authenticate" not in response.headers
        assert snapshot(db_session) == before
        return
    expected_status = (
        status.HTTP_201_CREATED if operation == "create" else status.HTTP_200_OK
    )
    assert response.status_code == expected_status
    if operation == "delete":
        assert response.json() == {"message": "Customer deleted"}
        assert snapshot(db_session) == []
    elif operation == "create":
        assert response.json() == {"customer_id": _NEW_CUSTOMER_ID, "name": "Created"}
        assert (_NEW_CUSTOMER_ID, "Created") in snapshot(db_session)
    elif operation == "update":
        assert response.json() == {"customer_id": _CUSTOMER_ID, "name": "Updated"}
        assert snapshot(db_session) == [(_CUSTOMER_ID, "Updated")]
    elif operation == "get":
        assert response.json() == {"customer_id": _CUSTOMER_ID, "name": "Original"}
    else:
        assert response.json()["customers"] == [
            {"customer_id": _CUSTOMER_ID, "name": "Original"}
        ]


def test_promotion_and_demotion_apply_to_same_token(
    client, customer_auth_user_factory, db_session
):
    user, headers = customer_auth_user_factory()
    assert request(client, "delete", headers).status_code == status.HTTP_403_FORBIDDEN
    user.role = UserRole.ADMIN
    db_session.commit()
    assert request(client, "delete", headers).status_code == status.HTTP_200_OK
    db_session.add(CustomerModel(customer_id=_CUSTOMER_ID, name="Restored"))
    user.role = UserRole.EMPLOYEE
    db_session.commit()
    assert request(client, "delete", headers).status_code == status.HTTP_403_FORBIDDEN
    assert snapshot(db_session) == [(_CUSTOMER_ID, "Restored")]


@pytest.mark.parametrize("role", list(UserRole))
def test_delete_authenticates_once_and_checks_role_before_customer_access(
    client, customer_auth_user_factory, role
):
    _, headers = customer_auth_user_factory(role)
    statements, observe = observe_statements()
    event.listen(test_engine, "before_cursor_execute", observe)
    try:
        response = request(client, "delete", headers)
    finally:
        event.remove(test_engine, "before_cursor_execute", observe)
    user_reads = [sql for sql in statements if "from users" in sql.lower()]
    assert len(user_reads) == 1
    if role == UserRole.EMPLOYEE:
        assert response.status_code == status.HTTP_403_FORBIDDEN
        assert len(statements) == 1
    else:
        assert response.status_code == status.HTTP_200_OK


def test_token_role_claim_cannot_grant_admin(client, customer_auth_user_factory):
    user, headers = customer_auth_user_factory()
    key, _ = get_jwt_configuration()
    claims = jwt.decode(
        headers["Authorization"].split()[1], key, algorithms=[JWT_ALGORITHM]
    )
    claims["role"] = UserRole.ADMIN.value
    token = jwt.encode(claims, key, algorithm=JWT_ALGORITHM)
    assert (
        request(client, "delete", {"Authorization": f"Bearer {token}"}).status_code
        == status.HTTP_403_FORBIDDEN
    )


@pytest.mark.parametrize("operation", _OPERATIONS)
def test_jwt_configuration_failure(
    client, customer_auth_user_factory, monkeypatch, operation
):
    _, headers = customer_auth_user_factory(UserRole.ADMIN)
    monkeypatch.setattr(get_environment(), "jwt_secret_key", None)
    response = request(client, operation, headers)
    assert response.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
    assert response.json() == {"detail": "Authentication unavailable"}


def test_authentication_precedes_customer_validation(
    client, customer_auth_user_factory
):
    response = client.post("/customers", json={"name": ""})
    assert response.status_code == status.HTTP_401_UNAUTHORIZED
    _, headers = customer_auth_user_factory()
    response = client.delete("/customers/invalid", headers=headers)
    assert response.status_code == status.HTTP_403_FORBIDDEN


def test_openapi_security_and_public_auth_endpoints(client):
    schema = client.get("/openapi.json").json()
    assert schema["components"]["securitySchemes"]["HTTPBearer"] == {
        "type": "http",
        "scheme": "bearer",
    }
    for path, methods in [
        ("/customers", ["get", "post"]),
        ("/customers/{customer_id}", ["get", "patch", "delete"]),
    ]:
        for method in methods:
            assert schema["paths"][path][method]["security"] == [{"HTTPBearer": []}]
    for path in ["/auth/register", "/auth/login"]:
        assert not schema["paths"][path]["post"].get("security")
        # Public request validation is reached rather than an authentication error.
        assert (
            client.post(path, json={}).status_code
            == status.HTTP_422_UNPROCESSABLE_CONTENT
        )
