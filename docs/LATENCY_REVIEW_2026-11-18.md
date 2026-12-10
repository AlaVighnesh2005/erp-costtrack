# Latency-only review and changes — 18–19 November 2026

Work began on 18 November; final regression verification continued on 19 November.

The constraint for this change is to preserve current functionality. No fields,
cost formulas, approval rules, resource mappings, Oracle financial POSTs, job
leases, authentication, database schema, production connection settings or
dependencies were changed.

## What was changed

1. **Dashboard: one SQL snapshot instead of five sequential data reads.**
   Settings threshold, grouped usage, material usage, budgets and queue count now
   come back in one statement. The same budget-row calculations and returned
   payload construction are retained. Project filtering, exclusion of drafts and
   rejections, uncapped history totals and the existing global queue count are
   preserved. Warning settings are still read from the database on every request.
2. **Oracle entry reads: overlap independent GETs.** For a project with a saved
   Oracle ID, project verification and the existing task/team GETs can run at the
   same time. Verification must succeed before publishing any result. Missing
   saved IDs keep the original project-first path. Project error precedence is
   retained, and unfinished HTTP reads are cancelled and awaited on failure.
   There is no completed-response cache or substitute static roster.
3. **Focus refreshes: merge redundant checks.** Returning to a recently checked
   form does not immediately repeat a successful check completed less than 30 seconds ago.
   The existing 60-second periodic refresh continues, including in hidden tabs.
   A manual refresh or changed project/task/crew/date still fetches immediately.
   The periodic timer restarts after a read finishes, avoiding a second scheduled
   read immediately after a focus/manual refresh. Slow reads do not overlap;
   obsolete responses remain ignored and a failed read still blocks stale choices.
   Failed reads remain immediately retryable on focus; the cooldown only applies
   after a successful read.

Saving or submitting an Oracle entry continues to perform fresh Oracle validation.
No approval, pricing or routing policy is held in a new process-wide cache.

## Measured result

The before/after runs used the real configured PostgreSQL database in separate
disposable schemas, normal connection pooling with `pool_pre_ping=True`, real
application authentication, 5,000 additional history entries and 1,000 additional
master items. Each route had a warm-up request followed by **five sequential
samples**. Oracle was disabled. Transport was in-process ASGI, so browser
rendering, local TCP and the real Oracle pod are not measured.

| Measure | Before | After |
| --- | ---: | ---: |
| Dashboard median | 3,597.0 ms | 2,724.4 ms |
| Dashboard application SELECTs, including live user lookup | 6 | 2 |
| Dashboard measured request errors | 0 | 0 |
| Master-data median, unchanged control route | 2,835.7 ms | 2,860.7 ms |

The observed dashboard reduction was **872.6 ms, approximately 24.3%**. This is a
small serial sample, not an SLA, production load test or guarantee of the same
gain on every request. Application SELECT counts exclude protocol-level pings
and transaction commands. The master control remained approximately unchanged.

Compression was already enabled: the baseline synthetic administrator master
snapshot was **432,018 decoded bytes / 15,658 compressed body bytes**, about
96.4% smaller. This does not establish the size or compression ratio of every
real user's master data.

The first baseline attempt failed during startup with a Windows connection-abort
error, before producing measurements. Only its verified disposable test
connection was released so its schema could be removed. The successful retry and
after run produced the values above; the failed attempt was not counted as a
successful timing sample. No production connection-recovery behavior was changed.

## Assessment of Gemini's six suggestions

| Suggestion | Finding and decision |
| --- | --- |
| Disable `pool_pre_ping`, substitute `pool_recycle=300` | Pre-ping runs at connection checkout, not before each statement inside a shared transaction. Recycling limits connection age; it is not a liveness check or a guaranteed 50% reduction. Kept production connection settings unchanged. |
| Cache Oracle data for 10–15 minutes | That changes freshness and could offer revoked workers or changed tasks. Kept live selection/save checks and overlapped independent GETs instead. Actual Oracle network savings have not been measured against the tenant. |
| `asyncio.gather` the dashboard SQL | The handler shares one connection through `database_unit`. Gathering its calls does not provide four independent connections; driver operations may serialize and shared transaction state must not be used unsafely. Combined the reads into one SQL statement instead. |
| Cache settings for 60 seconds | Settings include approval, budget and Oracle routing policy. Invalidating one process does not invalidate another. Kept fresh reads; the dashboard gets its threshold within the combined snapshot. |
| Throttle focus refetching | Applied a 30-second recent-check cooldown and in-flight coalescing. Retained periodic live refresh, immediate manual refresh, immediate changed-scope reads and failed-refresh blocking. |
| Add compression and ETags | Compression was already active and verified. An ETag calculated after rebuilding the snapshot still pays database/serialization costs; a fast shared cache would need correct invalidation and per-user redaction. No new browser/server master-data cache or ETag was introduced. |

The claimed 40–60% geographic share, 80% dashboard gain, 50% checkout gain and
60–75% total improvement were not established by reproducible measurements in
the supplied review. They are not treated as verified results. Deploying the API
near its database remains a valid infrastructure improvement; it was not changed
automatically. Local PostgreSQL remains an optional development setup in the README.

The diagrams in the supplied review are conceptual: the application uses
`POST /api/transactions`, rather than `/api/entries`, and Oracle entry context
does make live Oracle GETs. The prior report's dirty-worktree, test counts and
live-Oracle caveats still apply; an external rating is not production certification.

## Verification

| Check | Result |
| --- | --- |
| Focused backend regression suite | **44 passed** (`.local/qa/latency-regressions.xml`). Includes exact dashboard values, response keys, immediate settings updates, totals beyond 20,000 rows, live selection/save rules and Oracle-read overlap/cancellation. |
| Frontend suite | **65 passed**, 12 suites (`.local/latency-2026-11-18/frontend-tests.log`). Includes fresh-focus suppression, unchanged periodic refresh, immediate manual/changed-scope reads, failure recovery and obsolete-response isolation. |
| Browser entry workflows | **4 passed** (`.local/qa/latency-browser.log`): dependent selection/plan loading and the normal labor, equipment and material flows through pricing/redaction, approval, mocked push and receipt display. |
| Final build and cleanup | Optimized build compiled successfully; backend port 8001 verified and QA port 8101 absent. The temporary browser server exited and its schema was removed. Python syntax and diff/whitespace checks passed. |

Offline tests cover concurrent GET initiation, cancellation, identity checking,
original project error precedence, the legacy no-ID path and absence of extra
worker reads for equipment/material. The test suite and measurement script use
disposable schemas; Oracle responses in regressions/browser tests are mocked.

The original and optimized dashboard budget-loop and return-expression ASTs were
also compared and are identical. No financial transactions were sent to a real
Oracle instance during this work.

## Files and reproducibility

Production changes are limited to `backend/cost_queries.py`, `backend/server.py`,
`backend/entry_context.py` and `frontend/src/hooks/useEntryContext.js`. New/updated
tests and the isolated measurement script accompany them.

The pre-change source snapshots are under `.local/latency-2026-11-18/before/`.
Measurements and individual samples are in `.local/qa/latency-before.json` and
`latency-after.json`; the before server hash matches its captured source snapshot.

To repeat a measurement from the project root, with the existing private database
configuration available:

```powershell
.\.venv\Scripts\python.exe -B scripts/qa_latency_review.py --label latency-repeat --samples 5
```

This creates and removes an isolated schema. It does not benchmark real Oracle
HTTP, stage costs or change application tables. Functional database regression
tests use `scripts/run_qa_tests.py`; frontend tests use Craco; browser tests use
the disposable `scripts/qa_browser_server.py` fixture.

Restart the backend and frontend to load the changes. No new configuration or
database migration is required. The normal frontend build is restored to backend
port 8001 after browser QA; port 8101 belongs only to the disposable test server.

## Primary technical references

- [SQLAlchemy: connection checkout pre-ping and disconnect handling](https://docs.sqlalchemy.org/en/20/core/pooling.html#disconnect-handling-pessimistic)
- [SQLAlchemy: connection recycling](https://docs.sqlalchemy.org/en/20/core/pooling.html#setting-pool-recycle)
- [SQLAlchemy: connection state and sharing](https://docs.sqlalchemy.org/en/20/core/connections.html#sqlalchemy.engine.Connection)
