from typing import Annotated

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jwt import InvalidTokenError
from sqlalchemy import select

from app.auth.constants import AUTHENTICATION_UNAVAILABLE, ApprovalStatus, UserRole
from app.auth.errors import forbidden, unauthenticated
from app.auth.models import UserModel
from app.auth.tokens import decode_access_token
from app.core.config import JWTConfigurationError, get_jwt_configuration
from app.db.dependencies import DatabaseSession

_bearer = HTTPBearer(auto_error=False)


def get_current_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    db: DatabaseSession,
) -> UserModel:
    """Authenticate an active, approved database user; roles remain database-backed."""
    if credentials is None:
        raise unauthenticated()
    try:
        key, _ = get_jwt_configuration()
    except JWTConfigurationError:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, AUTHENTICATION_UNAVAILABLE
        ) from None
    try:
        user_id = decode_access_token(credentials.credentials, key)
    except InvalidTokenError:
        raise unauthenticated() from None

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
        raise unauthenticated()
    return user


def require_admin(
    user: Annotated[UserModel, Depends(get_current_user)],
) -> UserModel:
    """Authorize administrators using the authenticated user's current database role."""
    if user.role != UserRole.ADMIN:
        raise forbidden()
    return user
