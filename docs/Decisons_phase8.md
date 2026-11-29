# Phase 8 decisions

- Keep employee roles and reporting lines in `data/synthetic/employees.json`; keep authorization enforcement in `app/authz.py`. The Phase 8 failure was not an HR role-assignment error: request metrics showed E009 (`hr_admin`) was authenticated.
- Allow exact employee IDs, exact full names, and unique case-insensitive name-token prefixes in employee-target tools. Reject ambiguous prefixes and keep the same access-control check after resolution. Apply this lookup to leave balances and tickets.
- Do not infer that a question is off topic just because retrieval returned no cited sources. Pass the agent's grounded “not specified/not found” answer through so valid handbook questions do not get mislabeled.
- Keep model-provider errors visible as HTTP 502/503 rather than converting them into an answer. The 502 responses from the live exercise need their provider error code/status inspected before adjusting retries or model fallback.
- Do not use real personal data in manual PII probes. The three synthetic-PII requests that received provider errors are inconclusive for live response redaction.
- The final verified offline suite result before the name-prefix change was 110 passed, 32 deselected. The name-prefix change remains pending offline and live verification.
