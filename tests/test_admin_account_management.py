from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from secrets import token_hex
from threading import Event
from time import monotonic

import pytest
from fastapi import status
from fastapi.testclient import TestClient
from sqlalchemy import event, func, select, text
from sqlalchemy.exc import SQLAlchemyError

from app.admin.constants import AccountAction
from app.admin.service import change_account, coordinate_management
from app.auth.constants import ApprovalStatus, MAX_USER_ID, UserRole
from app.auth.models import UserModel
from app.auth.tokens import create_access_token
from app.core.config import get_jwt_configuration
from app.db.database import get_db
from app.main import app
from tests.conftest import TestSessionLocal, test_engine

_WAIT_SECONDS = 10
_POLL_SECONDS = 0.01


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
def admin(customer_auth_user_factory):
    return customer_auth_user_factory(UserRole.ADMIN)


@pytest.fixture
def target(db_session):
    user = UserModel(
        email=f"{token_hex()}@example.com",
        password_hash="private-target-hash",
        role=UserRole.EMPLOYEE,
        approval_status=ApprovalStatus.APPROVED,
        is_active=True,
    )
    db_session.add(user)
    db_session.commit()
    return user


def request(client, action, user_id, headers):
    return client.post(f"/admin/users/{user_id}/{action}", headers=headers)


def snapshot(db_session, user_id):
    return dict(
        db_session.execute(select(UserModel.__table__).where(UserModel.id == user_id))
        .one()
        ._mapping
    )


def eligible_count(db_session):
    return db_session.scalar(
        select(func.count())
        .select_from(UserModel)
        .where(
            UserModel.role == UserRole.ADMIN,
            UserModel.is_active.is_(True),
            UserModel.approval_status == ApprovalStatus.APPROVED,
        )
    )


@pytest.mark.parametrize("action", list(AccountAction))
@pytest.mark.parametrize("role", list(UserRole))
@pytest.mark.parametrize("approval", list(ApprovalStatus))
@pytest.mark.parametrize("active", [True, False])
def test_transitions_preserve_independent_fields(
    client, admin, target, db_session, action, role, approval, active
):
    _, headers = admin
    target.role, target.approval_status, target.is_active = role, approval, active
    db_session.commit()
    before = snapshot(db_session, target.id)
    response = request(client, action, target.id, headers)
    if (
        action == AccountAction.PROMOTE
        and role == UserRole.EMPLOYEE
        and approval != ApprovalStatus.APPROVED
    ):
        assert response.status_code == status.HTTP_409_CONFLICT
        assert response.json() == {"detail": "Only approved employees can be promoted"}
        assert snapshot(db_session, target.id) == before
    else:
        assert response.status_code == status.HTTP_200_OK
        expected = dict(before)
        if action in (AccountAction.PROMOTE, AccountAction.DEMOTE):
            expected["role"] = (
                UserRole.ADMIN if action == AccountAction.PROMOTE else UserRole.EMPLOYEE
            )
        else:
            expected["is_active"] = action == AccountAction.ACTIVATE
        assert snapshot(db_session, target.id) == expected
        assert set(response.json()) == {
            "id",
            "email",
            "role",
            "approval_status",
            "is_active",
            "created_at",
        }
        assert "private-target-hash" not in response.text
    assert eligible_count(db_session) >= 1


@pytest.mark.parametrize("action", list(AccountAction))
def test_repeated_actions_do_not_write_or_commit(client, admin, target, action):
    _, headers = admin
    assert request(client, action, target.id, headers).status_code == status.HTTP_200_OK
    statements, commits = [], []

    def observe(connection, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    def commit(connection):
        commits.append(connection)

    event.listen(test_engine, "before_cursor_execute", observe)
    event.listen(test_engine, "commit", commit)
    try:
        assert (
            request(client, action, target.id, headers).status_code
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


@pytest.mark.parametrize("action", [AccountAction.DEMOTE, AccountAction.DEACTIVATE])
@pytest.mark.parametrize("extra", [None, "inactive", "pending", "rejected"])
def test_last_eligible_admin_is_protected(
    client, admin, customer_auth_user_factory, db_session, action, extra
):
    actor, headers = admin
    if extra:
        other, other_headers = customer_auth_user_factory(UserRole.ADMIN)
        if extra == "inactive":
            other.is_active = False
        else:
            other.approval_status = ApprovalStatus(extra)
        db_session.commit()
        assert (
            request(client, action, actor.id, other_headers).status_code
            == status.HTTP_401_UNAUTHORIZED
        )
    before = snapshot(db_session, actor.id)
    response = request(client, action, actor.id, headers)
    assert response.status_code == status.HTTP_409_CONFLICT
    assert response.json() == {
        "detail": "Cannot remove the last eligible administrator"
    }
    assert snapshot(db_session, actor.id) == before
    assert eligible_count(db_session) == 1
    assert (
        request(client, AccountAction.PROMOTE, actor.id, headers).status_code
        == status.HTTP_200_OK
    )
    assert (
        request(client, AccountAction.ACTIVATE, actor.id, headers).status_code
        == status.HTTP_200_OK
    )


@pytest.mark.parametrize("action", [AccountAction.DEMOTE, AccountAction.DEACTIVATE])
def test_self_removal_with_two_then_last_removal_refused(
    client, admin, customer_auth_user_factory, db_session, action
):
    actor, headers = admin
    other, other_headers = customer_auth_user_factory(UserRole.ADMIN)
    assert request(client, action, actor.id, headers).status_code == status.HTTP_200_OK
    assert (
        request(client, action, other.id, other_headers).status_code
        == status.HTTP_409_CONFLICT
    )
    assert eligible_count(db_session) == 1
    # Former eligible administrator cannot use an old JWT to bypass protection.
    assert request(client, action, other.id, headers).status_code in (
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_403_FORBIDDEN,
    )


@pytest.mark.parametrize("action", list(AccountAction))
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
def test_management_security(
    client, admin, target, customer_auth_user_factory, db_session, action, failure
):
    actor, headers = admin
    if failure == "missing":
        headers = {}
    elif failure == "invalid":
        headers = {"Authorization": "Bearer invalid.token"}
    elif failure == "expired":
        key, _ = get_jwt_configuration()
        headers = {
            "Authorization": f"Bearer {create_access_token(actor.id, key, -timedelta(minutes=1))}"
        }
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
    before = snapshot(db_session, target.id)
    response = request(client, action, target.id, headers)
    assert response.status_code == (
        status.HTTP_403_FORBIDDEN
        if failure == "employee"
        else status.HTTP_401_UNAUTHORIZED
    )
    assert response.json() == {
        "detail": (
            "Permission denied"
            if failure == "employee"
            else "Could not validate credentials"
        )
    }
    if failure != "employee":
        assert response.headers["www-authenticate"] == "Bearer"
    assert snapshot(db_session, target.id) == before


@pytest.mark.parametrize("action", list(AccountAction))
@pytest.mark.parametrize("user_id", [0, -1, "abc", MAX_USER_ID + 1, MAX_USER_ID])
def test_target_errors(client, admin, action, user_id):
    _, headers = admin
    expected = (
        status.HTTP_404_NOT_FOUND
        if user_id == MAX_USER_ID
        else status.HTTP_422_UNPROCESSABLE_CONTENT
    )
    assert request(client, action, user_id, headers).status_code == expected


def wait_for_blockers(db_session, pids):
    deadline = monotonic() + _WAIT_SECONDS
    while monotonic() < deadline:
        if pids and all(
            db_session.scalar(text("SELECT pg_blocking_pids(:pid)"), {"pid": pid})
            for pid in list(pids)
        ):
            return
        Event().wait(_POLL_SECONDS)
    pytest.fail("Expected PostgreSQL lock wait was not observed")


@pytest.mark.parametrize(
    "kind",
    [
        "self-demote",
        "self-deactivate",
        "cross-demote",
        "cross-deactivate",
        "promote-demote",
        "promote-deactivate",
        "promote-reject",
        "same-target",
    ],
)
@pytest.mark.parametrize("isolation", ["READ COMMITTED", "REPEATABLE READ"])
def test_concurrent_management(
    client,
    admin,
    target,
    customer_auth_user_factory,
    db_session,
    monkeypatch,
    kind,
    isolation,
):
    actor, headers = admin
    other, other_headers = customer_auth_user_factory(UserRole.ADMIN)

    def isolated_db():
        with TestSessionLocal(
            bind=test_engine.execution_options(isolation_level=isolation)
        ) as db:
            yield db

    monkeypatch.setitem(app.dependency_overrides, get_db, isolated_db)
    if kind.startswith("self-"):
        action = kind.removeprefix("self-")
        jobs = [(action, actor.id, headers), (action, other.id, other_headers)]
    elif kind.startswith("cross-"):
        action = kind.removeprefix("cross-")
        jobs = [(action, other.id, headers), (action, actor.id, other_headers)]
    elif kind == "same-target":
        jobs = [
            ("deactivate", target.id, headers),
            ("activate", target.id, other_headers),
        ]
    else:
        jobs = [
            ("promote", target.id, headers),
            (kind.removeprefix("promote-"), target.id, other_headers),
        ]
    pids, attempted = [], Event()

    def observe(connection, cursor, statement, parameters, context, executemany):
        if "pg_advisory_xact_lock" in statement:
            pids.append(cursor.connection.info.backend_pid)
            if len(pids) == 2:
                attempted.set()

    with TestSessionLocal() as holder:
        coordinate_management(holder, actor.id)
        event.listen(test_engine, "before_cursor_execute", observe)
        try:
            with ThreadPoolExecutor(max_workers=2) as executor:
                futures = [executor.submit(request, client, *job) for job in jobs]
                try:
                    assert attempted.wait(_WAIT_SECONDS)
                    wait_for_blockers(db_session, pids)
                finally:
                    holder.rollback()
                results = [future.result(timeout=_WAIT_SECONDS) for future in futures]
        finally:
            event.remove(test_engine, "before_cursor_execute", observe)
            holder.rollback()
    codes = sorted(r.status_code for r in results)
    if kind.startswith("self-"):
        assert codes == [status.HTTP_200_OK, status.HTTP_409_CONFLICT]
        assert eligible_count(db_session) == 1
    elif kind.startswith("cross-"):
        denied = (
            status.HTTP_403_FORBIDDEN
            if kind.endswith("demote")
            else status.HTTP_401_UNAUTHORIZED
        )
        assert codes == [status.HTTP_200_OK, denied]
        assert eligible_count(db_session) == 1
    elif kind == "promote-reject":
        assert codes == [status.HTTP_200_OK, status.HTTP_409_CONFLICT]
    else:
        assert codes == [status.HTTP_200_OK, status.HTTP_200_OK]
    assert eligible_count(db_session) >= 1
    row = snapshot(db_session, target.id)
    assert row["password_hash"] == "private-target-hash"
    if kind == "promote-deactivate":
        assert row["role"] == UserRole.ADMIN and row["is_active"] is False
    if kind == "same-target":
        # The response from the second committed decision matches the final state.
        assert row["is_active"] in [r.json()["is_active"] for r in results]


@pytest.mark.parametrize(
    "loss,expected",
    [
        (AccountAction.DEMOTE, status.HTTP_403_FORBIDDEN),
        (AccountAction.DEACTIVATE, status.HTTP_401_UNAUTHORIZED),
    ],
)
@pytest.mark.parametrize("action", ["promote", "activate", "approve", "reject"])
def test_waiting_actor_is_reauthorised(
    client,
    admin,
    target,
    customer_auth_user_factory,
    db_session,
    loss,
    expected,
    action,
):
    actor, _ = admin
    other, other_headers = customer_auth_user_factory(UserRole.ADMIN)
    before = snapshot(db_session, target.id)
    pids, attempted = [], Event()

    def observe(connection, cursor, statement, parameters, context, executemany):
        if "pg_advisory_xact_lock" in statement:
            pids.append(cursor.connection.info.backend_pid)
            attempted.set()

    with TestSessionLocal() as holder:
        coordinate_management(holder, actor.id)
        event.listen(test_engine, "before_cursor_execute", observe)
        try:
            with ThreadPoolExecutor(max_workers=1) as executor:
                future = executor.submit(
                    request, client, action, target.id, other_headers
                )
                try:
                    assert attempted.wait(_WAIT_SECONDS)
                    wait_for_blockers(db_session, pids)
                    change_account(holder, other.id, loss)
                finally:
                    holder.rollback()
                response = future.result(timeout=_WAIT_SECONDS)
        finally:
            event.remove(test_engine, "before_cursor_execute", observe)
            holder.rollback()
    assert response.status_code == expected
    if expected == status.HTTP_401_UNAUTHORIZED:
        assert response.headers["www-authenticate"] == "Bearer"
    assert snapshot(db_session, target.id) == before
    assert eligible_count(db_session) == 1


@pytest.mark.parametrize("failure", ["flush", "commit"])
def test_failures_rollback_and_release_all_locks(
    admin, target, db_session, monkeypatch, failure
):
    actor, _ = admin
    before = snapshot(db_session, target.id)
    with TestSessionLocal() as db:
        coordinate_management(db, actor.id)

        def fail(*args, **kwargs):
            raise SQLAlchemyError("private database details")

        with monkeypatch.context() as patch:
            patch.setattr(db, failure, fail)
            with pytest.raises(SQLAlchemyError):
                change_account(db, target.id, AccountAction.PROMOTE)
        assert not db.in_transaction()
    assert snapshot(db_session, target.id) == before
    with TestSessionLocal() as db:
        coordinate_management(db, actor.id)
        assert (
            change_account(db, target.id, AccountAction.PROMOTE).role == UserRole.ADMIN
        )


def test_old_jwt_reflects_role_and_activation(
    client, admin, customer_auth_user_factory
):
    _, headers = admin
    user, old_headers = customer_auth_user_factory()
    assert (
        client.get("/admin/users", headers=old_headers).status_code
        == status.HTTP_403_FORBIDDEN
    )
    assert (
        request(client, "promote", user.id, headers).status_code == status.HTTP_200_OK
    )
    assert (
        client.get("/admin/users", headers=old_headers).status_code
        == status.HTTP_200_OK
    )
    assert (
        request(client, "deactivate", user.id, headers).status_code
        == status.HTTP_200_OK
    )
    assert (
        client.get("/customers", headers=old_headers).status_code
        == status.HTTP_401_UNAUTHORIZED
    )
    assert (
        request(client, "activate", user.id, headers).status_code == status.HTTP_200_OK
    )
    assert (
        client.get("/admin/users", headers=old_headers).status_code
        == status.HTTP_200_OK
    )
    assert request(client, "demote", user.id, headers).status_code == status.HTTP_200_OK
    assert (
        client.get("/admin/users", headers=old_headers).status_code
        == status.HTTP_403_FORBIDDEN
    )
    assert (
        client.get("/customers", headers=old_headers).status_code == status.HTTP_200_OK
    )
    assert (
        client.delete("/customers/1", headers=old_headers).status_code
        == status.HTTP_403_FORBIDDEN
    )


@pytest.mark.parametrize("approval", [ApprovalStatus.PENDING, ApprovalStatus.REJECTED])
def test_activation_never_grants_approval(client, admin, target, db_session, approval):
    _, headers = admin
    target.approval_status, target.is_active = approval, False
    db_session.commit()
    key, lifetime = get_jwt_configuration()
    old_headers = {
        "Authorization": f"Bearer {create_access_token(target.id, key, lifetime)}"
    }
    assert (
        request(client, "activate", target.id, headers).status_code
        == status.HTTP_200_OK
    )
    assert (
        client.get("/customers", headers=old_headers).status_code
        == status.HTTP_401_UNAUTHORIZED
    )


def test_database_failure_response_is_generic(client, admin, target, db_session):
    _, headers = admin
    before = snapshot(db_session, target.id)

    def fail_write(connection, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("UPDATE USERS"):
            raise SQLAlchemyError("private connection and secret details")

    event.listen(test_engine, "before_cursor_execute", fail_write)
    try:
        with TestClient(app, raise_server_exceptions=False) as safe_client:
            response = request(safe_client, "promote", target.id, headers)
    finally:
        event.remove(test_engine, "before_cursor_execute", fail_write)
    assert response.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR
    assert "private connection and secret details" not in response.text
    assert snapshot(db_session, target.id) == before
    assert (
        request(client, "promote", target.id, headers).status_code == status.HTTP_200_OK
    )


def test_arbitrary_fields_do_not_grant_approval_or_activation(
    client, admin, target, db_session
):
    _, headers = admin
    target.is_active = False
    db_session.commit()
    before = snapshot(db_session, target.id)
    response = client.post(
        f"/admin/users/{target.id}/promote",
        headers=headers,
        json={
            "is_active": True,
            "approval_status": "rejected",
            "email": "changed@example.com",
            "password": "secret-input",
        },
    )
    assert response.status_code == status.HTTP_200_OK
    assert snapshot(db_session, target.id) == {**before, "role": UserRole.ADMIN}
    assert "secret-input" not in response.text


def test_openapi(client):
    schema = client.get("/openapi.json").json()
    for action in AccountAction:
        assert schema["paths"][f"/admin/users/{{user_id}}/{action}"]["post"][
            "security"
        ] == [{"HTTPBearer": []}]
