# CostBridge functional refinement — 18 November 2026

This report covers the functional fixes and end-user improvements in this work,
plus the Oracle employee's six suggested endpoints. Sign-in, credentials and
administrator-access changes were deferred. Existing work in the checkout was
preserved. This is not a production-readiness or live-Oracle acceptance certificate.

## What changes for users

| Situation | Result |
| --- | --- |
| A material issue is completely returned | The local return-to-store record is retained. No zero-consumption project cost is sent to Oracle. |
| A material plan has a long history | Autofill totals all relevant consumption by project, task, item and the plan's dates. It does not stop at 10,000 entries. Drafts and rejected entries do not consume the plan. |
| Different users select different work dates | Each picker is date-specific, while the saved project team remains the complete refreshed team. One date's refresh no longer removes assignments needed for another date. |
| Oracle cannot resolve a team member's worker identity | The picker explains the missing identity instead of silently substituting an old cached worker. A failed refresh preserves the previous saved roster. |
| A project-team sync covers only some projects | It replaces teams only for those successfully refreshed projects. Unrelated projects' teams remain intact; an out-of-scope team or failed project lookup cannot publish a replacement. |
| Equipment setup is incomplete | Field users get a plain explanation and can retain genuinely assigned equipment work as a draft. Submission still requires the correct Oracle setup. Administrative setup links remain available to authorized roles. |
| An entry is approved or rejected in CostBridge | Recent entries show the actual approval state and rejection reason. Approval and Oracle delivery are displayed separately. |
| Oracle has received an entry | The UI says **Received by Oracle — awaiting processing**. It does not claim that the final project cost exists. |
| Oracle has processed the entry | **Check Oracle status** can confirm the final project cost and show its exact reference beside the original receipt. A multi-line entry is complete only when all its project-cost lines are confirmed. |
| Oracle reports a rejection | The UI explains that the existing Oracle transaction needs correction. It does not offer a blind second financial submission. After correction in Oracle, check the status again. |
| A status lookup fails | The last confirmed result is retained with a check warning. A timeout or missing visible record is not treated as permission to resend. |

Return-to-store records are local store-movement records. They do not call an
Oracle inventory-transfer API. Wastage remains part of consumed material cost;
it is not charged a second time as a separate financial cost.

## Sending and checking are different actions

```mermaid
flowchart LR
    A[Enter work] --> B[CostBridge approvals]
    B --> C[Push queued to Oracle]
    C --> D[Oracle receives the cost]
    D --> E[Oracle Import Costs runs]
    E --> F[Final Oracle project cost]
    G[Check Oracle status] -. Read only .-> D
    G -. Read only .-> F
```

Import Costs is Oracle's processing job. It still needs an Oracle user or an
Oracle schedule to run it. CostBridge's new status check does not start that job,
send another cost, or prove posting to the General Ledger.

`POST /api/erp/reconcile` starts the read-only check and returns HTTP 202 with a
batch identifier. Optional `cost_ids` selects up to 100 lines; the normal batch
checks up to 25. Automatic checks respect a five-minute freshness interval and
run while the ERP page is open; manual checks can request an immediate refresh.
Original push attempts and batch membership remain unchanged by a check.

The existing Oracle receipt is retained as text. A verified positive
`ExpenditureItemId` establishes final import and is also exposed as text, avoiding
JavaScript rounding of large identifiers. The interface supports copying and
searching these references. A timesheet with several cost lines shows its import
progress instead of calling the whole entry complete after one successful line.

## Reliability and latency changes

- Background batches have a unique worker token and a renewable five-minute
  ownership lease. Recovery leaves another worker's active batch alone.
- The worker checks ownership before financial sends, including connection
  retries after a slow lookup. Result writes also require the same ownership.
- Interrupted sending is marked unconfirmed for review; completed results,
  original references and attempts are preserved. Recovery does not automatically
  resend financial transactions.
- Status-check claims are separate from push claims. A retry cannot compete with
  an active check of the same line. Confirmed Oracle rejections are excluded from
  bulk retries.
- Material-plan usage is a grouped database query rather than a download and
  Python scan of entry history.
- Bulk project-team validation reads worker and project references together,
  replacing two database lookups per team member. Team writes are bounded to
  500 records per statement.
- Entry delivery summaries use one additional query for the current page of
  entries, rather than one query per entry. ERP counts remain grouped in SQL.

This is ownership-aware in-process execution. An external durable job queue has
not been introduced. Remote database and Oracle response times still contribute
to latency; query-count improvements are not a guaranteed response time.

## Main implementation files

- `backend/engine.py`, `backend/cost_queries.py`: material return and plan usage.
- `backend/entry_context.py`, `backend/server.py`: live team persistence, scoped
  sync, bounded queries and status-check endpoints.
- `backend/delivery_jobs.py`: batch ownership, heartbeat and recovery.
- `backend/cost_delivery.py`, `backend/erp.py`: verified delivery state,
  read-only Oracle lookups and send ownership checks.
- `backend/database.py`: additive migration `004_cost_delivery`, preserving
  existing cost payloads, references, amounts and attempt history.
- `frontend/src/pages/ErpSync.jsx`: check action, polling, references and correction
  guidance. `RecentEntries.jsx`, `CostStatusBadge.jsx`, `EntryDataStatus.jsx` and
  `Reports.jsx` expose the separate approval and delivery milestones.

## Oracle employee's endpoint screenshot

The tasks, workers and incoming project-cost APIs already support the current
integration. Oracle documents `timeRecords` for reading; time-entry creation uses
`timeRecordEventRequests`. OTL is a separate proposed integration: sending the
same work through direct PPM costs and OTL could create duplicate project costs
when Oracle later transfers approved timecards.

The payroll path in the screenshot contains `...`, so its exact executable API
has not been established. Contract lookup may help a separately defined contract
selection feature; it does not replace project-specific award/funding rules.

See [the endpoint-by-endpoint assessment and primary Oracle sources](ORACLE_ENDPOINT_REVIEW_2026-11-18.md).
No OTL transfer, payroll write, contract dropdown or automatic ESS submission was
enabled by this review.

## Verification

Runtime verified locally: Python **3.14.7**, FastAPI **0.110.1**, SQLAlchemy
**2.0.35**, Node **25.1.0**; the frontend manifest specifies React **19.0.0**.

| Check | Result and evidence |
| --- | --- |
| Full backend suite | **296 passed, 7 failed, 1 skipped** in the initial broad run (`.local/qa/functional-all.xml`). Six failures identified partial-record handling in the reference-display helper; the seventh exposed a test's dependence on another worker's plan. Both causes were corrected. |
| Affected backend files/scenarios after correction | **27 passed**, including all seven formerly failing cases, the reference API checks, the independent Setup scenarios and the complete delivery-status API tests (`functional-failure-rerun.xml`). |
| Upgrade, team-sync and partial-import regressions | **3 passed**: populated pre-delivery schema upgrade/idempotence; a 600-assignment scoped team refresh with one employee-reference query; multi-line completion/progress (`functional-final-regressions.xml`). |
| Offline delivery/adapter checks | **42 passed**, covering read-only lookups, invalid final references and loss of send ownership (`functional-delivery-offline-final.xml`). |
| Frontend unit/component/hook tests | **59 passed**, 12 suites (`.local/functional-2026-11-18/frontend-final.log`). This includes automatic status checks resuming on visibility and recovering from a transient lookup failure without sending costs. |
| Browser workflows | **All 8 scenarios passed across the suite and a targeted rerun.** The broad run passed seven; the manual-check case raced an automatic check and timed out after that line had already been imported. The test now isolates its manual action, and passed on rerun (`functional-browser-final.log`, `functional-browser-manual-check-rerun.log`). |
| Normal frontend build | Compiled successfully. The built JavaScript contains backend port **8001**, with no QA port **8101** (`.local/functional-2026-11-18/build-final.log`). |
| Source checks and cleanup | Python syntax and whitespace/diff checks passed. The temporary browser server exited and its schema was removed. Database-test fixtures also drop their disposable schemas. |

Backend artifact names above are under `.local/qa/`. Counts overlap; they should
not be added together. The full backend suite was not repeated after the small
fixes: the affected files and scenarios were rerun explicitly. The single existing
skip was `TestUsers::test_role_change_and_last_admin` because the fixture had more
than one administrator. It is not evidence that the last-admin safeguard was
verified.

The new upgrade test initially attempted schema changes before committing its
seed data, which PostgreSQL correctly rejected. Committing the fixture first
fixed that test setup; the subsequent upgrade checks passed. The worker-owned
sync test fixture was also updated to create a valid ownership claim.

All database/API and browser regression data was confined to disposable PostgreSQL
schemas. Oracle responses were mocked; tests did not create actual Oracle costs
or submit ESS jobs. Suite durations include database setup and multiple workflows;
they are not individual API latency measurements. No new before/after latency
percentage is claimed: the new performance evidence is bounded query counts and
correct results for large histories/rosters.

Live Oracle acceptance, actual equipment/material master setup, tenant-specific
Import Costs parameters, final GL posting and production-scale failover remain
outside this offline verification. Previously deferred access/security work has
not been certified by these functional tests.

## Running the updated application

Restart the backend to load the code and apply the additive database migration.
Restart the frontend development server if it is already open, then refresh the
browser. The normal frontend build is restored to backend port 8001 after browser
QA; port 8101 belongs only to the disposable test server.

See [the project run instructions](../README.md) and
[the current endpoint and push-flow guide](ENDPOINTS_AND_PUSH_FLOW.md).
