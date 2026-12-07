# STATE after Phase 10 (tag v10-company-data)
Env: Windows PowerShell, Python 3.12.7 in `.venv` (activate: `.\.venv\Scripts\Activate.ps1`)
Run: `uvicorn app.main:app --reload`
Offline: `python -m pytest evals -m "not live and not sqlserver" -q` | Live: `python -m pytest evals -m live -q` | SQL Server smoke: set `RUN_SQLSERVER_TESTS=1`, then `python -m pytest evals\test_phase9_sqlserver.py -q`
Setup after pulling: `python -m pip install -r requirements.txt`, then `python -m scripts.init_db` (creates missing tables only), then `python -m scripts.seed_demo` (needs `DEMO_PASSWORD`, loads the demo company's allowances and opening balances).
Env vars: GEMINI_API_KEY, JWT_SECRET (>=32 chars), DATABASE_URL, DEMO_PASSWORD (only when seeding), GEMINI_MODEL, GEMINI_STRONG_MODEL, GEMINI_FALLBACK_MODEL, LOG_LEVEL. CACHE_THRESHOLD stays unset.
New dependency: `pypdf>=4` (pure Python).

## What Phase 10 added
- **10.1 Allowances and employee IDs.** HR admin sets annual and sick days, manager link and employee ID per person (Approvals panel). Defaults are 20 and 10. IDs are per company (E001, E002...), auto-assigned at registration or approval, optionally requested by a joiner and confirmed by the admin. Revoked users can re-apply and return as pending.
- **10.2 HR data in the database.** Leave requests, tickets and Slack posts are stored per company. The tools take an injected `user_id`; company and role come from the database. Every active member has HR tools. New companies work without any demo data.
- **10.3 Company documents.** HR admin uploads PDFs (5 MB, 50 pages). They are chunked, embedded and searchable only by that company, alongside the shared public handbook. List and delete are in the Approvals panel.
- **10.4 Company-aware prompts and UI.** The prompt and the search results name the caller's company. The company name is sanitised before it reaches a prompt. The chat empty state shows the company name.

## Files added or changed in Phase 10
- app/db.py: tables leave_allowances, employee_id_requests, leave_requests, tickets, slack_messages, documents, document_chunks (10 tables total).
- app/accounts.py: allowance and employee-ID endpoints, re-apply for revoked users.
- app/tools.py (rewritten, DB-backed), app/demo_data.py (new), app/agent.py (user_id identity, DATABASE_URL passed to the tool subprocess, company search and name), app/main.py (documents router, cache hook, no demo gate).
- app/documents.py, app/pdf_text.py (new), app/retrieval.py (base index plus company chunks), app/cache.py (`clear_scope`), app/prompts.py (`safe_company_name`, `company_rules`).
- static/index.html: allowances table, employee IDs, documents panel, company name in the empty state, non-link sources.
- scripts/seed_demo.py (also seeds HR data), scripts/backfill_employee_ids.py (one-off).
- evals: test_phase10_allowances, test_phase10_employee_ids, test_phase10_reapply, test_phase10_hr_tenants, test_phase10_documents, test_phase10_company_name; conftest.py (file-based SQLite `tenant_db`, `token_for`, `user_id_for`); phase 3, 4, 5 and 9 tests updated for user ids.

## Endpoints added
- `GET /company/allowances`, `PUT /company/members/{user_id}/allowance` (HR admin).
- `POST /company/documents?filename=x.pdf` (raw PDF body), `GET /company/documents`, `DELETE /company/documents/{id}` (HR admin).
- `POST /company/members/{id}/approve` now accepts an optional `employee_id`; `POST /auth/register` accepts an optional `employee_id` request when joining.

## Demo accounts (synthetic, all share the DEMO_PASSWORD used when seeding)
asha.verma@example.test (employee), ben.carter@example.test (employee), carla.mendes@example.test (manager), dana.okafor@example.test (hr_admin), harmony.cobel@example.test (manager), milchick@example.test (hr_admin), mark.scout / helly.r / dylan / irving @example.test (employees under Harmony). Company: "GitLab Handbook Demo".

## Verified (user's terminal)
- Offline tests: <PASTE MY TERMINAL OUTPUT HERE>
- Live tests: <PASTE MY TERMINAL OUTPUT HERE>
- Manual (reported by the user before 10.4): accounts, allowances, employee IDs, re-apply, per-company HR data and PDF upload all work in the browser.
- Manual for 10.4 and CI result: <PASTE MY RESULTS HERE>

## Known gaps
1. Leave approval has no button. A manager approves through the chat (ask for pending approvals, then approve by request ID, then Confirm).
2. No display-name field; names are derived from emails.
3. Company documents compete with the public handbook on raw similarity, with no boost and no similarity cutoff. Measure with real examples before changing.
4. The company search index is cached per server process. A second worker would not see an upload until it restarts.
5. Free-tier embedding budget (about 1000 a day) is shared by uploads and chat queries; uploads are capped but there is no per-company daily budget.
6. PDF only, text layer required. No OCR, no tables or layout understanding.
7. Schema changes use `create_all`; adding a column to an existing table needs a manual ALTER (no Alembic).
8. Carried over: no rate limiting or login lockout; registration reveals whether an email exists; no password reset or email verification; one membership per user; regex-only injection detection; metrics are process-wide; one MCP subprocess per request.
9. Slack is a mock that stores messages in the database.