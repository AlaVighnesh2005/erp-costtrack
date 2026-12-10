# Project selection loading — 19 November 2026

## Why the dropdown waits

The earlier [startup change](STARTUP_LOADING_2026-11-19.md) reduced the account and
reference-data gate. The project dropdown still had a separate sequential wait:

1. Finish `/api/bootstrap`, then mount the entry page.
2. Start `/api/entry/projects` only after that mount.
3. Validate the account, read every page of the caller's live Oracle projects,
   check saved project identities and persist the current metadata.
4. Enable the populated project selector.

The screenshot shows the entry page after step 1 while its project list is still
pending. It does not itself show which network request is slow. The source trace
and GET-only diagnostics establish the additional work described here.

The configured integration identity saw **556 upstream project records**. The
adapter's existing status filter retained **277** before the entry endpoint's
remaining availability/local-code checks. At 200 records per page, three Oracle
GETs completed sequentially. This is the measured integration identity's view,
not proof that every CostBridge user's Oracle permissions expose the same list.

A separate cold database read of saved project identity columns took 5.22 seconds,
including fresh connection setup. It is not a measurement of the running API's
warm lookup or the user's whole project-loading time. No geographic percentage
or database share of the total delay is inferred from it.

## Changes that retain the existing behavior

- Start the first live project request alongside compact entry bootstrap. The
  entry page consumes that same request, including an early failure, rather than
  starting it again after bootstrap. The account still has to load successfully
  before the page appears. Each endpoint independently validates the session and
  active role on the server.
- Keep that request within the current provider/login. Its handoff is consumed
  once, with no reusable completed-response cache. Unused/abandoned requests are
  cancelled; leaving the login prevents the old result reaching a new account.
  A short effect-cleanup handoff also preserves the request across React Strict
  Mode's synchronous development replay. Completed or failed reads are not
  offered again to later page mounts.
  Its actual completion time determines the original 60-second refresh deadline;
  a handoff that has aged out during a slow bootstrap is re-read before use.
- Request **500 projects per Oracle page**, retaining the original query, fields,
  protocol, `ProjectId` ordering, status rules, full-collection cap and identity
  deduplication. The next offset still uses the actual returned row count. A
  tenant that caps pages at 200 or 150 is covered by regressions. Other Oracle
  collections keep their existing default of 200.
- Restrict the saved-project identity lookup to the incoming project numbers.
  Matching IDs are still checked before any upsert, genuine local project codes
  remain protected and unrelated records remain untouched. An empty live list
  no longer opens a persistence transaction or scans saved projects.
- Display **Loading projects...** in the pending selector. Its original disabled
  state and selection/reset behavior are retained.

The 60-second periodic refresh, focus cooldown, immediate manual refresh and
fresh scope/save validation remain in place. Fields, formulas, crew plans,
equipment/material setup, approvals and Oracle financial delivery were not
changed. No migration, dependency, credential, role policy or connection-pool
setting was changed.

## Live Oracle comparison

`scripts/qa_project_reads.py --live-read-only --samples 3` compared the old and new
page sizes with the configured identity. Mode order alternated; each mode read
the complete ordered collection. Output contains timing/count data only. There
were no application/Oracle record writes or newly created sign-in sessions.

| Measure | Original pages | Larger pages |
| --- | ---: | ---: |
| Requested page size | 200 | 500 |
| GETs per complete read | 3 | 2 |
| Upstream records | 556 | 556 |
| Records retained by adapter status filter | 277 | 277 |
| Median, three samples | 6,176.7 ms | 5,534.5 ms |

All retained project payloads were exactly equal in every pair. The observed
Oracle-read saving was **642.2 ms, about 10.4%**. The page change alone is a modest
saving. Overlapping startup removes another sequential dependency; the table
does not measure that overlap or establish an end-to-end browser SLA. Network,
Oracle workload and database connection delays can still cause longer waits.

Artifacts: `.local/qa/project-live-reads.json` and
`.local/project-loading-2026-11-19/live-pagination-comparison.log`.

## Shortcuts assessed and excluded

A project-status query was investigated only through read-only probes. With the
pod's default protocol it returned HTTP 200 with an incorrect empty list; the
explicitly versioned query timed out. Those query/protocol changes were rejected
and are absent from production code. The original local status filter remains.
A request for 1,000 rows was capped by this pod at 500, so it did not eliminate
pagination. No raw project payloads or credentials were written into these logs.

Oracle documents the field selection, ordering, pagination and protocol/query
controls in [Get all projects](https://docs.oracle.com/en/cloud/saas/project-management/26d/fapap/op-projects-get.html)
and [Manage collections](https://docs.oracle.com/en/cloud/saas/applications-common/25c/farca/Manage_Collections.html).
The live observations above determine which optimization was actually applied;
documentation alone was not treated as tenant verification.

## Controlled scheduling comparison

`scripts/qa_project_loading.py` loaded the captured pre-change adapter and project
read code, then compared its sequential bootstrap/project requests with the
current overlapping sequence. Both modes used real session validation and the
normal PostgreSQL connection pool in one disposable schema. The fixture included
556 upstream projects and 1,000 unrelated saved projects. Oracle HTTP was mocked
with a specified **200 ms delay per page**. Mode order alternated after warm-up.

| Measure | Sequential baseline | Overlapping startup |
| --- | ---: | ---: |
| Median of three samples | 7,905.4 ms | 4,008.3 ms |
| Application SELECTs across both requests | 4 | 4 |
| HTTP requests for startup/project data | 2 | 2 |
| Simulated Oracle GETs | 3 | 2 |
| Returned eligible projects | 277 | 277 |

Project payloads were identical throughout. This controlled sample improved by
**3,897.1 ms, about 49.3%**. It reproduces the request dependency/scheduling and
database work, not the real Oracle pod or browser rendering. It does not promise
that live project selection will load in four seconds. Concurrent browser QA
used its own disposable schema during this small serial comparison; it is not a
production load test. The benchmark removed its owned schema afterward.

Artifact: `.local/qa/project-startup-comparison.json`. Reproduce from the root:

```powershell
.\.venv\Scripts\python.exe -B scripts/qa_project_loading.py --baseline-dir .local/project-loading-2026-11-19/before --samples 3 --oracle-page-ms 200
```

The baseline directory contains the `erp.py` and `entry_context.py` source
snapshots; it is local evidence and is normally excluded from shared exports.

## Verification

- Backend: **102 tests passed** in disposable schemas. Coverage includes complete
  pagination, smaller server page limits, failed pages, collection caps, duplicate
  identities, local-code protection, active-account checks, existing bootstrap
  redaction, scoped entry choices and fresh save validation.
- Frontend: **88 tests passed**, including early project failure, cancellation,
  development Strict Mode, one-time handoff, fresh manual retry and unchanged
  periodic refresh deadlines after a slow bootstrap.
- Browser: **7 scenarios passed**, including normal Labor, Equipment and Material
  entry, pricing/redaction, approval, mocked push/reference display, dependent
  choices and startup/failure recovery. After the final development-mode and
  refresh-deadline refinement, **4 overlapping startup/selection scenarios were
  repeated and passed** against a rebuilt frontend. These counts overlap.
- The controlled scheduling benchmark finished successfully, with identical
  project payloads and its disposable schema removed. Python syntax and
  whitespace checks passed.
- The final production frontend build compiled successfully with the normal API
  target `http://127.0.0.1:8001`. The QA target was removed from the build, and
  the temporary browser server stopped and removed its owned schema.

Browser tests use a disposable schema and mocked Oracle. No real cost POST or ESS
job was run. Source snapshots are in `.local/project-loading-2026-11-19/before/`.

Logs: `.local/qa/project-loading-regressions.log`,
`.local/project-loading-2026-11-19/frontend-tests-final.log`,
`.local/qa/project-loading-browser.log`, and
`.local/qa/project-loading-browser-final.log`.

Production changes: `backend/erp.py`, `backend/entry_context.py`,
`frontend/src/context/AppContext.jsx`, `frontend/src/hooks/useEntryContext.js`,
`frontend/src/pages/UsageEntry.jsx`, `frontend/src/pages/MaterialEntry.jsx`, and
`frontend/src/components/common.jsx`. Tests and opt-in measurement scripts
accompany these changes.

## Applying the change

Use the updated backend and frontend from this workspace, then hard-refresh with
Ctrl+Shift+R. Restart a development process if it retained older source. Existing
valid sessions remain usable; no additional setup setting is needed.
