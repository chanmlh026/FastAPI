from datetime import datetime

from sqlalchemy import Boolean, DateTime, Enum, Index, String, Text, func, true
from sqlalchemy.orm import Mapped, mapped_column

from app.auth.constants import (
    ApprovalStatus,
    EMAIL_UNIQUE_INDEX,
    MAX_EMAIL_LENGTH,
    UserRole,
)
from app.db.database import Base


class UserModel(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(MAX_EMAIL_LENGTH), nullable=False)
    password_hash: Mapped[str] = mapped_column(Text, nullable=False)
    # Administratively enabled, not a login-session indicator. Authentication
    # also requires approval_status == approved.
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=true()
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    role: Mapped[UserRole] = mapped_column(
        Enum(
            UserRole,
            native_enum=False,
            create_constraint=True,
            name="ck_users_role",
            values_callable=lambda enum: [value.value for value in enum],
        ),
        nullable=False,
        default=UserRole.EMPLOYEE,
        server_default=UserRole.EMPLOYEE.value,
    )
    approval_status: Mapped[ApprovalStatus] = mapped_column(
        Enum(
            ApprovalStatus,
            native_enum=False,
            create_constraint=True,
            name="ck_users_approval_status",
            values_callable=lambda enum: [value.value for value in enum],
        ),
        nullable=False,
        default=ApprovalStatus.PENDING,
        server_default=ApprovalStatus.PENDING.value,
    )

    __table_args__ = (Index(EMAIL_UNIQUE_INDEX, func.lower(email), unique=True),)
