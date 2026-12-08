from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.admin.schemas import AdminUserResponse, ListUsersResponse
from app.admin.constants import AccountAction
from app.auth.constants import ApprovalStatus, UserRole
from app.auth.models import UserModel


class UserNotFound(Exception):
    pass


class EmployeeRequired(Exception):
    pass


class ActorIneligible(Exception):
    pass


class ActorForbidden(Exception):
    pass


class AccountConflict(Exception):
    """Safe business-state conflict message."""


# Separate from bootstrap's CAPI/ADMN lock: bootstrap only adds administrators.
_MANAGEMENT_LOCK_NAMESPACE = int.from_bytes(b"CAPI", "big")
_MANAGEMENT_LOCK_ID = int.from_bytes(b"MGMT", "big")


def coordinate_management(db: Session, actor_id: int) -> UserModel:
    """Replace the read-only authentication transaction; coordinate before any row lock."""
    try:
        db.rollback()
        db.execute(text("SET TRANSACTION ISOLATION LEVEL READ COMMITTED"))
        db.execute(
            text("SELECT pg_advisory_xact_lock(:namespace, :lock_id)"),
            {
                "namespace": _MANAGEMENT_LOCK_NAMESPACE,
                "lock_id": _MANAGEMENT_LOCK_ID,
            },
        )
        actor = db.scalar(
            select(UserModel)
            .where(UserModel.id == actor_id)
            .execution_options(populate_existing=True)
        )
        if (
            actor is None
            or not actor.is_active
            or actor.approval_status != ApprovalStatus.APPROVED
        ):
            raise ActorIneligible()
        if actor.role != UserRole.ADMIN:
            raise ActorForbidden()
        return actor
    except BaseException:
        db.rollback()
        raise


def change_account(
    db: Session, user_id: int, action: AccountAction
) -> AdminUserResponse:
    """Run within the coordinated transaction established by the management dependency."""
    try:
        user = db.scalar(
            select(UserModel)
            .where(UserModel.id == user_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if user is None:
            raise UserNotFound()
        role, active = user.role, user.is_active
        if action == AccountAction.PROMOTE:
            if (
                role != UserRole.ADMIN
                and user.approval_status != ApprovalStatus.APPROVED
            ):
                raise AccountConflict("Only approved employees can be promoted")
            role = UserRole.ADMIN
        elif action == AccountAction.DEMOTE:
            role = UserRole.EMPLOYEE
        elif action == AccountAction.ACTIVATE:
            active = True
        elif action == AccountAction.DEACTIVATE:
            active = False
        else:
            raise ValueError("Unsupported account action")
        was_eligible = (
            user.role == UserRole.ADMIN
            and user.is_active
            and user.approval_status == ApprovalStatus.APPROVED
        )
        remains_eligible = (
            role == UserRole.ADMIN
            and active
            and user.approval_status == ApprovalStatus.APPROVED
        )
        if was_eligible and not remains_eligible:
            eligible_count = db.scalar(
                select(func.count())
                .select_from(UserModel)
                .where(
                    UserModel.role == UserRole.ADMIN,
                    UserModel.is_active.is_(True),
                    UserModel.approval_status == ApprovalStatus.APPROVED,
                )
            )
            if eligible_count <= 1:
                raise AccountConflict("Cannot remove the last eligible administrator")
        if user.role == role and user.is_active == active:
            response = AdminUserResponse.model_validate(user)
            db.rollback()
            return response
        user.role, user.is_active = role, active
        db.flush()
        response = AdminUserResponse.model_validate(user)
        db.commit()
        return response
    except BaseException:
        db.rollback()
        raise


def list_users(
    db: Session, approval_status: ApprovalStatus | None, after_id: int | None, size: int
) -> ListUsersResponse:
    # Select only management fields; password hashes need not leave PostgreSQL.
    statement = select(
        UserModel.id,
        UserModel.email,
        UserModel.role,
        UserModel.approval_status,
        UserModel.is_active,
        UserModel.created_at,
    ).order_by(UserModel.id)
    if approval_status is not None:
        statement = statement.where(UserModel.approval_status == approval_status)
    if after_id is not None:
        statement = statement.where(UserModel.id > after_id)
    rows = db.execute(statement.limit(size + 1)).all()
    users = [AdminUserResponse.model_validate(row) for row in rows[:size]]
    return ListUsersResponse(
        users=users, next_after_id=users[-1].id if len(rows) > size else None
    )


def change_employee_approval(
    db: Session, user_id: int, approval_status: ApprovalStatus
) -> AdminUserResponse:
    """Finish the coordinated approval transaction established by the API dependency."""
    try:
        user = db.scalar(
            select(UserModel)
            .where(UserModel.id == user_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if user is None:
            raise UserNotFound()
        if user.role != UserRole.EMPLOYEE:
            raise EmployeeRequired()
        if user.approval_status == approval_status:
            response = AdminUserResponse.model_validate(user)
            # Release the row lock without an UPDATE or an unnecessary commit.
            db.rollback()
            return response
        user.approval_status = approval_status
        db.flush()
        response = AdminUserResponse.model_validate(user)
        db.commit()
        return response
    except BaseException:
        db.rollback()
        raise
