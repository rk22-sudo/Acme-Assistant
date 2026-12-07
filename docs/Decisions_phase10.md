# Phase 10 decisions: company data, documents and company-aware prompts

## Allowances and employee IDs (10.1)
- New tables only (`leave_allowances`, `employee_id_requests`), because `create_all` cannot alter existing tables. No row in `leave_allowances` means the defaults (20 annual, 10 sick); the admin saves only exceptions.
- Only an active HR admin can read or write allowances, only inside their own company. A cross-company target gets the same 404 as a missing one. A manager must be an active manager or HR admin in the same company and never the person themselves.
- Employee IDs are per company, unique, and never trusted from user input. They are auto-assigned (E001, E002, ...) when a membership becomes active. A joiner may type an optional ID at registration, but it is stored only as a request. The HR admin sees it prefilled at approval and confirms, changes or clears it. The admin can edit an ID later.
- Revoked users can re-apply with the right password and a valid join code. They become pending and an admin must approve them. Their old ID, ID request, allowance and manager links are cleared so nothing carries into the new company. "Revoked members cannot be re-approved" still holds in the approve endpoint.

## HR data in the database (10.2)
- Leave requests, tickets and Slack posts live in `leave_requests`, `tickets` and `slack_messages`, all carrying `company_id`. The file-based store (`data/state/*.jsonl`, `HANDBOOK_STATE_DIR`) is retired.
- The tool identity argument is `user_id`, injected by the agent and hidden from the model. Company, role and manager link are read from the database on every call. `app/authz.py` is unchanged; the tools build the same person dicts it already expects.
- There is no name column, so a display name is derived from the email local part ("asha.verma@..." becomes "Asha Verma"). Targets resolve by employee ID, email, full name or a unique name prefix, always inside the caller's company.
- The MCP tool server stays a separate process and receives `DATABASE_URL` explicitly (the MCP SDK does not pass the parent environment through). Tests use a temp-file SQLite database for that reason.
- Demo balances from `employees.json` became approved "opening balance" leave rows, created by `app/demo_data.py` and used by both `seed_demo.py` and the test fixture.
- Every active member now gets HR tools. The earlier "demo company only" gate is gone. `/metrics` is still limited to HR admins of the demo company because metrics are process-wide.

## Company documents (10.3)
- PDF only, parsed with `pypdf` (pure Python, no native build). Raw bytes are posted with the filename in the query string, which avoids adding a multipart dependency. Scanned, encrypted, oversize and over-long PDFs are rejected with a clear message.
- Limits protect the free-tier embedding budget (about 1000 per day, shared with chat queries): 60 chunks per document, 200 per company, 10 documents per company, 5 MB, 50 pages. Over-limit uploads are rejected, not truncated.
- Chunks and vectors are stored in the database (`documents`, `document_chunks`), so deletion and tenant isolation are plain queries. Every chunk carries `company_id`, and search only loads the caller's company plus the shared public index.
- Upload runs the same guardrails as the rest of the app: sections that match injection patterns are skipped and counted, and SSN and card numbers are redacted before embedding or storage. Search-time injection filtering also applies to company chunks.
- Embedding happens before any database write, so a failed upload stores nothing. Uploading or deleting clears that company's search-index cache and that company's cached chat answers.
- Company and public sources are merged by raw similarity, with no boost. Revisit with real examples if a company's own policy loses to a GitLab page.

## Company-aware prompts (10.4)
- The company name is typed by an HR admin, so it is untrusted text. It is reduced to letters, digits, spaces and `.,&'()-`, capped at 60 characters, and dropped entirely if it matches an injection pattern. The same filter is used for the prompt and the source labels.
- Search results are labelled "GitLab public handbook" or "<company> document", and the prompt tells the model that a company document wins over the public handbook when they disagree and that it should say which source it used.
- The frontend sets the company name with `textContent`, never through `innerHTML`.
- `SYSTEM_PROMPT` (the identity text) and `RAG_RULES` are unchanged, so the Phase 1 and Phase 2 evals still apply.