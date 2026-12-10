# Live entry refinement — 15 November 2026

The [PI30010 follow-up](PI30010_EQUIPMENT_REVIEW_2026-11-15.md) corrects an overly
broad equipment capture restriction: genuine project-assigned equipment can be
saved as a draft while Oracle setup is pending. Submission still requires its
route/mapping. It also adds explicit project/task availability and scoped setup
links; unassigned sample machines remain excluded.

The Labor, Equipment and Material entry pages now load choices for the selected
project, task, crew and work date. An Oracle refresh failure does not silently
substitute the global employee directory or an old successful roster. This is a
local/demo assessment, not production certification or a financial posting test.

## Root causes and corrections

- The entry resource picker used global master data while submission enforced
  project-team membership. That allowed selecting an employee the server would
  reject. Oracle-backed entry choices now use fresh project assignments and HCM
  identities, with assignment dates checked against the selected work date.
- Project/task/crew changes could retain another selection's rows; delayed API
  responses could also replace current choices. Selection changes clear unsaved
  rows and plan state, cancel old reads and ignore late responses. Date changes
  revalidate existing rows. Unavailable draft resources remain visible for review;
  they cannot be submitted unchanged.
- The old implementation incorrectly required `TrackTimeFlag=true`. Oracle
  defines it as expected/missing timecard reporting, default false. It does not
  establish a general permission to import external costs. The restriction was
  removed without changing any Oracle flag or inventing project assignments.
  [Oracle's field definition](https://docs.oracle.com/en/cloud/saas/project-management/26d/fapap/op-projects-projectid-child-projectteammembers-post.html).
- The tenant's paginated project response repeated project keys. Multiple rows
  targeting the same unique key caused PostgreSQL's `ON CONFLICT` cardinality
  failure. Project reads now use stable Oracle ID ordering and deduplicate repeated
  observations before upsert. Different Oracle identities sharing a local key
  require reconciliation; they are not silently merged. Client errors no longer
  expose SQL, parameters or historical database stack traces.
- Roster refreshes preserve real false/unknown flags and remove revoked
  assignments. A person absent from the current HCM response is not offered from
  an old employee cache. Failed/incomplete Oracle reads do not publish a partial
  replacement roster.
- Material prices were shared globally across Business Units. Entry previews now
  use the selected scope's verified inventory item, UOM and dated/currency cost.
  Saving rechecks the price; it does not overwrite another unit's shared master
  rate. Foreman responses and preview tokens keep material rates private.

## Current entry behavior

`GET /api/entry/projects` reads the current caller's accessible Oracle projects.
`GET /api/entry/context` accepts `type`, `project_number`, `task_number`, `crew_id`
and ISO `date`. It returns available tasks/resources, matching crews/plans,
configuration metadata, guidance and a `checked_at` timestamp.

Oracle task choices must be chargeable, lowest-level and within project/task
transaction dates. Scheduled task dates are used only when transaction dates are
absent. Crew choices require a published CostBridge plan matching the project,
task, date and resource type. A selected crew narrows resources to that plan;
manual labor/equipment capture can leave crew blank. No synthetic eight-hour
project-team plan is generated. Plan loading excludes resources no longer valid
for the selection, and ignores a response if the selection changed meanwhile.

Equipment uses explicit, approved Business Unit routing/resource mappings and
local asset/project availability. A mapping is an administrator-maintained Oracle
identity, not proof of a public live Oracle equipment catalog. No such supported
catalog was established for this demo. Material additionally verifies `itemsV2`
and `itemCosts` through Oracle. Missing/ambiguous identity, UOM, dated cost or
configuration produces early guidance and an unavailable choice.

Refresh runs on selection, browser focus, **Refresh data**, and 60 seconds after
the preceding read finishes. Slow reads do not accumulate overlapping polls.
Previews use an encrypted, scope/login/role-bound snapshot expiring after 90
seconds. Every save independently reads Oracle before its short database write
transaction. An upstream Oracle 401/403 is an integration response, not a reason
to discard an otherwise valid CostBridge login.

Recent entries and **Copy previous entry** are restricted to the same project,
task and crew. Copies are filtered against current resources and bonus types.
Approved/locked records have read-only capture fields. Retired hour types require
explicit review/removal. Equipment reasons, special approval, material returns,
wastage and quantity limits continue to use server validation.

## Live Oracle verification

Read-only Oracle requests used the configured `ramya.dm` account. Its existing
CostBridge role is Admin; no role change was made. Application sign-in creates a
normal encrypted local session. Reference synchronization updates local master
records; the calculation-only preview creates no cost entry.

| Check | Observed result |
| --- | --- |
| Current accessible projects | 277 unique projects |
| CAP10001 / 1.1 / 2026-11-15 | Unavailable: task ended 2019-09-30 |
| CAP10001 current task choices | 2.1, 2.2, 2.3, 3.1, 3.2, 3.3 |
| CAP10001 / 2.1 / 2026-11-15 labor | Ready; six current assigned workers; calculation-only preview HTTP 200 |
| CAP10001 equipment/material | Unavailable: missing approved BU routes/resource mappings; clear setup guidance |
| Queue after verification | 0 queued, 0 processing, 21 previously staged, 10 existing errors |

The existing SFI20001/217 demo-only expenditure-date override remains explicit.
Other dates are not automatically backdated. Entry eligibility does not prove
that all subsequent Oracle expenditure controls, grants, rates or Import Costs
rules will accept a transaction. Sponsored scopes still need the appropriate
Award/Funding Source mapping. No new live financial entry, Oracle cost POST,
retry of an existing ambiguous line, ESS job or Oracle master-data change was run.

## Latency work and limits

Local context metadata is fetched in one JSON database snapshot. Oracle HTTP
connections are reused within a refresh. Independent task/team operations run
together, with at most four concurrent HCM identity lookups. Only project members
whose assignments cover the date need current HCM identities; the full employee
directory is not downloaded for entry selection. Preview snapshots avoid a new
Oracle fetch for each field edit. Material prices stay scoped to the request.

On the restarted local API with remote Neon and the real Oracle demo pod, one
observed run took 11.82 seconds for all accessible projects, 8.79 seconds for the
valid labor context, 6.58 seconds for its database-backed preview, and 6.92/7.06
seconds for equipment/material configuration checks. These are single-run
end-to-end observations while other QA jobs were active, not p95 guarantees or
evidence that every route is now fast. Remote database and Oracle round trips
remain material. Freshness requirements deliberately prevent stale-success
caching after an Oracle failure.

## Verification evidence

| Check | Result |
| --- | --- |
| Full backend regression before final corrections | 226 passed / 4 failed in 25m22s; failures reviewed individually |
| Current entry, ownership/performance and assignment regressions | 28 passed in 6m25s, disposable PostgreSQL schema |
| Corrected full-suite cases | All four passed on a focused rerun in 3m41s: authenticated sync/upsert, local-master protection, project ownership and unconfigured connection |
| Final offline adapter/audit/assignment/compression checks | 66 passed |
| Frontend unit/regression checks | 41 passed in 9 suites |
| Chromium entry cascade and three cost workflows | Four passed on the final rebuilt UI/backend in 8.8 minutes; all three capture → approval → mocked Oracle push/reference flows passed |
| Optimized frontend build | Compiled successfully; normal API URL restored after browser QA |
| Live restarted API | Sign-in, projects, contexts and calculation-only preview returned HTTP 200 |
| Cleanup and normal runtime | Disposable browser schema removed; production build points to localhost:8001; all three localhost:3000 entry routes returned HTML 200; whitespace check passed |

Browser checks use the real API/PostgreSQL in a disposable schema and mocked
Oracle identities/responses. They cover project isolation, expired tasks, crew
plan loading, changing headers, equipment reasons/special approval, material
quantity limits, manual draft/submit, denied foreman approval, authorized approval,
selected queued push and exact Oracle reference display. They do not establish
successful live equipment/material staging. Unit/API cases additionally cover
revoked assignments, current names, missing HCM identities, real false/unknown
flags, failed refreshes, encrypted snapshot tampering, fresh material pricing,
RBAC, date input, duplicate sync keys and hidden SQL diagnostics.

Reproduce without live cost writes:

```powershell
$env:QA_REPORT_LABEL='entry-check'
.\.venv\Scripts\python.exe scripts/run_qa_tests.py backend/tests/test_entry_context.py backend/tests/test_request_performance.py backend/tests/test_team_eligibility.py -n 0
cd frontend
$env:CI='true'
npm.cmd test -- --watchAll=false --runInBand
npm.cmd run build
```

`scripts/run_qa_tests.py` loads the private database configuration and uses
temporary schemas; it does not enable the hosted/live mutation test mode.

## Using the updated pages

Hard-refresh `http://localhost:3000`, sign out of any obsolete Curtis session and
sign in with the current Ramya Oracle account. Select the project, actual work
date, an available task, then a crew if using a published plan. **Add row** uses
only eligible current resources; **Load from plan** requires a matching published
plan. Use **Refresh data** after an Oracle assignment/configuration change.

For the verified current-date example, select CAP10001 and an available task
such as 2.1, then choose an employee from the refreshed list. Do not manually type
employee 292 merely because it exists in the global HCM directory. Equipment and
material need their genuine tenant mappings configured in ERP Integration before
their entries can be validated for Oracle. [Push/staging guide](ENDPOINTS_AND_PUSH_FLOW.md).
