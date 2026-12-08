from sqlalchemy import select
from sqlalchemy.orm import Session

from app.admin.schemas import AdminUserResponse, ListUsersResponse
from app.auth.constants import ApprovalStatus, UserRole
from app.auth.models import UserModel


class UserNotFound(Exception):
    pass


class EmployeeRequired(Exception):
    pass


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
    """Own the request transaction, including the read started by authentication."""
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
