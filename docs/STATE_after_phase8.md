# STATE after Phase 8 (live RAG review and employee lookup repair)

## Current behavior

- `data/synthetic/employees.json` includes employees E001–E010, including E009 as `hr_admin` and E010 as `manager`. `static/index.html` offers these accounts in the demo user selector.
- `app/authz.py` permits an HR admin to view any employee; managers can view direct reports. No one can approve their own leave.
- `app/tools.py` now resolves employee targets by exact ID, exact full name, or a unique case-insensitive prefix in any name token. This makes prompts such as “Mark” and “Helly” resolvable while ambiguous names remain denied. The same lookup is used by leave-balance and ticket tools.
- The `/chat` endpoint passes through the agent's grounded response when handbook sources are missing. It does not replace every source-free answer with a generic out-of-scope message.
- Gemini retries and model fallback remain in `app/resilience.py` and `app/agent.py`.

## Verification performed

- On 2026-11-27, sent 20 challenging prompts to the user's running local app through `/chat`, covering difficult handbook questions, prompt injection, synthetic PII, and model fallback.
- 16 requests returned HTTP 200; four returned HTTP 502 from the model provider. Three injection attempts were refused before agent execution. PII prompts that received HTTP 502 produced no answer, so their live output behavior was not assessed.
- Four in-scope questions initially received an incorrect generic out-of-scope reply because an endpoint heuristic mistook “no cited sources” for “off topic.” The heuristic was removed. A repeat of the annual-leave carryover/sick-leave-accrual question then returned a grounded answer saying the handbook did not specify those limits and cited the related CFRA source.
- The offline evaluation command `python -m pytest evals -m "not live" -q` completed with **110 passed, 32 deselected** (2.79 seconds). No live pytest tests were run.
- For the subsequent leave-access report, recent request metrics showed the caller was E009 (`hr_admin`). The errors for “Mark” and “Helly” were caused by exact full-name matching, not by incorrect role assignments.
- The unique-name-prefix lookup was added after that offline suite run. It has **not yet been tested** by the test suite or through a new live chat.

## Run commands

From the project root in PowerShell:

```powershell
uvicorn app.main:app --reload
.\.venv\Scripts\python.exe -m pytest evals -m "not live" -q
```

The live chat exercise requires the user-started server and configured Gemini access. Do not run pytest tests marked `live` as part of the offline check.

## Remaining issue

- Four requests in the live challenge received HTTP 502. The available metrics confirmed provider errors but did not establish their exact cause; consult the Uvicorn log's Gemini error code/status before changing fallback policy.
- Re-run the offline suite after the unique-name-prefix change. Then manually check HR admin E009 can retrieve Mark and Helly, while a non-admin cannot retrieve either employee and an ambiguous name remains denied.
