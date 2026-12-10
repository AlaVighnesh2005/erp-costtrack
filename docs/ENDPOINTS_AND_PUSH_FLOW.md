# CostBridge and Oracle: verified endpoint and push flow

Updated 19 November 2026. This guide describes the current implementation; the
older Claude-generated document contains assumptions that do not match it.

## Capture and approval

The browser starts with `GET /api/bootstrap`. For entry pages it requests
`entry_only=true&entry_type=labor` (or `equipment` / `material`) and receives its
account, settings and entry reference lists together. The full global catalog is
loaded when required by another page through the unchanged `GET /api/master`.
Direct navigation to other pages receives the full startup snapshot. See the
[startup review](STARTUP_LOADING_2026-11-19.md) for measurements and verification.
The initial live project read starts alongside entry bootstrap and is handed
to the first entry page once; later refreshes still fetch current data. See the
[project-loading review](PROJECT_SELECTION_LOADING_2026-11-19.md).
Entry choices
come from `GET /api/entry/projects` and `GET /api/entry/context?type=labor&project_number=...&task_number=...&crew_id=...&date=YYYY-MM-DD`.
For Oracle projects these fetch current project/task metadata and the selected
project's actual team/HCM identities. Equipment requires approved Business Unit
resource mappings for submission; genuine project-assigned equipment can be
recorded as a draft while setup is pending. Material additionally verifies live inventory identity, UOM
and cost. Crews and plans are CostBridge records filtered by project/task/date.
Choices refresh on selection, focus, a manual refresh, and every 60 seconds after
the previous read finishes. A failed refresh disables stale choices. It does not
substitute the global employee directory or invent a plan.

`POST /api/transactions/preview` calculates and validates an entry without saving
it. `POST /api/transactions` creates a draft or submits it; `PUT
/api/transactions/{id}` updates an editable entry. The server checks active
resources, chargeable leaf tasks, task dates and team assignment dates. Oracle's
Track Time flag is retained, without treating it as a general import permission.
Previews use a private, session-bound snapshot valid for 90 seconds, avoiding
Oracle requests for every edit; saves re-read Oracle before starting the database
write transaction. A crew is required by **Load from plan**; manual entry can
leave the crew blank. Missing assignments cannot be replaced by arbitrary workers.

Pricing uses effective application rate cards and resource overrides where
configured. It does not infer a wage from an Oracle project-team role. Foremen
receive quantities and hours without line rates or costs. Materials charge
`(issued - returned) × unit cost`; wastage is part of that consumed quantity and
is also reported separately. Returned/wasted quantities cannot exceed issued
quantity. Full returns create a local return record without a zero-consumption
project-cost line. Material plan autofill aggregates all scoped usage without a
10,000-entry history limit. A return-to-store line is recorded locally; it is not an inventory
transfer API transaction in Oracle.

Budgets and plan tolerances can warn or block, according to settings. Equipment
downtime/maintenance requires a reason and can require special approval.
`GET /api/approvals` lists actionable entries; `POST
/api/transactions/{id}/approve` and `/reject` apply configured approval stages.
Approval produces cost lines. It does not prove Oracle has accepted them.

## Push is an asynchronous handoff

Only a CostBridge Admin or Cost Controller may call `POST /api/erp/push` (also
available as `/api/erp/push-oracle`). CostBridge permissions are separate from
the same user's Oracle privileges. Existing application roles persist; do not
infer a current role from an account's original default. A returned **202** is
the batch acknowledgement, before Oracle has accepted the individual lines.

For a controlled test, select only that test's lines:

```http
POST /api/erp/push
Authorization: Bearer <current CostBridge access token>
Content-Type: application/json

{"cost_ids":["<approved cost-line UUID>"]}
```

Use a current application login token, not the Oracle password, in this header.
Cookie-authenticated writes require an allowed Origin and the session's
`X-CSRF-Token`. Do not put passwords in scripts or API collections. An Oracle
401 is an integration failure and must not log the user out of CostBridge.

The default push claims queued lines only. Failed lines require explicit retry
(`retry_errors: true`), preferably together with selected `cost_ids`. Confirmed
Oracle rejections require correcting the existing Oracle entry and checking it;
they are excluded from bulk retries. Claims and
attempt counts commit before Oracle HTTP. Concurrent workers cannot claim the
same line. Each outcome is committed independently. A retry checks the original
reference in Oracle staging and imported costs before considering another POST.
Workers renew ownership leases. Startup/recovery does not cancel another worker's
live claim. Only expired/interrupted claims become reviewable errors, preserving
references and attempts; there is no automatic financial resend after restart.
Read/write timeouts are **unconfirmed**, since Oracle might have accepted the
request. They are not automatically re-POSTed.

The backend calls Oracle's `POST
/fscmRestApi/resources/11.13.18.05/unprocessedProjectCosts`. Labor carries the
worker PersonNumber; equipment carries a verified Nonlabor Resource and its
organization; materials carry a verified inventory item. Nonlabor needs explicit
Business Unit routing and resource mappings. A local sample equipment/item name
is not evidence that an equivalent Oracle resource exists. Labor Timecard /
Straight Time routing cannot be reused as a shortcut for nonlabor.

Check `GET /api/erp/batches`, `GET /api/erp/status` and `GET
/api/erp/cost-transactions?batch_id=<batch UUID>`. The UI's **Unprocessed
Transaction Reference (Oracle)** is Oracle's returned
`UnprocessedTransactionReferenceId`, preserved as text. Match that value in
Oracle, along with the CostBridge original reference, project, task, date,
quantity and amount. An HTTP success with a rejected status or an unverifiable
reference is not a staging pass. For live acceptance, also GET the saved Oracle
reference and verify its values and Pending status.

## Check the later Oracle result without resending

**ERP Integration → Check Oracle status** calls `POST /api/erp/reconcile` and
returns a 202 check-batch acknowledgement. Optional `cost_ids` scope the action;
`force: true` requests an immediate check. Oracle operations inside this action
are GET-only: final `projectCosts` first, then the original received cost when
no final record is found. It neither starts Import Costs nor sends another cost.

The ERP page also schedules checks for received lines while visible. Server-side
freshness and claims avoid overlapping checks; routine checks use a five-minute
freshness interval and inspect up to 25 lines per batch. Explicit selected checks
can include up to 100 lines. Leaving the page does not configure an unattended
scheduler or an Oracle ESS job.

A positive `ExpenditureItemId` establishes a final result. The original receipt
reference and push batch remain stored beside this final reference, as exact
strings. Only after every project-cost line is confirmed imported does an entry
become `posted` internally, displayed as **Available in Oracle**. This is not proof
of General Ledger posting. Local returned-material records do not block completion.

A failed lookup preserves the last confirmed result and shows a checking warning.
No matching visible row means **unconfirmed**, not rejected and not permission to
resend. Confirmed Oracle rejections show a correction instruction for the existing
record. Correct it in Manage Unprocessed Costs, then check again in CostBridge.

Approval and Oracle delivery appear separately in recent entries. An approved or
rejected entry is not displayed as a draft. Multi-line entries show how many cost
lines have reached final Project Costs, without exposing foreman-restricted rates.

## What “Staged” means

Oracle's documented processing chain is:

```text
CostBridge approved cost → Oracle REST unprocessedProjectCosts
  → PJC_TXN_XFACE_STAGE_ALL → PJC_TXN_XFACE_ALL
  → Import Costs → PJC_EXP_ITEMS_ALL and project cost distributions
  → separate accounting / General Ledger processes
```

Oracle documents the staging table as the entry point that resolves names and
IDs before the interface table. The interface then feeds expenditure tables.
Status `P` in the REST representation means Pending; it is not proof of final
financial posting. [Staging table](https://docs.oracle.com/en/cloud/saas/project-management/25c/oedpp/pjctxnxfacestageall-18552.html),
[interface table](https://docs.oracle.com/en/cloud/saas/project-management/25c/oedpp/pjctxnxfaceall-28153.html),
[REST create schema](https://docs.oracle.com/en/cloud/saas/project-management/26a/fapap/op-unprocessedprojectcosts-post.html).

Import Costs validates and processes transactions into project expenditure
items/distributions and accounting events where applicable. Creating accounting
and transferring/posting journals to General Ledger are separate steps. The
normal CostBridge Push button does not run those jobs. Do not assume a job
definition name from a generated document matches this tenant.
[Import Costs processing](https://docs.oracle.com/en/cloud/saas/project-management/26b/oapjc/how-project-costs-are-processed.html),
[Create Accounting](https://docs.oracle.com/en/cloud/saas/project-management/25c/oapjb/considerations-when-creating-accounting-for-transactions.html).

In Oracle, use **Project Management → Costs → Manage Unprocessed Costs** for
labor, equipment and material that use this same project-cost interface. Search
by Unprocessed Transaction Reference, original reference or expenditure batch;
after successful Import Costs, inspect **Manage Project Costs**. Menu visibility
and exact navigation labels depend on Oracle privileges and tenant configuration.
These are not Payroll, Fixed Assets or Inventory movement screens.

## Demo test boundaries

The shared demo's explicit SFI20001/217 date override maps the expenditure date
to 2019-03-30 while preserving the actual capture date in CostBridge. It only
applies on Oracle demo domains. It is not a general date-correction policy.

The supplied worker 3105 / PEC20005 task 1.0 combination cannot be claimed as a
current-date positive test: the task's active dates must allow it.
Worker 3105 also needs a real SFI20001 assignment before that historical tuple
can be used. Current evidence and configuration boundaries are recorded in the
[15 November entry assessment](LIVE_ENTRY_REFINEMENT_2026-11-15.md).
No ESS job, financial posting or Oracle master-data change was authorized for
this assessment.
