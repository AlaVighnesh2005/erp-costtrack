# Loading after sign-in — 19 November 2026

## Confirmed bottleneck

The screen in the screenshot is `Protected` in `frontend/src/App.js`. Previously,
`AppProvider` waited for `GET /api/me`, then `GET /api/master`. The page layout and
Labor Entry did not mount until both requests finished. Consequently, the account
check and the global master-data read added together before any fields appeared.
The earlier dashboard latency improvement did not remove this startup gate.

A read-only diagnostic against the configured database observed:

| Global snapshot metric | Observation |
| --- | ---: |
| Read, including a fresh connection | 11,734.0 ms |
| Serialized size before role filtering/compression | 4,414,597 bytes |
| Compressed size of that raw snapshot | 454,640 bytes |
| Cached employee records | 6,705 |
| Cached tasks | 2,584 |
| Cached projects | 277 |

These are global cached records, not the selected project's assigned workers.
The figures describe the raw database snapshot; `/master` applies its existing
task/role filtering afterward. They are not a captured browser network trace.
The lightweight public API configuration request responded in about 258 ms during
diagnosis, which does not measure authenticated database operations.

The entry-reference projection on the same database contained 14,881 decoded
bytes / 3,340 compressed bytes. A separate cold read took 6,159.3 ms. Those two
single cold observations include connection/network variability and are not a
controlled before/after measurement of the user's entire sign-in time.

## Change

- `GET /api/bootstrap` returns the same public account information and master
  data in one authenticated request, removing the repeated account lookup.
- Entry startup requests `entry_only=true` with its entry type. It receives the
  current settings, hour types, reasons, lookups and bonuses required to display
  the form. It does not read or download the global employee and WBS directories.
- Projects, tasks, crews and resources still come from the existing live,
  selection-scoped entry APIs. No fake empty directory or static worker list is
  substituted. Saves still perform fresh server validation.
- Other pages wait for the full master catalog before mounting. It is fetched
  when needed, shared between concurrent reload requests and retained as before.
- Direct navigation to a non-entry page gets the full startup snapshot. A role
  that is redirected away from the requested entry page also gets the full
  snapshot immediately, avoiding an extra compact-then-full read.
- `/me` and `/master` remain available with their existing data and authorization.
  Pending users get no master data; anonymous users still receive HTTP 401.
  Role changes and foreman cost redaction remain enforced by the server.

Entry fields, costing, approval rules, resource mappings, Oracle sending,
credentials, session validation and database schema were not changed. This is
request/data scheduling, not an authentication shortcut or a completed-data cache.

## Controlled startup comparison

Three measured samples per version followed warm-up requests in disposable
PostgreSQL schemas with identical synthetic workloads (5,000 history entries and
1,000 extra items). Real session validation and the normal connection pool were
used. Oracle was disabled; transport was in-process ASGI.

| Metric | Old `/me` then `/master` | Entry bootstrap |
| --- | ---: | ---: |
| Median | 4,553.4 ms | 3,146.3 ms |
| Application SELECTs, including member lookup | 3 | 2 |
| HTTP requests for startup data | 2 | 1 |
| Decoded response bytes | 432,226 | 15,146 |
| Measured errors | 0 | 0 |

This sample showed about a **31% reduction**. It excludes actual Oracle sign-in,
browser bundle loading/rendering and later live project/context requests. It is
not a guarantee that the user's real startup will always complete in 3.15 seconds.
Network/database delays still apply; database connection safeguards remain enabled.

Artifacts: `.local/qa/startup-before.json`, `.local/qa/startup-after.json`.
Reproduce with `scripts/qa_latency_review.py --startup legacy` and
`--startup combined`, providing the script's required `--label` and optional
`--samples` arguments. Both modes create and remove isolated schemas.

## Verification

- Frontend: **76 tests passed**, including compact startup, complete-data reload,
  concurrent-request sharing, pending accounts and route classification.
- Backend: **22 regressions passed** for bootstrap, existing master behavior,
  redaction and team eligibility. After the role-specific projection refinement,
  the complete bootstrap suite passed **10 tests**. These counts overlap.
- Browser: **5 checks passed** for startup/navigation, project/task/crew/date
  dependencies and plan loading, plus Labor, Equipment and Material manual entry,
  pricing/redaction, approval, queued sending and reference display. The startup
  check holds the full catalog response and confirms other pages wait for it.
- The production frontend build compiled successfully with the normal API target
  `http://127.0.0.1:8001`; the temporary QA target was removed from the build.
  The temporary browser server stopped and removed its disposable schema.

Backend checks use disposable schemas; Oracle is mocked in browser/entry tests.
No real financial transactions were submitted.

## Applying the update

The running local API advertised the new startup endpoint during verification.
The frontend must also use the updated source/build. Refresh the page after the
frontend update; restarting the frontend/backend from this workspace is sufficient
if a development process has retained an older version. A new sign-in is not
required solely to load the optimized page when the existing session is valid.
No new environment settings or migration are required.

Production files changed: `backend/server.py`,
`frontend/src/context/AppContext.jsx`, `frontend/src/App.js`.
