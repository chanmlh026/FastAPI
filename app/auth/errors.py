from fastapi import HTTPException, status

from app.auth.constants import CREDENTIALS_VALIDATION_ERROR, PERMISSION_DENIED


def unauthenticated(detail: str = CREDENTIALS_VALIDATION_ERROR) -> HTTPException:
    return HTTPException(
        status.HTTP_401_UNAUTHORIZED,
        detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


def forbidden() -> HTTPException:
    return HTTPException(status.HTTP_403_FORBIDDEN, PERMISSION_DENIED)
