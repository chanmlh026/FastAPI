from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from app.auth.constants import ApprovalStatus, MAX_USER_ID, UserRole

UserID = Annotated[int, Field(ge=1, le=MAX_USER_ID)]


class AdminUserResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    email: str
    role: UserRole
    approval_status: ApprovalStatus
    is_active: bool = Field(
        description=(
            "Whether the account is administratively enabled, not whether a login "
            "session exists. Authentication also requires approved status."
        )
    )
    created_at: datetime


class ListUsersResponse(BaseModel):
    users: list[AdminUserResponse]
    next_after_id: int | None
