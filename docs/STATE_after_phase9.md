# STATE after Phase 9 (accounts and company isolation)

## Current behavior

- Users can register with email/password to create a company as its active HR admin or join an existing company by join code as a pending employee. HR admins can approve pending members as employees or managers, list their company members, and revoke active or pending members.
- Account passwords are stored as salted scrypt hashes. Login requires an active membership. JWTs contain only the user ID; company, role, employee ID, and status come from the database on every authenticated request.
- `/auth/me` returns the authenticated profile and capability flags. `/metrics` is restricted to an active HR admin in `GitLab Handbook Demo`. Existing HR tool access is limited to the seeded demo company; other companies receive handbook search only and do not start the MCP subprocess.
- Response cache keys are scoped by company. Observability includes user and company IDs, and does not log email or chat message text.
- `scripts/init_db.py` creates current tables. `scripts/seed_demo.py` creates or updates the synthetic demo tenant using the `DEMO_PASSWORD` environment variable. `scripts/db_check.py` remains unchanged.
- The frontend provides login and registration, create-company and join-code paths, pending approval messaging, logout, and an HR-admin approvals panel.

## Verified

<PASTE MY TERMINAL OUTPUT HERE>

## Run commands

From the repository root in PowerShell:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe scripts\init_db.py
.\.venv\Scripts\python.exe scripts\seed_demo.py
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload
```

Set `DATABASE_URL` before database commands. Set `DEMO_PASSWORD` to a value of at least 10 characters before seeding. Never put either value in source control.

For the optional SQL Server smoke test, first point `DATABASE_URL` at a disposable SQL Server database, then set `RUN_SQLSERVER_TESTS=1` and run:

```powershell
.\.venv\Scripts\python.exe -m pytest evals\test_phase9_sqlserver.py -m sqlserver -q
```

The SQL Server smoke test was not run as part of offline verification. The offline suite command is `.\.venv\Scripts\python.exe -m pytest evals -m "not live and not sqlserver" -q`.

## Known limitations

- There is no login rate limit or lockout, password reset, or email verification. Duplicate registration responses reveal whether an email is already registered.
- Users have one membership only. There is no Alembic migration setup; `create_all` only creates missing tables and does not update existing schemas.
- The SQL Server smoke test needs an explicitly configured disposable database and was not executed here. Live Gemini/RAG behavior was not exercised.
