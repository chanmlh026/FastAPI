from datetime import UTC, datetime, timedelta
import re

import jwt

from app.auth.constants import JWT_ALGORITHM
from app.core.config import JWTConfigurationError

# PostgreSQL users.id is a signed INTEGER (SERIAL).
_MAX_USER_ID = 2**31 - 1


def decode_access_token(token: str, key: bytes) -> int:
    """Verify an access token and return its validated PostgreSQL user ID."""
    claims = jwt.decode(
        token,
        key,
        algorithms=[JWT_ALGORITHM],
        options={"require": ["sub", "iat", "exp"]},
    )
    # PyJWT accepts some coercible NumericDates; our issuer emits integers only.
    if (
        type(claims["iat"]) is not int
        or type(claims["exp"]) is not int
        or claims["iat"] < 0
        or claims["exp"] <= claims["iat"]
    ):
        raise jwt.InvalidTokenError()
    subject = claims["sub"]
    if (
        not isinstance(subject, str)
        or len(subject) > len(str(_MAX_USER_ID))
        or re.fullmatch(r"[1-9][0-9]*", subject) is None
        or int(subject) > _MAX_USER_ID
    ):
        raise jwt.InvalidTokenError()
    return int(subject)


def create_access_token(user_id: int, key: bytes, lifetime: timedelta) -> str:
    issued_at = datetime.now(UTC)
    try:
        expires_at = issued_at + lifetime
    except OverflowError:
        raise JWTConfigurationError() from None
    return jwt.encode(
        {"sub": str(user_id), "iat": issued_at, "exp": expires_at},
        key,
        algorithm=JWT_ALGORITHM,
    )
