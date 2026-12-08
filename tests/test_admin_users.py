from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from secrets import token_hex
from threading import Event
from time import monotonic

import pytest
from fastapi import status
from fastapi.testclient import TestClient
from sqlalchemy import event, insert, select, text
from sqlalchemy.exc import SQLAlchemyError

from app.admin.constants import DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE
from app.admin.service import change_employee_approval
from app.auth.constants import ApprovalStatus, MAX_USER_ID, UserRole
from app.auth.models import UserModel
from app.auth.tokens import create_access_token
from app.core.config import get_environment, get_jwt_configuration
from app.main import app
from tests.conftest import TestSessionLocal, test_engine

PASSWORD = "a long approval test passphrase"
_WAIT_SECONDS = 10
_POLL_SECONDS = 0.01
_PUBLIC_FIELDS = {"id", "email", "role", "approval_status", "is_active", "created_at"}


@pytest.fixture(autouse=True)
def clean_users(db_session):
    db_session.query(UserModel).delete()
    db_session.commit()
    yield
    db_session.rollback()
    db_session.query(UserModel).delete()
    db_session.commit()


@pytest.fixture
def client():
    with TestClient(app) as client:
        yield client


@pytest.fixture
def administrator(customer_auth_user_factory):
    return customer_auth_user_factory(UserRole.ADMIN)


@pytest.fixture
def employee(db_session):
    user = UserModel(
        email="employee@example.com",
        password_hash="private-test-hash",
        role=UserRole.EMPLOYEE,
        approval_status=ApprovalStatus.PENDING,
        is_active=True,
    )
    db_session.add(user)
    db_session.commit()
    return user


def snapshot(db_session):
    return db_session.execute(select(UserModel.__table__).order_by(UserModel.id)).all()


def decision(client, action, user_id, headers):
    return client.post(f"/admin/users/{user_id}/{action}", headers=headers)


@pytest.mark.parametrize("operation", ["list", "approve", "reject"])
@pytest.mark.parametrize(
    "failure",
    [
        "missing",
        "invalid",
        "expired",
        "employee",
        "inactive",
        "pending",
        "rejected",
        "deleted",
    ],
)
def test_admin_security(
    client,
    administrator,
    employee,
    customer_auth_user_factory,
    db_session,
    operation,
    failure,
):
    actor, headers = administrator
    if failure == "missing":
        headers = {}
    elif failure == "invalid":
        headers = {"Authorization": "Bearer invalid.token"}
    elif failure == "expired":
        key, _ = get_jwt_configuration()
        token = create_access_token(actor.id, key, -timedelta(minutes=1))
        headers = {"Authorization": f"Bearer {token}"}
    elif failure == "employee":
        _, headers = customer_auth_user_factory()
    elif failure == "deleted":
        db_session.delete(actor)
        db_session.commit()
    else:
        if failure == "inactive":
            actor.is_active = False
        else:
            actor.approval_status = ApprovalStatus(failure)
        db_session.commit()
    before = snapshot(db_session)
    target_id = employee.id
    statements = []

    def observe(connection, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(test_engine, "before_cursor_execute", observe)
    try:
        response = (
            client.get("/admin/users", headers=headers)
            if operation == "list"
            else decision(client, operation, target_id, headers)
        )
    finally:
        event.remove(test_engine, "before_cursor_execute", observe)
    if failure == "employee":
        assert response.status_code == status.HTTP_403_FORBIDDEN
        assert response.json() == {"detail": "Permission denied"}
        assert "www-authenticate" not in response.headers
    else:
        assert response.status_code == status.HTTP_401_UNAUTHORIZED
        assert response.json() == {"detail": "Could not validate credentials"}
        assert response.headers["www-authenticate"] == "Bearer"
    assert snapshot(db_session) == before
    # At most the caller's eligibility SELECT, never listing, target locking or writes.
    assert len(statements) <= 1
    assert all(
        sql.lstrip().upper().startswith("SELECT") and "FOR UPDATE" not in sql.upper()
        for sql in statements
    )


@pytest.mark.parametrize("approval_filter", [None, *list(ApprovalStatus)])
def test_listing_order_filter_and_pagination(
    client, administrator, employee, db_session, approval_filter
):
    _, headers = administrator
    for approval in ApprovalStatus:
        db_session.add(
            UserModel(
                email=f"{approval}@example.com",
                password_hash="private-hash",
                role=UserRole.EMPLOYEE,
                approval_status=approval,
                is_active=False,
            )
        )
    db_session.commit()
    expected = db_session.scalars(select(UserModel).order_by(UserModel.id)).all()
    expected_ids = [
        u.id
        for u in expected
        if approval_filter is None or u.approval_status == approval_filter
    ]
    params = {"page_size": 1}
    if approval_filter is not None:
        params["approval_status"] = approval_filter.value
    actual = []
    while True:
        response = client.get("/admin/users", params=params, headers=headers)
        assert response.status_code == status.HTTP_200_OK
        body = response.json()
        assert set(body) == {"users", "next_after_id"}
        for user in body["users"]:
            assert set(user) == _PUBLIC_FIELDS
            assert user["created_at"]
            actual.append(user["id"])
        if body["next_after_id"] is None:
            break
        assert body["next_after_id"] == actual[-1]
        params["after_id"] = body["next_after_id"]
    assert actual == expected_ids
    assert "private-hash" not in response.text
    assert "private-test-hash" not in response.text
    assert headers["Authorization"].split()[1] not in response.text
    assert get_environment().jwt_secret_key.get_secret_value() not in response.text
    empty = client.get(
        "/admin/users", params={"after_id": MAX_USER_ID}, headers=headers
    )
    assert empty.json() == {"users": [], "next_after_id": None}


def test_listing_page_size_policies(client, administrator, db_session):
    _, headers = administrator
    db_session.execute(
        insert(UserModel),
        [
            {"email": f"page-{i}@example.com", "password_hash": "unused"}
            for i in range(MAX_PAGE_SIZE + 1)
        ],
    )
    db_session.commit()
    for page_size, expected_size in [
        (None, DEFAULT_PAGE_SIZE),
        (0, DEFAULT_PAGE_SIZE),
        (MAX_PAGE_SIZE + 1, MAX_PAGE_SIZE),
    ]:
        params = {} if page_size is None else {"page_size": page_size}
        response = client.get("/admin/users", params=params, headers=headers)
        assert response.status_code == status.HTTP_200_OK
        assert len(response.json()["users"]) == expected_size
        assert response.json()["next_after_id"] is not None


@pytest.mark.parametrize(
    "params",
    [
        {"approval_status": "invalid"},
        {"approval_status": "APPROVED"},
        {"page_size": -1},
        {"page_size": "abc"},
        {"page_size": "1.5"},
        {"after_id": 0},
        {"after_id": -1},
        {"after_id": "abc"},
        {"after_id": MAX_USER_ID + 1},
    ],
)
def test_invalid_list_queries(client, administrator, params):
    _, headers = administrator
    assert (
        client.get("/admin/users", params=params, headers=headers).status_code
        == status.HTTP_422_UNPROCESSABLE_CONTENT
    )


@pytest.mark.parametrize(
    "action,desired",
    [("approve", ApprovalStatus.APPROVED), ("reject", ApprovalStatus.REJECTED)],
)
@pytest.mark.parametrize("initial", list(ApprovalStatus))
@pytest.mark.parametrize("active", [True, False])
def test_employee_transitions_preserve_other_fields(
    client, administrator, employee, db_session, action, desired, initial, active
):
    _, headers = administrator
    employee.approval_status = initial
    employee.is_active = active
    db_session.commit()
    before = dict(
        db_session.execute(
            select(UserModel.__table__).where(UserModel.id == employee.id)
        )
        .one()
        ._mapping
    )
    response = decision(client, action, employee.id, headers)
    assert response.status_code == status.HTTP_200_OK
    assert set(response.json()) == _PUBLIC_FIELDS
    assert response.json()["approval_status"] == desired.value
    assert response.json()["is_active"] is active
    after = dict(
        db_session.execute(
            select(UserModel.__table__).where(UserModel.id == employee.id)
        )
        .one()
        ._mapping
    )
    assert after == {**before, "approval_status": desired}
    assert "private-test-hash" not in response.text


@pytest.mark.parametrize("action", ["approve", "reject"])
def test_repeated_actions_do_not_update_or_commit(
    client, administrator, employee, db_session, action
):
    _, headers = administrator
    assert (
        decision(client, action, employee.id, headers).status_code == status.HTTP_200_OK
    )
    statements, commits = [], []

    def observe(connection, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    def commit(connection):
        commits.append(connection)

    event.listen(test_engine, "before_cursor_execute", observe)
    event.listen(test_engine, "commit", commit)
    try:
        assert (
            decision(client, action, employee.id, headers).status_code
            == status.HTTP_200_OK
        )
    finally:
        event.remove(test_engine, "before_cursor_execute", observe)
        event.remove(test_engine, "commit", commit)
    assert commits == []
    assert all(
        sql.lstrip().upper().startswith(("SELECT", "SET TRANSACTION"))
        for sql in statements
    )
    assert sum("FOR UPDATE" in sql.upper() for sql in statements) == 1


@pytest.mark.parametrize("action", ["approve", "reject"])
def test_admin_targets_and_missing_targets(client, administrator, db_session, action):
    admin, headers = administrator
    before = snapshot(db_session)
    response = decision(client, action, admin.id, headers)
    assert response.status_code == status.HTTP_409_CONFLICT
    assert response.json() == {"detail": "Only employee approval can be changed"}
    assert (
        decision(client, action, MAX_USER_ID, headers).status_code
        == status.HTTP_404_NOT_FOUND
    )
    assert snapshot(db_session) == before


@pytest.mark.parametrize("user_id", [-1, 0, "abc", MAX_USER_ID + 1])
@pytest.mark.parametrize("action", ["approve", "reject"])
def test_invalid_target_ids(client, administrator, user_id, action):
    _, headers = administrator
    assert (
        decision(client, action, user_id, headers).status_code
        == status.HTTP_422_UNPROCESSABLE_CONTENT
    )


def test_registration_approval_rejection_flow(client, administrator):
    _, headers = administrator
    credentials = {"email": "new-employee@example.com", "password": PASSWORD}
    registered = client.post("/auth/register", json=credentials)
    assert registered.status_code == status.HTTP_201_CREATED
    user_id = registered.json()["id"]
    assert (
        client.post("/auth/login", json=credentials).status_code
        == status.HTTP_401_UNAUTHORIZED
    )
    assert (
        decision(client, "approve", user_id, headers).status_code == status.HTTP_200_OK
    )
    login = client.post("/auth/login", json=credentials)
    assert login.status_code == status.HTTP_200_OK
    employee_headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    assert (
        client.get("/customers", headers=employee_headers).status_code
        == status.HTTP_200_OK
    )
    assert (
        decision(client, "reject", user_id, headers).status_code == status.HTTP_200_OK
    )
    assert (
        client.get("/customers", headers=employee_headers).status_code
        == status.HTTP_401_UNAUTHORIZED
    )
    assert (
        client.post("/auth/login", json=credentials).status_code
        == status.HTTP_401_UNAUTHORIZED
    )
    assert (
        decision(client, "approve", user_id, headers).status_code == status.HTTP_200_OK
    )
    assert (
        client.get("/customers", headers=employee_headers).status_code
        == status.HTTP_200_OK
    )


@pytest.mark.parametrize("desired", [ApprovalStatus.APPROVED, ApprovalStatus.REJECTED])
@pytest.mark.parametrize("failure", ["flush", "commit"])
def test_transaction_failures_roll_back(
    employee, db_session, monkeypatch, desired, failure
):
    before = snapshot(db_session)
    with TestSessionLocal() as db:

        def fail(*args, **kwargs):
            raise SQLAlchemyError("private database details")

        with monkeypatch.context() as patch:
            patch.setattr(db, failure, fail)
            with pytest.raises(SQLAlchemyError):
                change_employee_approval(db, employee.id, desired)
        assert not db.in_transaction()
        assert db.is_active
    assert snapshot(db_session) == before
    # A separate transaction can lock and successfully change the same row.
    with TestSessionLocal() as db:
        assert (
            change_employee_approval(db, employee.id, desired).approval_status
            == desired
        )


@pytest.mark.parametrize(
    "first,second",
    [
        (ApprovalStatus.APPROVED, ApprovalStatus.REJECTED),
        (ApprovalStatus.REJECTED, ApprovalStatus.APPROVED),
    ],
)
def test_row_lock_serialises_opposing_decisions(employee, db_session, first, second):
    attempted = Event()
    worker_pid = []
    target_id = employee.id
    before = snapshot(db_session)

    def attempt():
        with TestSessionLocal() as db:
            db.execute(select(UserModel.id).where(UserModel.id == target_id))
            worker_pid.append(
                db.connection().connection.driver_connection.info.backend_pid
            )
            db.execute(
                text("SELECT set_config('lock_timeout', :timeout, true)"),
                {"timeout": f"{_WAIT_SECONDS}s"},
            )
            attempted.set()
            return change_employee_approval(db, target_id, second)

    with TestSessionLocal() as holder:
        holder.get(UserModel, target_id, with_for_update=True)
        with ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(attempt)
            try:
                assert attempted.wait(_WAIT_SECONDS)
                deadline = monotonic() + _WAIT_SECONDS
                while monotonic() < deadline:
                    blockers = db_session.scalar(
                        text("SELECT pg_blocking_pids(:pid)"), {"pid": worker_pid[0]}
                    )
                    if blockers:
                        break
                    Event().wait(_POLL_SECONDS)
                else:
                    pytest.fail("Competing approval did not wait on the real row lock")
                assert not future.done()
                assert (
                    change_employee_approval(holder, target_id, first).approval_status
                    == first
                )
                assert future.result(timeout=_WAIT_SECONDS).approval_status == second
            finally:
                holder.rollback()
    after = snapshot(db_session)
    assert after[0]._mapping == {**before[0]._mapping, "approval_status": second}


def test_database_errors_are_generic(client, administrator, employee, db_session):
    _, headers = administrator
    before = snapshot(db_session)

    def fail_write(connection, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("UPDATE USERS"):
            raise SQLAlchemyError("private connection details")

    event.listen(test_engine, "before_cursor_execute", fail_write)
    try:
        with TestClient(app, raise_server_exceptions=False) as safe_client:
            response = decision(safe_client, "approve", employee.id, headers)
    finally:
        event.remove(test_engine, "before_cursor_execute", fail_write)
    assert response.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR
    assert "private connection details" not in response.text
    assert snapshot(db_session) == before


def test_no_arbitrary_fields_or_activation(client, administrator, employee, db_session):
    _, headers = administrator
    employee.is_active = False
    db_session.commit()
    key, lifetime = get_jwt_configuration()
    employee_token = create_access_token(employee.id, key, lifetime)
    response = client.post(
        f"/admin/users/{employee.id}/approve",
        json={"role": "admin", "is_active": True, "email": "changed@example.com"},
        headers=headers,
    )
    assert response.status_code == status.HTTP_200_OK
    assert response.json()["role"] == UserRole.EMPLOYEE.value
    assert response.json()["is_active"] is False
    assert response.json()["email"] == employee.email
    assert (
        client.get(
            "/customers", headers={"Authorization": f"Bearer {employee_token}"}
        ).status_code
        == status.HTTP_401_UNAUTHORIZED
    )


def test_admin_openapi_security(client):
    schema = client.get("/openapi.json").json()
    for path, method in [
        ("/admin/users", "get"),
        ("/admin/users/{user_id}/approve", "post"),
        ("/admin/users/{user_id}/reject", "post"),
    ]:
        assert schema["paths"][path][method]["security"] == [{"HTTPBearer": []}]
