# Customer API

A REST API for creating, reading, searching, updating, and deleting customers.
It is built with FastAPI, SQLAlchemy, PostgreSQL, and Pydantic, with opaque
cursor-based pagination for customer listings.

## Requirements

- Python 3.14 or later
- [uv](https://docs.astral.sh/uv/)
- PostgreSQL

## Setup

Install the application and development dependencies:

```bash
uv sync
```

Create separate development and test databases in PostgreSQL, then use the
Alembic process below to create their tables. Existing databases must use the
verified onboarding process instead. The original `sql/setup.sql` (which also
seeds customers) and `sql/create_users.sql` remain historical schema references;
do not run them alongside migrations or rerun them against existing tables.
There is no automatic startup DDL.

Create a `.env` file in the project root:

```dotenv
DATABASE_URL=postgresql+psycopg://postgres:password@localhost:5432/customer_api
PAGINATION_TOKEN_KEY=replace-with-a-generated-key
JWT_SECRET_KEY=replace-with-independently-generated-hex-key
ACCESS_TOKEN_EXPIRE_MINUTES=30
```

Generate a pagination key once with:

```bash
uv run python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Keep this key secret and stable across application restarts and workers.
Changing it invalidates previously issued page tokens.

Generate a separate JWT signing key once with:

```bash
uv run python -c "import secrets; print(secrets.token_hex(32))"
```

Store the generated value as `JWT_SECRET_KEY` in the local `.env` or your secret
manager. It must be hexadecimal encoding of at least 32 securely random bytes
(64 hex characters for 32 bytes). HS256 uses the decoded bytes, not the literal
hex text. Never use a password, example value, or the pagination key. Format and
length checks reject malformed, short and repeated-byte placeholders, but cannot
prove a key's randomness; use the secure generator above. Reusing the pagination
key's decoded bytes for JWT signing is also rejected, even across encodings.
Keep the key private and
stable across restarts and workers. Rotating it makes existing tokens fail
signature verification with the new key. Do not commit `.env`.

`ACCESS_TOKEN_EXPIRE_MINUTES` defaults to 30 and accepts a positive integer minute
count whose expiration can be represented. Missing or invalid JWT settings cause
login to return a generic `503 Service Unavailable`; registration and customer
endpoints continue to work. Settings are cached, so restart workers after changes.

For tests, create `.env.test` with a connection to a separate test database:

```dotenv
TEST_DATABASE_URL=postgresql+psycopg://postgres:password@localhost:5432/customer_api_test
```

The test database must contain both `customers` and `users`. Tests delete and
reseed customer records and delete test users, so never point
`TEST_DATABASE_URL` at development or production data. A safety guard requires
an explicit PostgreSQL database name containing a `test` segment (separated by
underscores or hyphens), different from `DATABASE_URL`. Names such as
`customers_latest` do not qualify. Both URLs must name their databases directly;
`dbname` and `service` query overrides are rejected because they can make the
URL path misleading. The guard checks the connected database identity and required
tables before fixtures write data. Use a dedicated test database even when these
checks pass; a name check cannot establish that a database contains disposable data.

## Database migrations

`alembic.ini` locates `migrations/`. Its `env.py` loads the cached settings from
`app/core/config.py` and imports both ORM models into `Base.metadata`. It uses
the existing `DATABASE_URL`, synchronous psycopg connections and transactional
PostgreSQL DDL. No URL or credentials are stored in Alembic files. Alembic is a
runtime dependency so migrations can run in deployment environments.

All online Alembic commands require independently confirmed database, host and
port arguments. They must match the configured URL; the live database name and
`public` schema are checked before writes. Routing/search-path URL overrides are
rejected and the migration search path is pinned to `public`. These checks catch
target mistakes, but cannot prove that a named database contains disposable data
or that a host alias identifies the intended server. Verify the server and data
ownership in your PostgreSQL client first. Never copy expected values blindly
from an unverified environment. Keep passwords in local configuration or a secret
manager, and avoid SQL echo logging or verbose tracebacks that expose secrets.
Offline `--sql` execution is disabled because it cannot verify a live target.

### Fresh databases

Create an empty database through your PostgreSQL administration tool. For local
development, for example (the database must not already exist):

```bash
createdb -h localhost -U postgres customer_api
```

Configure `DATABASE_URL` for this database, confirm its identity, then run:

```bash
uv run alembic -x database=customer_api -x host=localhost -x port=5432 upgrade head
uv run alembic -x database=customer_api -x host=localhost -x port=5432 current
uv run alembic -x database=customer_api -x host=localhost -x port=5432 check
```

Baseline `0001_existing_schema` creates `customers`, `users`, the user ID SERIAL
sequence and unique `lower(email)` index, plus Alembic's version table. It seeds
no rows and refuses to create the baseline if any application tables already
exist. Customer IDs remain caller supplied. Historical column lengths (50 and
254), defaults, nullability and keys match the original SQL scripts and models.

`upgrade head` then applies `0002_user_roles_approval`, adding non-nullable
string `role` and `approval_status` columns with CHECK constraints. Roles are
`employee`/`admin`; statuses are `pending`/`approved`/`rejected`. The migration
assigns existing users `employee`/`approved`, preserving IDs, emails, password
hashes, activation flags and timestamps. It adds the approval column with an
`approved` default for historical rows, then changes that default to `pending`
within the same PostgreSQL transaction. The table lock prevents concurrent
inserts from observing the temporary approval default. No table reconstruction
or updates of existing account fields are needed. The final defaults are
`employee` and `pending`. Downgrade is disabled to preserve account state.
Existing baseline databases should apply this revision before starting the
updated application; run `upgrade head` with the verified target arguments.
Use a maintenance window for the migration and application deployment: the
table lock temporarily blocks concurrent access, and older application workers
do not enforce the new approval requirement. Stop those workers until the
updated application and schema are both ready.

### Existing databases: verify before stamping

Take a backup, confirm the intended database/server, and arrange a maintenance
window with no concurrent schema changes. Do **not** run the baseline upgrade
against existing tables. Inspect the schema against both historical SQL scripts
and the baseline revision: both tables, all columns/types/lengths, nullability,
primary keys, `users.id` SERIAL default/sequence, active/timestamp defaults, and
the unique `lower(email)` index must match. Customers must have no ID sequence.
Resolve partial setup or differences through a separately reviewed, data
preserving change; do not drop tables or claim a revision that was never applied.

Only after this verification, onboard an unversioned matching development
database using the exact baseline revision:

```bash
uv run alembic -x database=customer_api -x host=localhost -x port=5432 stamp 0001_existing_schema
uv run alembic -x database=customer_api -x host=localhost -x port=5432 upgrade head
uv run alembic -x database=customer_api -x host=localhost -x port=5432 current
uv run alembic -x database=customer_api -x host=localhost -x port=5432 check
```

`stamp` records history without running table creation or changing application
rows. The verifier uses the frozen baseline metadata, so later ORM changes do
not redefine the historical schema. It verifies the schema inside the same
transaction before allowing the stamp to commit. Missing/extra tables, column,
index or default differences, unexpected primary/check/foreign-key constraints or ID generation
differences reject onboarding and roll back version-table writes. Extra public
tables require review rather than being silently ignored. Stamping an empty
database is rejected. Existing version history cannot be rewritten, and
`stamp --purge` is disabled. Do not use `stamp head` to skip future migrations.
The verifier checks structural compatibility, not every PostgreSQL feature
(such as triggers, privileges or row security); manual review remains required.
Baseline downgrade is deliberately disabled to preserve data.

### Future migrations

After changing models in a future task, generate a candidate revision against a
verified development database already at the current head:

```bash
uv run alembic -x database=customer_api -x host=localhost -x port=5432 revision --autogenerate -m "describe schema change"
```

Review generated operations and data preservation before applying them; schema
autogeneration is not a substitute for review. Test on an isolated database,
back up the intended target, then use `upgrade head`, `current` and `check` with
the same explicit target arguments. Never edit a revision already applied in
another environment. The template requires a separately reviewed downgrade plan.

### Dedicated test database precautions

Create `customer_api_test` separately. In a separate shell, explicitly set
`DATABASE_URL` to the local `TEST_DATABASE_URL` value before running Alembic with
`-x database=customer_api_test -x host=localhost -x port=5432`. Alembic deliberately
does not load `.env.test` or select `TEST_DATABASE_URL` automatically. Use
`upgrade head` for a fresh test database, or verified baseline `stamp` for a
matching existing one. Close that shell afterward so the test URL cannot leak
into normal development commands. Never change the main `.env` to point at the
test database: API test guards require separate runtime and test database names.

Migration unit checks can run without a live database:

```bash
uv run pytest migration_tests/test_migrations.py
```

PostgreSQL migration checks use `.env.test`, the existing test URL safety guard,
and live identity checks. They create temporary schemas and test version stamping
inside transactions that are always rolled back; they never drop existing tables
or commit migrations. Two onboarding tests skip if the test database already
has an Alembic version table; use `MIGRATION_TEST_DATABASE_URL` to select a
separate unversioned, matching baseline database for those checks. Never remove a version table
to make a test run. The complete suite includes the migration checks.

API tests now require a database upgraded through `0002_user_roles_approval`.
For all integration coverage without onboarding skips, use two independently
verified disposable databases: set `TEST_DATABASE_URL` to the upgraded database
and `MIGRATION_TEST_DATABASE_URL` to a separate unversioned historical baseline
database. The latter is an optional test-only override for migration checks;
without it they use `TEST_DATABASE_URL`. Their stamping/upgrade changes roll
back. Historical SQL scripts remain baseline references and must not be changed
or used as current application setup. Never run destructive fixtures against
development/production or assume an existing database is disposable from its name.

## Running the API

```bash
uv run uvicorn app.main:app --reload
```

The API is available at `http://127.0.0.1:8000`. Interactive documentation is
available at:

- Swagger UI: `http://127.0.0.1:8000/docs`
- ReDoc: `http://127.0.0.1:8000/redoc`

## Endpoints

| Method | Path | Description |
| --- | --- | --- |
| `POST` | `/auth/register` | Register a user account |
| `POST` | `/auth/login` | Authenticate an active, approved user and issue an access token |
| `GET` | `/customers` | List or search customers |
| `GET` | `/customers/{customer_id}` | Get one customer |
| `POST` | `/customers` | Create a customer |
| `PATCH` | `/customers/{customer_id}` | Update a customer's name |
| `DELETE` | `/customers/{customer_id}` | Delete a customer (administrator only) |
| `GET` | `/admin/users` | List/filter accounts (administrator only) |
| `POST` | `/admin/users/{user_id}/approve` | Approve an employee (administrator only) |
| `POST` | `/admin/users/{user_id}/reject` | Reject an employee (administrator only) |
| `POST` | `/admin/users/{user_id}/promote` | Promote an approved employee |
| `POST` | `/admin/users/{user_id}/demote` | Demote an administrator |
| `POST` | `/admin/users/{user_id}/activate` | Activate an account |
| `POST` | `/admin/users/{user_id}/deactivate` | Deactivate an account |

All customer endpoints require `Authorization: Bearer <signed-jwt>` from an
active, approved database account. Registration and login remain public.

| Customer operation | Employee | Administrator |
| --- | --- | --- |
| List, search and view | Allowed | Allowed |
| Create and update | Allowed | Allowed |
| Delete | Forbidden (403) | Allowed |

Customer IDs must be integers from 1 through 2,147,483,647. Names are trimmed,
must contain at least one non-whitespace character, and may be at most 50
characters long.

Create a customer:

```http
POST /customers
Authorization: Bearer <signed-jwt>
Content-Type: application/json

{
  "customer_id": 104,
  "name": "Mary Jane"
}
```

Update a customer:

```http
PATCH /customers/104
Authorization: Bearer <signed-jwt>
Content-Type: application/json

{
  "name": "Mary Smith"
}
```

## User registration

```http
POST /auth/register
Content-Type: application/json

{
  "email": "person@example.com",
  "password": "a long secure passphrase"
}
```

Successful response (`201 Created`):

```json
{
  "id": 1,
  "email": "person@example.com"
}
```

Email addresses are validated and normalised by Pydantic's `EmailStr` and
`email-validator`, including Unicode local parts and internationalised domains.
Surrounding whitespace is removed and the entire normalised address is lowercased,
including the local part. The stored address is limited to 254 characters;
`email-validator` also applies its protocol length and syntax checks. For example,
`É@example.com` and `É@example.com` both become `é@example.com`, and
`person@xn--bcher-kva.de` becomes `person@bücher.de`.

PostgreSQL's unique `uq_users_email_lower` index on `lower(email)` prevents
duplicates according to the database's collation and case-conversion rules.
API registrations reject addresses that normalise to the same stored value,
including the case, canonical-equivalence, and Unicode/punycode examples above.
Lowercasing is not full Unicode case folding: distinct addresses such as
`straße@example.com` and `strasse@example.com` are not merged by the API.
Writes outside the API must use the same normalisation: the index
does not perform Unicode canonical or IDNA normalisation, and Unicode case
conversion depends on the database locale. Some locales lowercase only ASCII
letters, so the index alone does not guarantee Unicode case-insensitive uniqueness.
An existing email returns `409 Conflict` with
`{"detail": "Email already registered"}`. Invalid inputs return `422`; registration
validation errors omit submitted values to avoid exposing passwords.

Email syntax validation does not verify mailbox ownership or deliverability.
Unicode lookalikes can still represent distinct addresses; do not use their visual
appearance to establish identity. Future mail delivery must support SMTPUTF8 for
Unicode local parts and appropriate IDNA handling for internationalised domains.

Passwords must contain 15–128 characters. Spaces and Unicode are allowed;
passwords are never trimmed or silently truncated, and there are no required
character classes. `argon2-cffi` hashes with Argon2id using the RFC 9106 low-memory
profile (64 MiB, three iterations, parallelism four), with a fresh random salt
generated by the library. `email-validator` provides Pydantic email validation;
both are declared runtime dependencies installed by `uv sync`. Hashing needs
native bindings, supplied by `argon2-cffi-bindings`.

The registration service owns commit/rollback. Only the specific PostgreSQL
email uniqueness violation becomes a duplicate error; other database failures
are rolled back and propagate as server errors. SQLAlchemy exception output
hides bound parameters. Only ID and email are returned; passwords and hashes
are never included in the response. Users default to active and receive a
server-generated timezone-aware creation timestamp. New public registrations
always become pending employees, with matching service, ORM and PostgreSQL
defaults. The public request schema still contains only email and password;
extra `role`/`approval_status` properties are ignored and cannot grant privilege
or approval. Responses remain limited to ID and email. Pending registrations
cannot log in until approved.

Roles describe employees and administrators; approval is separately recorded as
pending, approved or rejected. Migrated existing accounts become approved
employees, including inactive accounts, which still cannot log in. A local
one-time bootstrap CLI can create the first administrator (see below).
Public registration cannot approve accounts or assign administrators. Active,
approved administrators can review employees using the management endpoints below.

## First administrator bootstrap

An authorised deployment operator can create a new active, approved administrator
directly, without public registration, using:

```bash
uv run python -m app.auth.bootstrap_admin
```

Run this only in a trusted deployment environment with the intended PostgreSQL
`DATABASE_URL` configured through the existing settings mechanism and the current
schema already installed. Confirm the target database independently before
running it. Possession of deployment/database access authorises this operation;
the CLI does not authenticate an existing API user or apply migrations.

Enter the email at the prompt and enter the password twice using hidden
`getpass` prompts. No credential arguments or password environment variables
are supported. The command refuses insecure echo fallback when a suitable
terminal is unavailable. It reuses registration email normalisation and password
length validation, preserves Unicode and password whitespace, and uses the same
Argon2id hashing profile. Invalid input, mismatches, EOF and interruption exit
unsuccessfully without creating an account. Ordinary errors print safe messages
without raw validation/database exceptions, credentials or tracebacks. Success
prints only `Administrator created successfully.` and exits with status 0;
failures exit with status 1. Passwords are never stored in plaintext.

Bootstrap refuses if **any** administrator already exists, including inactive,
pending or rejected administrators. It also refuses any already-registered email.
Existing employees are never promoted; no existing account is modified. The
resulting new account can log in immediately and use administrator customer
permissions. No JWT is issued by the CLI.

The service owns a fresh SQLAlchemy session transaction and uses a PostgreSQL
transaction-scoped advisory lock with stable two-integer keys derived from
`CAPI` and `ADMN`. It acquires the lock before administrator/email checks, hashes
and inserts the account, and commits atomically. Failures roll back and release
the lock. Explicit READ COMMITTED isolation ensures a waiting attempt's checks
see the preceding attempt's commit. The unique email index also handles races
with public registration, which does not acquire this lock.

[PostgreSQL advisory locks](https://www.postgresql.org/docs/18/explicit-locking.html#ADVISORY-LOCKS)
coordinate cooperating callers in the same database, not arbitrary SQL or other
tools. All bootstrap processes must retain the same key and database/schema
configuration. Direct administrator inserts or role changes that ignore the lock
are outside its protection. The command may wait for another bootstrap transaction
to finish. The one-time condition is the presence of an administrator, not a
permanent historical marker: removing/demoting every administrator outside this
tool would make the condition true again. Such direct writes require separate
operational controls. Administrator recovery and password resets require a
separate controlled process; this command cannot recover or reactivate accounts.

## User login

```http
POST /auth/login
Content-Type: application/json

{
  "email": "person@example.com",
  "password": "a long secure passphrase"
}
```

Successful response (`200 OK`):

```json
{
  "access_token": "<signed-jwt>",
  "token_type": "bearer"
}
```

Login uses exactly the registration Unicode email normalisation and looks up the
stored normalised address. Passwords are verified with the existing Argon2id
verifier and are never trimmed. Login allows short or empty strings to fail as
credentials with `401`, rather than applying registration's password minimum;
the existing maximum password length still applies. Invalid request shapes,
emails or overlong passwords return `422` with submitted values omitted, including
for malformed JSON. Registration's validation and response contract are unchanged.

Only active, approved accounts with valid passwords may log in. Unknown emails,
incorrect passwords, pending/rejected accounts and inactive users all return
`401 Unauthorized` with `{"detail": "Invalid credentials"}` and
`WWW-Authenticate: Bearer`. No account fields or password hashes are returned.
Login performs no database writes, including hash upgrades. Unknown users undergo
one dummy Argon2id verification using a random hash generated once per worker;
existing users are verified before checking active and approval status. This reduces the main
timing difference, but does not guarantee constant-time authentication.

Tokens are signed with HS256 using `PyJWT`, and contain only `sub` (string user
ID), `iat`, and `exp`. Timestamps originate from timezone-aware UTC datetimes and
are encoded as JWT NumericDate seconds. The default lifetime is 30 minutes.
Responses use `Cache-Control: no-store` and `Pragma: no-cache`. JWTs are signed,
not encrypted; their claims are readable. Any token consumer must explicitly
verify the HS256 signature, required claims, and expiration.

All customer endpoints now require JWT authentication; deletion additionally
requires the current database role to be administrator. Employee approval
and role/activation management are implemented below. Administrator recovery,
audit logging, login rate
limiting, notifications, refresh tokens, logout, revocation and email verification
are also deferred. Unicode email and direct-write normalisation
limitations described above still apply. Serve over HTTPS and configure
infrastructure to avoid logging request bodies, authorization headers, responses
containing tokens, or secrets. Public deployment still needs abuse controls,
rate limiting and a measured Argon2 concurrency budget (each concurrent
verification uses about 64 MiB).

## Reusable Bearer authentication

`app.auth.dependencies.get_current_user` protects the entire customer router
through FastAPI dependency injection. Registration and login retain their
existing public contracts. Customer requests must send:

```http
Authorization: Bearer <signed-jwt>
```

FastAPI's `HTTPBearer` extracts credentials. Verification allows only the
configured HS256 algorithm and checks the signature, expiration, and required
`sub`, `iat`, and `exp` claims. Subjects must be canonical positive decimal
strings within the PostgreSQL user INTEGER range. Timestamps must be integer
NumericDates, with nonnegative `iat`, `exp` after `iat`, and no future issue time.
Expired, unsigned, differently signed, malformed or incomplete tokens fail.
There is no clock-skew allowance. JWT creation remains unchanged and includes
no role or approval claims.

Each authenticated request performs one fresh PostgreSQL user lookup and returns
the `UserModel` only if the account exists, is active and is approved. Employees
and administrators are both eligible; authentication does not enforce roles.
Role and approval status come from the database, with no user cache or revocation
table. Committed role changes, deactivation, deletion, or changes to pending or
rejected status affect the next authenticated request even with the same token.
Authentication performs reads only. An otherwise valid token can work again if
eligibility is restored before expiry; account changes do not revoke the token.

Missing or malformed Bearer headers, invalid JWTs and ineligible accounts all
return `401` with `{"detail": "Could not validate credentials"}` and
`WWW-Authenticate: Bearer`. These responses reveal no account state. Existing
JWT configuration validation is reused; configuration failures return generic
`503` with `{"detail": "Authentication unavailable"}`. Unexpected database
failures remain server errors, rather than invalid-credential responses. Login
continues to use its separate `401 Invalid credentials` response.

The reusable `require_admin` dependency depends on `get_current_user` and checks
`UserRole.ADMIN` before DELETE accesses customer data. An authenticated, approved
employee receives `403` with `{"detail": "Permission denied"}` and no Bearer
challenge. Authentication failures still return `401`, including on DELETE.
FastAPI caches the shared authentication dependency within each request, so
router authentication and the administrator check use one account lookup.
Promoting an employee permits deletion with the same unexpired JWT; demoting an
administrator blocks it on the next request after the change is committed.
Eligibility and role checks run before customer reads and writes. Authorised
customer success responses, validation, duplicate-ID handling, search and cursor
pagination retain their existing behavior. OpenAPI advertises Bearer security
for every customer operation; Swagger UI's Authorize control accepts the token.

Administrator bootstrap remains local-only. Audit features remain future work;
public registration cannot grant approval or
administrator privileges.

## Administrator employee approval management

All `/admin/users` routes use the existing `require_admin()` dependency. Callers
must have a valid Bearer JWT and be active, approved database administrators.
Missing/invalid/expired tokens and ineligible accounts receive the existing
generic `401` plus `WWW-Authenticate: Bearer`; approved employees receive generic
`403 Permission denied`. Invalid JWT configuration still returns generic `503`.
Authorisation precedes user-listing and target-account operations.

List accounts, optionally filtered by `pending`, `approved` or `rejected`:

```http
GET /admin/users?approval_status=pending&page_size=50
Authorization: Bearer <signed-jwt>
```

Without `approval_status`, all roles/statuses are included, including inactive
accounts. Responses have `users` and `next_after_id` fields. Each user contains
only `id`, `email`, `role`, `approval_status`, `is_active` and timezone-aware
`created_at`. Password hashes, JWTs and secrets are never returned. The listing
query selects only these management fields.

`is_active` means the account is administratively enabled; it does not indicate
an active login session. Authentication also requires an approved account.

Users are ordered by ascending ID. Page size defaults to 50 (also for zero),
is capped at 1,000, and must be a nonnegative integer. If `next_after_id` is not
null, pass it as `after_id` for the next page, keeping the filter unchanged:

```http
GET /admin/users?approval_status=pending&page_size=50&after_id=42
Authorization: Bearer <signed-jwt>
```

`after_id` is a plain numeric listing position, independent of customer cursor
tokens; it grants no access. It and target user IDs must be between 1 and
2,147,483,647. Invalid filters, IDs and pagination parameters return `422`.
`next_after_id: null` marks the end. Pagination is not a fixed snapshot:
concurrent registrations or approval changes can affect subsequent pages.

Make a reversible employee decision (no request body is required):

```http
POST /admin/users/42/approve
Authorization: Bearer <signed-jwt>
```

```http
POST /admin/users/42/reject
Authorization: Bearer <signed-jwt>
```

Both return `200` and the same six-field user schema. Pending/rejected employees
can be approved; pending/approved employees can be rejected. Repeating the
current decision succeeds without an UPDATE or commit. Missing users return
`404 User not found`; administrator targets (including the caller) return
`409 Only employee approval can be changed` for either action. Role, email,
password hash, activation and registration time are preserved. Extra client body
fields cannot change them. Approving an inactive employee leaves them inactive.

Each decision first coordinates with role/activation changes and reauthorises
the actor as described below, then uses `SELECT ... FOR UPDATE` to lock the target before
checking role and status. Changed decisions commit before returning; failures
roll back. Unchanged decisions release the lock by rollback without a write.
Explicit READ COMMITTED isolation serialises competing decisions; the final
status follows their committed serial order. Database failures may reject a
transaction; no automatic retry is added. Raw database errors are not returned
to clients.

After approval, active employees can log in. Rejection blocks login and the next
protected request using an existing JWT. Reapproval restores eligibility for an
active employee with a still-valid token; it does not restore an expired token
or activate an account. No revocation table is introduced.

Administrator approval/rejection, account deletion, password reset,
email verification, audit logging, refresh tokens and permanent token revocation
are outside this task. Existing bootstrap, registration, login, JWT verification
and customer contracts are preserved.

## Administrator role and activation management

All four endpoints require an authenticated, active, approved administrator and
return the same six-field administrator user response with `200` on success.
No request body is required; arbitrary fields do not update account attributes.

| POST path | Decision |
| --- | --- |
| `/admin/users/{user_id}/promote` | Approved employee becomes administrator; inactive employees remain inactive |
| `/admin/users/{user_id}/demote` | Administrator becomes employee; approval and activation are preserved |
| `/admin/users/{user_id}/activate` | Set active without changing role or approval |
| `/admin/users/{user_id}/deactivate` | Set inactive without changing role or approval |

For example:

```http
POST /admin/users/42/promote
Authorization: Bearer <signed-jwt>
```

Pending/rejected employees cannot be promoted: `409` with
`{"detail": "Only approved employees can be promoted"}`. An already-administrator
promotion, already-employee demotion, or unchanged activation decision succeeds
without an UPDATE or commit. All security checks still run for repeated actions.
Emails, password hashes, registration timestamps and approval status never change.
Activation does not approve pending/rejected users.

An eligible administrator is simultaneously an administrator, approved and active.
Normal management operations cannot reduce their number from at least one to
zero. Demotion/deactivation that would remove the last eligible administrator
returns `409` with `{"detail": "Cannot remove the last eligible administrator"}`.
Inactive, pending and rejected administrators do not count. Self-demotion and
self-deactivation are permitted when another eligible administrator remains.
Idempotent operations that remove no eligibility are allowed. Missing targets
return `404`, invalid IDs `422`, ineligible actors `401` with a Bearer challenge,
and eligible employees `403`, following the existing conventions.

`require_admin()` remains the primary dependency. Every administrative mutation,
including employee approval/rejection, also uses `require_management_admin()`.
It captures the authenticated actor ID, rolls back the read-only authentication
transaction, starts a fresh transaction at READ COMMITTED, and obtains the
transaction-scoped PostgreSQL advisory lock identified by `CAPI` / `MGMT`.
It then rereads the actor with identity-map refresh and checks current activation,
approval and role. A request that lost eligibility while waiting returns `401`;
an otherwise eligible demoted actor returns `403`. No mutation follows stale
authorisation. This applies even to repeated actions and to self-management.

Lock order is management advisory lock, actor recheck, then target row lock.
All six mutation routes use this order. The locked target is refreshed before
promotion's approval check, so concurrent employee rejection and promotion cannot
bypass each other. The eligible-admin count and the decision run under the same
coordination lock and transaction. Changed operations commit before returning;
errors roll back; unchanged operations roll back without writing. These actions
hold no locks during password hashing or other unrelated work. User listing is
read-only and retains its existing request authentication.

The management lock is deliberately separate from bootstrap's `CAPI` / `ADMN`
lock. Bootstrap only adds an administrator and cannot remove the last eligible
one. There is no circular lock dependency. The API guarantee covers cooperating
management operations in the same database/schema using the same key. Direct SQL,
external account tools or old workers that ignore the protocol are outside the
guarantee; deploy coordinated mutations together and retire older workers.
Administrative writes are globally serialised, may wait, and have no automatic
retry. All mutation service callers must use the coordination dependency/protocol
before taking target row locks. Requests do not repair externally corrupted
zero-administrator states; recovery remains a separate controlled process.

Existing unexpired JWTs reflect committed role/activation changes on subsequent
requests: promotion grants administrator access when active/approved; demotion
removes that access while retaining employee customer permissions. Deactivation
blocks protected access. Reactivation can make the same unexpired token usable
again only if its role/approval are otherwise eligible. No JWTs are issued or
permanently revoked by these endpoints. Account deletion, password reset/recovery,
email verification, audit logging, login rate limiting, refresh-token management
and permanent revocation remain deferred.

## Search and pagination

Search performs a case-insensitive substring match on customer names:

```http
GET /customers?q=Mary&page_size=20
Authorization: Bearer <signed-jwt>
```

Surrounding whitespace in `q` is ignored. Omitting `q`, or passing a blank
value, lists all customers. `%` and `_` are treated as literal characters.
Results are ordered by `customer_id` in ascending order.

A list response has this shape:

```json
{
  "customers": [
    {
      "customer_id": 102,
      "name": "Mary"
    }
  ],
  "next_page_token": ""
}
```

Pagination follows [AIP-132](https://google.aip.dev/132) and
[AIP-158](https://google.aip.dev/158):

- `page_size` defaults to 50. A value of `0` also uses the default.
- The maximum page size is 1,000; larger values are capped at 1,000.
- Negative and non-integer page sizes return `400 Bad Request`.
- Pass a non-empty `next_page_token` back as `page_token` to get the next page.
- Keep `q` unchanged while following a page token. `page_size` may change.
- An empty `next_page_token` means there are no more results.
- Invalid, altered, or mismatched page tokens return `400 Bad Request`.

Page tokens are encrypted, authenticated, URL-safe, and opaque to clients.
Pagination does not provide a fixed snapshot, so concurrent inserts, updates,
or deletes can affect later pages. If `PAGINATION_TOKEN_KEY` is missing or
invalid, the list endpoint returns `503 Service Unavailable`.

## Testing

Run the complete test suite with:

```bash
uv run pytest
```

After creating both tables in the isolated test database, run registration tests
alone with:

```bash
uv run pytest tests/test_registration.py
```

Application imports also require `DATABASE_URL` in `.env` or the environment.
Test fixtures generate their own pagination and JWT keys; no production secrets
are needed. Login tests also cover token signatures, claims, expiration, generic
failures, validation secrecy, Unicode normalisation and invalid configuration.
`tests/test_auth_dependencies.py` uses a private test-only FastAPI application to
cover Bearer/JWT failures, current account eligibility and role changes, generic
errors, secret leakage and read-only authentication. It adds no public route.
Customer regression tests use a shared authenticated administrator client.
`tests/test_admin_account_management.py` covers independent field transitions,
last-admin safeguards, old-token behavior, PostgreSQL-blocked self/cross-account
operations under both READ COMMITTED and REPEATABLE READ session defaults,
approval/promotion races, stale-actor reauthorisation and rollback/lock release.
`tests/test_admin_users.py` covers admin listing, filtering and pagination,
employee decisions, the real authentication/authorisation pipeline, restoration
of eligibility, rollback/idempotency, and genuine PostgreSQL row-lock contention.
`tests/test_bootstrap_admin.py` covers CLI input/secrecy, administrator eligibility,
login and deletion, real PostgreSQL lock contention, registration email races,
transaction rollback, and record cleanup using only the dedicated test database.
`tests/test_customer_security.py` exercises the full employee/administrator
permission matrix with real JWTs and PostgreSQL account records, committed
account/role changes, failure responses, absence of unauthorised customer access
or mutations, one authentication lookup on DELETE, and OpenAPI security.

## Project structure

```text
.
|-- app/
|   |-- admin/
|   |   |-- constants.py       # Administrator listing limits
|   |   |-- dependencies.py    # Coordinated current-actor reauthorisation
|   |   |-- router.py          # Administrator-only listing and employee decisions
|   |   |-- schemas.py         # Explicit management responses and validated IDs
|   |   `-- service.py         # Listing queries and locked approval transactions
|   |-- auth/
|   |   |-- bootstrap.py        # One-time administrator creation transaction
|   |   |-- bootstrap_admin.py  # Interactive bootstrap CLI
|   |   |-- constants.py       # Auth limits, index name and JWT algorithm
|   |   |-- dependencies.py    # Bearer authentication, current user and admin check
|   |   |-- models.py          # SQLAlchemy user model
|   |   |-- passwords.py       # Argon2id hashing and verification
|   |   |-- router.py          # Registration and login HTTP endpoints
|   |   |-- schemas.py         # Public request and response models
|   |   |-- service.py         # Registration transaction and login workflow
|   |   `-- tokens.py          # JWT creation and verification
|   |-- core/
|   |   `-- config.py          # Environment configuration
|   |-- customers/
|   |   |-- models.py          # SQLAlchemy customer model
|   |   |-- pagination.py      # Opaque page-token handling
|   |   |-- router.py          # Customer endpoints
|   |   `-- schemas.py         # Request and response models
|   |-- db/
|   |   |-- database.py        # Database engine and sessions
|   |   `-- dependencies.py    # Shared request-scoped DatabaseSession alias
|   `-- main.py                # FastAPI application
|-- sql/
|   |-- create_users.sql       # Additive users table setup
|   `-- setup.sql              # Customer table and sample data
|-- migrations/                # Alembic environment, safety checks and revisions
|-- migration_tests/           # Independent unit and rollback-only PostgreSQL checks
|-- tests/
|   |-- conftest.py            # Test database configuration
|   |-- test_registration.py   # Registration and password tests
|   |-- test_admin_users.py    # Administrator listing and employee approval tests
|   |-- test_admin_account_management.py # Roles, activation and concurrency safety
|   |-- test_bootstrap_admin.py # Bootstrap CLI and PostgreSQL concurrency tests
|   |-- test_login.py          # Login and JWT tests
|   |-- test_auth_dependencies.py # Current-user dependency tests
|   |-- test_customer_security.py # Customer authentication and role permissions
|   `-- test_customers.py      # API tests
|-- .env                       # Local application configuration
|-- .env.test                  # Local test configuration
|-- pyproject.toml             # Dependencies and tool configuration
|-- alembic.ini                # Migration location; no database credentials
|-- uv.lock                    # Locked dependencies
`-- README.md
```
