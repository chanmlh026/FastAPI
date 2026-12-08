from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.admin.constants import DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE
from app.admin.schemas import AdminUserResponse, ListUsersResponse, UserID
from app.admin.service import (
    EmployeeRequired,
    UserNotFound,
    change_employee_approval,
    list_users,
)
from app.auth.constants import ApprovalStatus
from app.auth.dependencies import require_admin
from app.db.database import get_db

router = APIRouter(
    prefix="/admin/users",
    tags=["admin"],
    dependencies=[Depends(require_admin)],
    responses={
        status.HTTP_401_UNAUTHORIZED: {"description": "Could not validate credentials"},
        status.HTTP_403_FORBIDDEN: {"description": "Permission denied"},
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "description": "Authentication unavailable"
        },
    },
)
DatabaseSession = Annotated[Session, Depends(get_db)]
_DECISION_RESPONSES = {
    status.HTTP_404_NOT_FOUND: {"description": "User not found"},
    status.HTTP_409_CONFLICT: {"description": "Only employee approval can be changed"},
}


@router.get("", response_model=ListUsersResponse)
def get_users(
    db: DatabaseSession,
    approval_status: ApprovalStatus | None = None,
    after_id: UserID | None = None,
    page_size: Annotated[
        int,
        Query(
            ge=0,
            description=f"Default {DEFAULT_PAGE_SIZE} (also for 0); capped at {MAX_PAGE_SIZE}.",
        ),
    ] = DEFAULT_PAGE_SIZE,
) -> ListUsersResponse:
    """List accounts by ascending ID. Keep approval_status unchanged between pages."""
    size = min(page_size or DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE)
    return list_users(db, approval_status, after_id, size)


def _change_approval(
    db: Session, user_id: int, approval_status: ApprovalStatus
) -> AdminUserResponse:
    try:
        return change_employee_approval(db, user_id, approval_status)
    except UserNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "User not found") from None
    except EmployeeRequired:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Only employee approval can be changed"
        ) from None


@router.post(
    "/{user_id}/approve",
    response_model=AdminUserResponse,
    responses=_DECISION_RESPONSES,
)
def approve_employee(user_id: UserID, db: DatabaseSession) -> AdminUserResponse:
    """Approve an employee without activating them. Repeated approval is a no-op."""
    return _change_approval(db, user_id, ApprovalStatus.APPROVED)


@router.post(
    "/{user_id}/reject", response_model=AdminUserResponse, responses=_DECISION_RESPONSES
)
def reject_employee(user_id: UserID, db: DatabaseSession) -> AdminUserResponse:
    """Reject an employee; their next protected request is denied. Reversible and idempotent."""
    return _change_approval(db, user_id, ApprovalStatus.REJECTED)
