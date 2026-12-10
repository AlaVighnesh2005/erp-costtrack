# Request latency and Labor Entry loading

## Project discovery and multi-date entries — 9 December 2026

The full list reads up to two ordered Oracle project pages concurrently. The next
offset uses the actual first-page length if Oracle returns a smaller page. Two
tabs in the same authenticated session can share a full list read in progress.
The next request starts a fresh read.

A read-only comparison on the Oracle demo tenant returned the same 277 projects
in the previous and current adapters. Oracle time went from **58.42 s to 29.58 s**
in that pair. This measures the Oracle portion of loading the list for the
configured account. [Oracle project collection API](https://docs.oracle.com/en/cloud/saas/project-management/26b/fapap/op-projects-get.html)

Each weekly preview or save verifies the project, tasks and roster once for its
selected scope. Each date checks its own task and crew plan, worker eligibility,
and material cost. A material entry verifies the selected items and can reuse
their Oracle inventory and cost responses across dates in the same request.

The five-date benchmark used disposable PostgreSQL and a simulated 120 ms delay
per Oracle GET. It ran three samples per version.

| Entry type | Previous Oracle GETs | Current Oracle GETs | Median before | Median after |
| --- | ---: | ---: | ---: | ---: |
| Labor | 40–47 | 12 | 1.65 s | 1.26 s |
| Material, one of two mapped items selected | 30 | 4 | 1.22 s | 0.76 s |

The [19 November project-selection review](PROJECT_SELECTION_LOADING_2026-11-19.md)
covers overlapping the first project read with startup, requesting 500 rows per
page and checking only matching saved project identities. It includes the live
payload comparisons and timings for those changes.

The [19 November startup review](STARTUP_LOADING_2026-11-19.md) addresses the
full-screen wait after sign-in. Entry startup now loads account and reference
data together, leaving the global directories for pages that need them. The
controlled startup comparison improved from 4.55 s to 3.15 s; live project
validation and existing entry behavior remain unchanged.

The [18 November latency-only review](LATENCY_REVIEW_2026-11-18.md) records the
dashboard before/after measurements and implementation decisions. It
combines dashboard reads and reduces redundant focus checks while retaining
current calculations, live validation and the 60-second refresh interval.

The [15 November refinement](LIVE_ENTRY_REFINEMENT_2026-11-15.md) supersedes the
older entry-page loading behavior below. Entry choices now require fresh Oracle
reads, scoped to the selected project, task, crew and date. One database snapshot
replaces multiple context reads; HTTP connections are reused within each refresh;
independent task/team calls run together and HCM lookups use bounded concurrency.
Only the selected project's workers are fetched, rather than the full HCM directory.
Encrypted, 90-second preview snapshots avoid Oracle calls on each keystroke.
Saves independently revalidate Oracle. No failed refresh is presented as fresh data.

The [14 November assessment](QA_READINESS_2026-11-14.md#performance-evidence)
adds a reproducible 10-user comparison: material-preview p95 34.0 → 7.7 seconds,
dashboard p95 20.6 → 6.1 seconds, with 494/494 successful after-run requests.
It also documents grouped budget/usage queries, compressed snapshots, reduced
ERP polling and independent Oracle-session startup. The older single-request
measurements below describe the earlier fixes.

## Root causes and changes (13 November 2026)

- `/api/oracle/my-projects` attempted to insert the response-only `assigned_to_me` field into PostgreSQL. The resulting HTTP 500 lacked CORS headers, so the browser showed a CORS/network error. The field is now excluded from persistence. Unexpected failures retain CORS headers for configured origins, and Oracle transport failures return a readable HTTP 502.
- Application startup awaited a live Oracle project fetch alongside master data. Labor Entry now opens using the synchronized database snapshot. Existing chargeable leaf tasks appear immediately; missing task data uses an Oracle fallback and merges only those tasks. Use ERP Integration sync to refresh existing master data.
- Every separate database operation opened a transaction against the remote Neon database. DB-only handlers now share one short transaction after authentication. External Oracle calls remain outside these transactions. Approval and cost-line writes also roll back together.
- `/master` now reads its collections and settings in one PostgreSQL JSON snapshot. ERP status groups all queue counts in one query. Pricing fetches the resources and hour types used in the submitted lines, rather than the entire employee directory. Project-team membership checks are batched.
- Authentication reads the current session and user in one join. Revocation, live role checks, absolute expiry and credential encryption remain enforced. No authentication or completed API responses are cached.
- Identical concurrent Oracle-session GET requests share an in-flight promise, including React development StrictMode duplicates. Completed responses are discarded; canceled or custom requests are not shared.
- Removed the external Emergent/PostHog bootstrap and recording scripts from the HTML. Emergent development tooling is disabled unless `ENABLE_EMERGENT_TOOLS=true` is explicitly set before starting the frontend. Browser blockers can remain enabled. Clerk's development-key warning is separate from the API failure.

## Measurements

Local API with the configured remote database; individual observed requests, not latency guarantees:

| Operation | Before | After |
| --- | ---: | ---: |
| Oracle sign-in | 10.3 s | 5.5 s |
| Current member | 3.1 s | 1.9 s |
| ERP status | 14.2 s | 4.0 s |
| ERP batches | 4.7 s | 3.2 s |
| Master data, first measured request | 29.3 s | 13.1 s |
| Labor preview | 25.5 s | 8.2 s |
| Oracle projects | HTTP 500 | HTTP 200 (9.7 s) |

Repeated master requests after warming took 6.4 s and 4.8 s. A warm database `SELECT 1` still took approximately 1.8 s end to end; five separate transactions took 7.5 s versus 2.5 s on one shared transaction. Remaining latency includes remote network round trips and cold connections. Deploying the API near the database reduces that component; it cannot be removed by suppressing browser errors.

## Local verification

Restart both servers after configuration changes, then hard-refresh the browser. Frontend tests cover synchronized startup, task fallback, concurrent request sharing, session recovery and Oracle reference UI. Backend regressions cover snapshot/query counts, role redaction, readable errors/CORS, session security, Oracle pushes/references, and transaction rollback/concurrency.

The verification reads existing Oracle costs and creates isolated database test data. Performance checks do not submit financial transactions to Oracle. **Staged in Oracle** still means accepted into Unprocessed Project Costs; Oracle's Import Costs process determines the subsequent posting result. See [Oracle integration](ORACLE_INTEGRATION.md) for reference lookup and staging semantics.

Verification results: 31 frontend tests passed and the production build compiled. The broad backend run passed 56 tests; its one stale migration-count assertion was updated to verify both existing migration IDs and passed separately on rerun. Live checks confirmed session renewal/recovery, readable Oracle project responses, tracker removal, and saved Oracle references on all 21 staged lines present during verification.
