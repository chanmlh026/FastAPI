"""Run with: uv run python -m app.auth.bootstrap_admin (no arguments)."""

from getpass import GetPassWarning, getpass
import sys
import warnings

from pydantic import ValidationError

from app.auth.schemas import UserCreate


def main() -> int:
    """Prompt without echo, validate before connecting, and print safe results only."""
    if len(sys.argv) != 1:
        print(
            "This command takes no arguments; enter credentials at the prompts.",
            file=sys.stderr,
        )
        return 1
    try:
        email = input("Administrator email: ")
        with warnings.catch_warnings():
            # getpass otherwise falls back to echoing input on unsuitable terminals.
            warnings.simplefilter("error", GetPassWarning)
            password = getpass("Password: ")
            confirmation = getpass("Confirm password: ")
        if password != confirmation:
            print("Passwords do not match; bootstrap cancelled.", file=sys.stderr)
            return 1
        credentials = UserCreate(email=email, password=password)

        # Lazy imports put configuration/engine errors inside the safe CLI boundary
        # and avoid connecting or loading database settings for invalid input.
        from app.auth.bootstrap import BootstrapRefused, bootstrap_administrator
        from app.db.database import SessionLocal

        try:
            with SessionLocal() as db:
                bootstrap_administrator(db, credentials)
        except BootstrapRefused as exc:
            print(str(exc), file=sys.stderr)
            return 1
    except EOFError, KeyboardInterrupt:
        print("Bootstrap cancelled.", file=sys.stderr)
        return 1
    except GetPassWarning:
        print(
            "Secure password input unavailable; use a trusted interactive terminal.",
            file=sys.stderr,
        )
        return 1
    except ValidationError:
        print(
            "Invalid email or password; use the existing registration requirements.",
            file=sys.stderr,
        )
        return 1
    except Exception:
        # Never print exception details, Pydantic input or database connection data.
        print(
            "Administrator bootstrap failed; check deployment configuration and database availability.",
            file=sys.stderr,
        )
        return 1
    print("Administrator created successfully.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
