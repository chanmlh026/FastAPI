from app.auth.constants import MAX_PASSWORD_LENGTH, MIN_PASSWORD_LENGTH
from app.main import app


def test_openapi_validation_and_account_descriptions():
    schema = app.openapi()
    password = schema["components"]["schemas"]["UserCreate"]["properties"]["password"]
    assert password["minLength"] == MIN_PASSWORD_LENGTH
    assert password["maxLength"] == MAX_PASSWORD_LENGTH
    assert password["description"] == (
        f"{MIN_PASSWORD_LENGTH}–{MAX_PASSWORD_LENGTH} characters, "
        "including spaces and Unicode; never trimmed."
    )
    assert schema["paths"]["/auth/login"]["post"]["description"] == (
        "Issue a JWT signed using HS256 to an active, approved user."
    )
    active = schema["components"]["schemas"]["AdminUserResponse"]["properties"][
        "is_active"
    ]
    assert active["description"] == (
        "Whether the account is administratively enabled, not whether a login "
        "session exists. Authentication also requires approved status."
    )
