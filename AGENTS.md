# Repository guidance

## Project and stack

- Customer CRUD and search API built with Python 3.14+, FastAPI, Pydantic,
  synchronous SQLAlchemy 2, PostgreSQL via psycopg, and Fernet pagination tokens.
  Authentication uses HS256 JWTs and Argon2id passwords. Users have employee/admin
  roles and pending/approved/rejected approval statuses; Alembic manages schema history.
- Use `uv sync` for dependencies, `uv run uvicorn app.main:app --reload` for local
  development, and `uv run pytest` for tests. Dependencies are declared in
  `pyproject.toml` and locked in `uv.lock`; pytest and Black are dev dependencies.

## Architecture and conventions

- `app/main.py` assembles the app; `app/customers/router.py` owns customer routes.
  Keep ORM models in `models.py`, Pydantic models in `schemas.py`, shared limits
  in `constants.py`, and cursor handling in `pagination.py`.
  Add feature-specific packages such as `app/auth/` when needed, following the
  same separation of responsibilities and registering routers in `app/main.py`.
- `app/auth/` provides registration, login, JWT verification, current-user/admin
  dependencies and the local-only one-time administrator bootstrap CLI.
  `app/admin/` provides account listing, employee approval/rejection and role/activation
  management. Preserve explicit response schemas that exclude hashes and secrets.
- `app/core/config.py` loads and caches environment settings. `app/db/database.py`
  owns the engine, declarative base, and request-scoped sessions through `get_db`.
- Follow existing type annotations, snake_case names, and Black-compatible
  formatting. Prefer small changes and existing helpers over new abstractions.
- Preserve response shapes, status codes, validation, and database behaviour
  unless a task explicitly requests a change. Retain session cleanup and rollback
  after failed writes.
- Preserve trimmed names (1 to 50 characters), IDs from 1 through 2**31 - 1,
  literal case-insensitive substring search, and ascending-ID cursor pagination.
  Page size defaults to 50 (also for zero) and is capped at 1,000. Keep cursors
  opaque, authenticated, versioned, and bound to the trimmed search query.

## Constants and policy values

- Avoid unexplained numeric or string literals that encode business rules,
  security parameters, limits, timeouts, or other meaningful policies. Use
  descriptive names when a value's meaning would otherwise be unclear.
- Store feature-specific constants shared across modules in the relevant
  feature's `constants.py`. Keep environment-dependent or deployment-configurable
  values in `app/core/config.py`, following its existing settings-loading and
  caching patterns.
- Keep values used by only one function or module local to that scope; use a
  descriptive local name or module constant when needed. Do not introduce global
  constants unnecessarily.
- Allow obvious literals such as `0`, `1`, and simple indices when their meaning
  is clear and extracting them would reduce readability. These are not blanket
  exceptions for values that encode an otherwise unexplained policy.
- Prefer established framework constants or enums for standard HTTP status codes
  and similar protocol values, such as `fastapi.status.HTTP_201_CREATED`.
- Avoid duplicate definitions of the same policy across modules; reuse its
  authoritative constant or configuration setting.
- During implementation and final self-review, check modified code for
  unexplained magic values and correct them where appropriate.

## Dependencies and database

- Avoid unnecessary dependencies; prefer existing tools. Justified additions
  are permitted with task-specific approval: explain the need and tradeoffs
  before adding them, using approval already given when applicable. Use uv for
  dependency changes and keep `pyproject.toml` and `uv.lock` consistent.
- Use SQLAlchemy expressions and the injected session; never interpolate user
  input into SQL. Preserve escaped literal search wildcards.
- Alembic revisions in `migrations/versions/` are authoritative schema history.
  `sql/setup.sql` and `sql/create_users.sql` are historical baseline references,
  not current setup instructions. Follow README migration/onboarding procedures,
  review generated revisions and document upgrades; never edit applied revisions.
  Preserve explicit database/host/port target checks, schema verification before
  baseline stamping, transaction boundaries and disabled destructive downgrades.
  Do not bypass migration safety guards or use offline SQL to avoid target checks.
- Classify expected integrity errors by PostgreSQL exception type and constraint
  identity; roll back and propagate unrelated failures without exposing details.
- Never run seed, reset, or destructive SQL against existing user data without
  explicit authorization.

## Security

- Never hardcode, commit, or expose credentials, connection strings containing
  passwords, or pagination keys. Keep `.env` and `.env.test` local and ignored.
- Runtime settings include `DATABASE_URL`, `PAGINATION_TOKEN_KEY`, `JWT_SECRET_KEY`
  and `ACCESS_TOKEN_EXPIRE_MINUTES`; reuse existing lazy configuration validation.
  Keep pagination and JWT keys distinct, secret and stable across workers/restarts;
  rotation invalidates the corresponding issued tokens. Tests use `TEST_DATABASE_URL`
  and optionally `MIGRATION_TEST_DATABASE_URL` for a separate historical baseline.
- Preserve input validation, rejection of invalid or mismatched pagination tokens with 400,
  and list-endpoint failure with 503 for missing or invalid key configuration.
- Add or change authentication and authorization only when explicitly in scope
  for the task; follow that task's requirements and existing project conventions.
- Customer routes require active, approved accounts; deletion and administrator
  routes require administrators. Preserve generic 401/Bearer-challenge versus 403
  semantics and fresh database eligibility/role checks rather than JWT role claims.
- Preserve bootstrap's strict refusal when any administrator exists. Management
  must never remove the last active, approved administrator. All six admin mutation
  routes coordinate through the same transaction advisory lock, reauthorise actors
  in a fresh READ COMMITTED transaction, then lock/refresh targets. Keep lock order,
  rollback/commit boundaries, idempotency and approval/role/activation independence.
  Bootstrap has a separate lock; direct writes that bypass coordination are outside
  the API guarantee. Never run bootstrap against existing data without authorisation.

## Testing

- For runtime changes, add or update relevant pytest/TestClient coverage and run
  `uv run pytest` after confirming database isolation. Cover affected success,
  validation, error, persistence, search, and pagination behaviour as applicable.
- Tests override `get_db` using `TEST_DATABASE_URL` loaded from `.env.test`.
  Use an independently verified disposable PostgreSQL test database with current
  `customers` and `users` schemas, separate from development and production.
  Preserve URL, live database identity and required-schema checks before fixtures.
  A test-like name alone does not establish disposability. Fixtures delete and reseed
  records and commit changes; they do not provide transaction rollback isolation.
- App imports also load `DATABASE_URL`; configure it before running tests. Test
  fixtures generate pagination/JWT keys. Never use production secrets for testing.
- Full regression coverage includes migration checks. For all coverage without
  onboarding skips, use a second verified disposable, unversioned historical
  baseline via `MIGRATION_TEST_DATABASE_URL`; do not remove real version tables
  to satisfy tests. Migration integration checks must retain rollback-only safeguards.
  Verify concurrency with real PostgreSQL transactions, and clean test records,
  locks and sessions afterward. Override database injection, not authentication,
  when testing the security pipeline.
- If isolation or prerequisites cannot be confirmed, do not run destructive tests;
  report the blocker. Documentation-only changes do not require runtime tests.

## Documentation and completion

- For requested API, configuration, setup, or schema changes, update the relevant
  README examples and FastAPI descriptions to match the implementation. Respect
  task scope restrictions on which files may change.
- Finish with files created or modified, a concise change summary, important
  design decisions, checks run and their results (or why skipped), and any
  assumptions, blockers, or outstanding concerns. State whether application code
  changed. Preserve unrelated user edits and never claim unrun tests passed.
- In the completion report, identify intentional numeric literals in modified
  code that might otherwise appear to be magic numbers and briefly explain why
  they remain literal.
