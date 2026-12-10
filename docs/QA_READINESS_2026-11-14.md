# CostBridge assessment — 14 November 2026

**15 November correction:** the Track Time restriction and snapshot-only entry
loading described in this historical assessment have been superseded. Oracle's
flag controls missing-timecard reporting; false/unknown does not by itself block
an assigned worker. See the [live entry refinement](LIVE_ENTRY_REFINEMENT_2026-11-15.md)
for current behavior, live date/team checks and test evidence. The historical
results below do not certify the subsequent changes.

Status: local application assessment completed. All 210 tests in the full backend
run passed, followed by focused final checks. Controlled browser checks passed;
live Oracle cost acceptance remains blocked by master data/configuration. This
is not a production certification or a financial-posting sign-off.

## Scope and boundaries

Tested the local application, optimized React build, configured Neon PostgreSQL,
and authorized Oracle demo account `ramya.dm`. Its **stored CostBridge role is
Admin**, verified again after restart; the earlier claim that it must be Foreman
was incorrect. No role changes were made. Curtis's obsolete credentials were
not used. Ordinary test identities and Oracle responses are fixtures in disposable
schemas, clearly separate from the live account.

No ESS/Import Costs, Create Accounting, GL posting, Oracle master-data changes,
or retries of unrelated queue records were performed. No new live source entries
or Oracle cost references were created. The existing ambiguous equipment line
`CB-EQP-00005-1` remains at attempt 1; it was not blindly resent.

## Results

| Area | Status | Evidence / boundary |
|---|---|---|
| Complete backend regression suite | PASS | 210 passed, 0 failed, 0 skipped in 27m 8s; baseline 190 passed / 2 failed |
| Targeted aggregation, queue, CORS and eligibility checks | PASS | 58 tests; final offline compression/adapter/policy/seed check: 51 passed (overlapping coverage) |
| Frontend unit/regression suite | PASS | 38 tests in 8 suites |
| Optimized production build | PASS | Compiled successfully; final normal API URL restored to port 8001 |
| Final compressed API snapshot and foreman redaction | PASS | Focused PostgreSQL/API recheck passed after compressor cleanup fix; no compression finalization warning |
| Labor manual capture → draft → submit → approve → selected push → reference | PASS (mocked Oracle) | Real Chromium, real API and PostgreSQL; foreman cost redaction and denied approval checked |
| Equipment equivalent workflow | PASS (mocked Oracle) | Verified $510 fixture cost for 6 regular hours; configured fixture resource/organization |
| Material equivalent workflow | PASS (mocked Oracle) | 120 issued, 4 returned, 116 consumed, $1,102; return record separate |
| Master data, lookups and effective rates | PASS | CRUD, status/deletion constraints, upload validation, overrides, bonus caps and role checks |
| Planning, autofill, budgets and tolerances | PASS | Own-plan positive/negative controls; grouped usage, edit exclusion and large history |
| Reports, audit and transaction access | PASS | Role-scoped transaction details, references, audit records and filtered totals |
| Authentication, sessions, CSRF, CORS and permissions | PASS | 25 backend auth/security cases plus client recovery and Clerk/Oracle transport regressions |
| Concurrent approval/counters and transaction rollback | PASS | One cost set per approval; counter uniqueness; failed cost insert rolls approval back |
| Partial push and duplicate prevention | PASS | Independent saved outcomes; retry lookup and timeout regressions |
| Interrupted-worker startup recovery | PASS | Disposable-schema test preserves reference/attempt count; never resends; accepted lines retained |
| Real Ramya authentication and Oracle connection | PASS | Fresh application login 200; role Admin; Oracle test 200 after restart |
| Current-date labor staging: PEC20005 / 1.0 / worker 3105 | BLOCKED | Task ends 2025-01-31; worker TrackTimeFlag=false |
| Historical labor staging: SFI20001 / 217 | BLOCKED | Demo date 2019-03-30 fits task dates; returned team has no confirmed eligible Track Time assignment; worker 3105 absent |
| Live equipment staging | BLOCKED | No configured verified nonlabor routes or resource mappings |
| Live material staging | BLOCKED | No configured verified inventory routes or resource mappings |
| 10-user API/DB performance comparison | PASS for measured targets | ≥25% p95 gains in targeted material/dashboard paths; no measured route regressed; 494/494 after-run requests succeeded |
| ESS, accounting and GL integration | NOT RUN | Outside authorized scope |
| Production hosting, TLS/proxy, backup restore, failover, soak and penetration test | NOT RUN | Local/demo assessment does not establish these properties |

`pip check` found no broken Python requirements. The new aggregate helper and QA
scripts passed Python compilation checks. Git's whitespace check passed; the
repository's existing Windows line-ending notices are informational.

The three browser tests passed in 4.7 minutes. Oracle POSTs were mocked only in
the standalone QA process; production authentication contains no test bypass.
The first browser attempt failed because the fixture omitted the adapter's
`name` property. Correcting that fixture and rerunning all three workflows
resolved it; it was not a live Oracle pass.

## Defects and resolutions

| ID | Finding | Resolution / verification |
|---|---|---|
| CB-QA-01 | Material budget validation queried each item separately and downloaded complete transaction histories; prior reads capped at 10,000 | Two grouped SQL reads regardless of item count; period tolerance uses the same grouped material usage; query-count and self-exclusion tests |
| CB-QA-02 | Dashboard downloaded histories, scanned them for each budget and silently capped at 20,000 entries / 5,000 budgets; incomplete fixture totals could crash it | Grouped SQL totals, costs and pending/flagged counts with no history cap; 20,005-entry regression; missing numeric fields coalesced to zero |
| CB-QA-03 | ERP polling reloaded setup and fetched batches twice, with overlapping requests possible | Completion-scheduled polling, 3 requests instead of 6 per normal cycle, capped error backoff; drilldown refresh only on relevant batch changes; slow-poll regression |
| CB-QA-04 | Successful HTTP status could mark rejected, HTML, empty or unidentified Oracle replies as staged | Inspect Oracle rejection/status/reference, preserve ambiguous outcomes for reconciliation, prevent duplicate POST; tests include create and retry lookup cases |
| CB-QA-05 | Oracle labor membership checks ignored Track Time and assignment windows; an empty roster allowed any worker | Batched eligibility check requiring verified time tracking throughout the expenditure period; consecutive assignments supported; demo override used for outbound capture checks |
| CB-QA-06 | Oracle sign-in/session rendering depended on Clerk configuration and initialization | Oracle path renders independently; Clerk path still supplies Clerk tokens through a context bridge; both paths covered |
| CB-QA-07 | Large reference snapshots were sent without compression | Gzip for responses ≥1,000 bytes; test verifies compression and foreman redaction together |
| CB-QA-08 | Material UI showed misleading zero costs to foremen and hard-coded a 5% wastage approval threshold that differed from the server | Hide restricted cost fields/panels; use server's configured approval result; show preview errors and block submission; clarify local return handling |
| CB-QA-09 | Dropped-plan-row test relied on a date outside the rolling seed and did not pass the plan ID | Own published two-row fixture; positive full-plan control and negative dropped-row check |
| CB-QA-10 | Read-only queue diagnostic stopped at a missing nonlabor mapping ValueError | Report each preflight configuration failure and continue diagnosis |
| CB-QA-11 | Seed SQL recorder could accidentally use the aggregate helper's separate database reference | Pass the database dependency explicitly; seed math test remains offline and passes |
| CB-QA-12 | Pinned Starlette left GZipFile resources open on small, pre-encoded and failed responses; Python 3.14 emitted finalization warnings | Close compressor before buffer on every path; five offline lifecycle/wire-format regressions passed |

Budget behavior, rate priority, material consumption/wastage accounting and
approval stages retain their configured server behavior. No fake asset, inventory
item or forced labor document was introduced into the live configuration.

## Performance evidence

Each run: 10 concurrent users, one-second think time, two-minute warmup,
five-minute measurement; 1,000 synthetic material history documents with 20
lines each, plus normal seed data and 20 material budgets. Same Neon database,
separate disposable schemas. Production `AsyncAdaptedQueuePool` defaults:
size 5, overflow 10, pre-ping enabled. Functional fixtures use NullPool and
their timings were not used as the performance benchmark.

| Request | Before p95 | After p95 | Reduction | After samples / errors |
|---|---:|---:|---:|---:|
| Material preview, 20 items | 34.045 s | 7.680 s | 77.4% | 81 / 0 |
| Dashboard | 20.647 s | 6.115 s | 70.4% | 80 / 0 |
| Equipment preview | 13.058 s | 8.054 s | 38.3% | 85 / 0 |
| Labor preview | 9.958 s | 7.492 s | 24.8% | 83 / 0 |
| Master snapshot | 7.953 s | 5.880 s | 26.1% | 83 / 0 |
| ERP status | 7.165 s | 4.460 s | 37.7% | 82 / 0 |

Before: 281 measured requests, 7 intermittent PostgreSQL connection closures.
After: 494 measured requests, no errors. The evidence supports reduced database
work and improved observed latency; one successful short run does not prove
that external connection failures are permanently eliminated. Tests shared the
remote service during this local assessment, so these figures are indicative,
not a dedicated-environment SLA. ASGI transport excludes local TCP, browser
rendering and Oracle latency. Oracle POSTs were excluded from load entirely.
Latency remains several seconds under load; raw regional network RTT is not
removed by query batching. No claim of sub-second production performance is made.

## Reproduce

From the repository root, with the configured Python environment and private
`backend/.env` available:

```powershell
# Full suite: isolated schema per worker; never enables live Oracle tests.
$env:QA_REPORT_LABEL='verification'
.\.venv\Scripts\python.exe scripts/run_qa_tests.py

# Performance: run with no competing test jobs for a cleaner comparison.
.\.venv\Scripts\python.exe scripts/qa_benchmark.py --label measured

# GET-only Oracle eligibility/configuration evidence.
.\.venv\Scripts\python.exe scripts/qa_oracle_evidence.py

# Browser build; this URL is for the disposable QA server only.
Push-Location frontend
$env:REACT_APP_BACKEND_URL='http://127.0.0.1:8101'
$env:CI='true'
npm.cmd run build
npx.cmd playwright install chromium
Pop-Location
.\.venv\Scripts\python.exe scripts/qa_browser_server.py --seconds 1200
# In another terminal:
Push-Location frontend
npx.cmd playwright test
Pop-Location
New-Item -ItemType File -Force .local/qa/browser-stop

# Restore the normal optimized build after browser testing.
Push-Location frontend
$env:REACT_APP_BACKEND_URL='http://localhost:8001'
npm.cmd run build
npm.cmd test -- --watch=false --runInBand
Pop-Location
Remove-Item Env:REACT_APP_BACKEND_URL
```

The browser harness binds loopback port 8101, creates a random schema, mocks
Oracle in its own process, and drops the schema on normal shutdown. Stop it with
the sentinel file above rather than killing it. The load harness drops its schema
in `finally`. Dependencies are pinned in `frontend/package.json` and `yarn.lock`.
Install them with the repository's Yarn lockfile.

Redacted evidence is kept in ignored `.local/qa/`: `before.json`, `after.json`,
`baseline-tests.xml`, `targeted-tests.xml`, `final-backend.xml`,
`frontend-tests-after.log`, `browser-results.json`, `adapter-policy.log`,
`final-offline.log`, `restart.xml`, `final-compression.xml`, `cleanup-audit.json`,
`live-app-smoke.log`, and `oracle-live-evidence.json`. They contain no real
passwords or session tokens. The live record manifest contains empty lists for
new source entries and Oracle references because all live cost types are blocked.

See [the corrected endpoint guide](ENDPOINTS_AND_PUSH_FLOW.md) for the distinction
between staging, Import Costs, accounting and GL posting, and the selected-line
POST example. Before live acceptance can pass, the Oracle owner must provide an
active chargeable task and a time-tracking team assignment, plus genuine
nonlabor source/document/entry, resource/item and organization mappings. Then
stage one labelled source entry per eligible type and verify the Oracle GET
roundtrip; do not retry the historical error queue as a test.

The full suite emitted framework/Python deprecation warnings and compressor
finalization warnings. The latter prompted CB-QA-12 and its focused checks;
deprecation warnings remain an upgrade-maintenance item. No warning was hidden
by a blanket filter. Disposable benchmark, browser and functional schemas were
checked absent after their runs; the normal application servers remain running.
