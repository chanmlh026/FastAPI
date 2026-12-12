from fastapi import APIRouter, HTTPException, Response, status

from app.auth.constants import (
    AUTHENTICATION_UNAVAILABLE,
    EMAIL_ALREADY_REGISTERED,
    INVALID_CREDENTIALS,
)
from app.auth.errors import unauthenticated
from app.auth.schemas import TokenResponse, UserCreate, UserLogin, UserResponse
from app.auth.service import (
    EmailAlreadyRegistered,
    InvalidCredentials,
    login_user,
    register_user,
)
from app.core.config import JWTConfigurationError
from app.db.dependencies import DatabaseSession

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post(
    "/register",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
    responses={status.HTTP_409_CONFLICT: {"description": EMAIL_ALREADY_REGISTERED}},
)
def register(user: UserCreate, db: DatabaseSession):
    """Create a pending employee. Email uniqueness is case-insensitive; no token is issued."""
    try:
        return register_user(db, user)
    except EmailAlreadyRegistered:
        raise HTTPException(
            status.HTTP_409_CONFLICT, EMAIL_ALREADY_REGISTERED
        ) from None


@router.post(
    "/login",
    response_model=TokenResponse,
    responses={
        status.HTTP_401_UNAUTHORIZED: {"description": INVALID_CREDENTIALS},
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "description": AUTHENTICATION_UNAVAILABLE
        },
    },
)
def login(
    credentials: UserLogin,
    db: DatabaseSession,
    response: Response,
):
    """Issue a JWT signed using HS256 to an active, approved user."""
    try:
        token = login_user(db, credentials)
    except InvalidCredentials:
        raise unauthenticated(INVALID_CREDENTIALS) from None
    except JWTConfigurationError:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, AUTHENTICATION_UNAVAILABLE
        ) from None
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    return token
