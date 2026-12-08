"""One-time administrator creation; no public registration behavior is changed."""

from psycopg.errors import UniqueViolation
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth.constants import ApprovalStatus, EMAIL_UNIQUE_INDEX, UserRole
from app.auth.models import UserModel
from app.auth.passwords import hash_password
from app.auth.schemas import UserCreate, UserResponse

# Stable two-int PostgreSQL lock key: Customer API / administrator bootstrap.
# Every bootstrap process for this database must use the same key.
_LOCK_NAMESPACE = int.from_bytes(b"CAPI", "big")
_LOCK_ID = int.from_bytes(b"ADMN", "big")


class BootstrapRefused(Exception):
    """Expected refusal with an operator-safe message, never credential values."""


def bootstrap_administrator(db: Session, credentials: UserCreate) -> UserResponse:
    """Own a fresh session's transaction, rolling back all failed attempts."""
    try:
        with db.begin():
            # A waiter must see the preceding bootstrap's commit after locking,
            # even when the server's default isolation is REPEATABLE READ.
            db.execute(text("SET TRANSACTION ISOLATION LEVEL READ COMMITTED"))
            db.execute(
                text("SELECT pg_advisory_xact_lock(:namespace, :lock_id)"),
                {"namespace": _LOCK_NAMESPACE, "lock_id": _LOCK_ID},
            )
            if (
                db.scalar(
                    select(UserModel.id)
                    .where(UserModel.role == UserRole.ADMIN)
                    .limit(1)
                )
                is not None
            ):
                raise BootstrapRefused(
                    "An administrator already exists; bootstrap refused."
                )
            if (
                db.scalar(
                    select(UserModel.id).where(
                        func.lower(UserModel.email)
                        == func.lower(str(credentials.email))
                    )
                )
                is not None
            ):
                raise BootstrapRefused("Email already registered; bootstrap refused.")
            user = UserModel(
                email=str(credentials.email),
                password_hash=hash_password(credentials.password.get_secret_value()),
                role=UserRole.ADMIN,
                approval_status=ApprovalStatus.APPROVED,
                is_active=True,
            )
            db.add(user)
            db.flush()
            response = UserResponse(id=user.id, email=user.email)
        return response
    except IntegrityError as exc:
        # Public registration does not take the bootstrap lock. The existing
        # unique index is the final arbiter if it wins a concurrent email race.
        if (
            isinstance(exc.orig, UniqueViolation)
            and exc.orig.diag.constraint_name == EMAIL_UNIQUE_INDEX
        ):
            raise BootstrapRefused(
                "Email already registered; bootstrap refused."
            ) from None
        raise
