from typing import Annotated

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jwt import InvalidTokenError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.constants import ApprovalStatus, UserRole
from app.auth.models import UserModel
from app.auth.tokens import decode_access_token
from app.core.config import JWTConfigurationError, get_jwt_configuration
from app.db.database import get_db

_bearer = HTTPBearer(auto_error=False)


def get_current_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    db: Annotated[Session, Depends(get_db)],
) -> UserModel:
    """Authenticate an active, approved database user; roles remain database-backed."""
    unauthorized = HTTPException(
        status.HTTP_401_UNAUTHORIZED,
        "Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )
    if credentials is None:
        raise unauthorized
    try:
        key, _ = get_jwt_configuration()
    except JWTConfigurationError:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "Authentication unavailable"
        ) from None
    try:
        user_id = decode_access_token(credentials.credentials, key)
    except InvalidTokenError:
        raise unauthorized from None

    # Refresh even an existing identity-map entry and never flush pending writes.
    with db.no_autoflush:
        user = db.scalar(
            select(UserModel)
            .where(UserModel.id == user_id)
            .execution_options(populate_existing=True)
        )
    if (
        user is None
        or not user.is_active
        or user.approval_status != ApprovalStatus.APPROVED
    ):
        raise unauthorized
    return user


def require_admin(
    user: Annotated[UserModel, Depends(get_current_user)],
) -> UserModel:
    """Authorize administrators using the authenticated user's current database role."""
    if user.role != UserRole.ADMIN:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Permission denied")
    return user
