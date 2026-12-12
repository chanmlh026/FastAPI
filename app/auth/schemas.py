from typing import Annotated, Literal
from pydantic import (
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    SecretStr,
    StringConstraints,
)

from app.auth.constants import (
    MAX_EMAIL_LENGTH,
    MAX_PASSWORD_LENGTH,
    MIN_PASSWORD_LENGTH,
)

EmailStrProcessed = Annotated[
    EmailStr,
    StringConstraints(
        strip_whitespace=True, to_lower=True, max_length=MAX_EMAIL_LENGTH
    ),
]


class UserCreate(BaseModel):
    email: EmailStrProcessed = Field(
        description=(
            "Unicode email address normalised by email-validator; surrounding "
            "whitespace is removed and the entire address is lowercased."
        ),
    )
    password: SecretStr = Field(
        min_length=MIN_PASSWORD_LENGTH,
        max_length=MAX_PASSWORD_LENGTH,
        description=(
            f"{MIN_PASSWORD_LENGTH}–{MAX_PASSWORD_LENGTH} characters, "
            "including spaces and Unicode; never trimmed."
        ),
    )


class UserResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    email: str


class UserLogin(BaseModel):
    email: EmailStrProcessed = Field(
        description="Email address normalised exactly as for registration.",
    )
    password: SecretStr = Field(
        max_length=MAX_PASSWORD_LENGTH,
        description="Password as registered, including spaces and Unicode; never trimmed.",
    )


class TokenResponse(BaseModel):
    access_token: str = Field(repr=False)
    token_type: Literal["bearer"] = "bearer"
