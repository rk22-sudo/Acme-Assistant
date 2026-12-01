# Phase 9 decisions: accounts and company isolation

## Account storage and registration

- SQLAlchemy 2.x models live in `app/db.py`. SQL Server is the configured deployment database; SQLite in-memory is used for isolated tests. The engine is lazy, reads `DATABASE_URL` through python-dotenv, and is replaceable with `configure_engine` in tests. `session_scope` commits on success and rolls back on errors. `scripts/init_db.py` creates the current schema with `create_all`; it is not a migration system.
- Company names, emails, hashes, join codes, roles, and statuses have bounded SQL string lengths. Emails are stripped and lowercased. Timestamps are naive UTC values generated in Python.
- Each user has one membership in Phase 9. Membership role and status are constrained in the database. A filtered unique index enforces unique non-null employee IDs within a company while allowing multiple null IDs on SQL Server and SQLite.
- Registration validates the request and creates the user and membership, plus the company for a new tenant, in one transaction. Company creators become active HR admins and receive the join code and a token. Join-code registrants become pending employees and receive no token. Invalid join codes return a generic 400 and create no user.
- Duplicate registration returns 409. Passwords use per-user random-salt `hashlib.scrypt` hashes; verification uses constant-time comparison. Unknown emails are checked against a precomputed dummy hash. Passwords are limited to 10–128 characters.
- Login returns the same 401 body for unknown email and wrong password. Correct credentials for pending or revoked memberships return status-specific 403 responses; active memberships receive a token.

## Authorization and tokens

- JWT `sub` contains only the user ID as a string. The issuer, pinned algorithm, and expiry behavior are retained. Company and role never come from request input or JWT claims.
- Every authenticated request resolves the user and membership from the database and requires active status. This makes a revoked membership fail on the next request. The principal contains user ID, company ID, role, employee ID, and email.
- Pure Phase 9 authorization helpers in `app/authz.py` govern company membership administration without changing existing leave approval/view rules. Only active HR admins can list, approve, or revoke members in their own company. Cross-company targets return the same 404 as absent targets. Approvals may assign employee or manager, never HR admin. Revoked memberships cannot be re-approved. An HR admin cannot revoke themselves or the last active HR admin.
- `/metrics` is available only to an active HR admin of the synthetic `GitLab Handbook Demo` company. `/auth/me` returns profile and capability information for the authenticated principal.
- Confirm-action tokens retain their existing purpose and carry the user ID as subject. Confirmation reloads the principal, requires the token subject to match, and requires a demo employee ID before calling an HR tool.

## Tenant behavior and frontend

- The response cache uses company ID as an optional key scope, preventing one tenant from receiving another tenant's cached response. `cacheable()` behavior is unchanged.
- Demo-company memberships with an employee ID may use existing HR tools. Other companies use handbook search only: no MCP subprocess and no HR tools in the agent's tool declaration or policy. The default agent behavior remains the existing demo behavior.
- Observability records the user ID and company ID, not email or message text. The frontend replaces mock login with account registration/login, stores its bearer token in `sessionStorage`, supports logout and pending membership messaging, and shows approval controls to HR admins. User-provided email/company/member text is rendered with `textContent`.
- `scripts/seed_demo.py` uses only synthetic employees from `data/synthetic/employees.json`. A password is supplied through `DEMO_PASSWORD`; the script does not store a password in the repository. It reuses existing demo users/memberships and refuses to move a user from another company.

## Testing and known gaps

- The account tests use an isolated SQLite database and synthetic data. The SQL Server smoke test is marked `sqlserver` and skips unless `RUN_SQLSERVER_TESTS=1` and `DATABASE_URL` is an MSSQL URL. It uses unique email addresses and cleans only its own rows. It was not run during this offline work.
- There is no rate limiting or login lockout, so login and registration endpoints can be abused. Registration's duplicate-email response allows email enumeration. There is no password reset or email verification. A user cannot belong to multiple companies in this phase. Schema changes use `create_all`; there are no Alembic migrations.
- `create_all` does not alter an existing schema. Production schema evolution and SQL Server deployment settings require a separate migration/deployment process.
