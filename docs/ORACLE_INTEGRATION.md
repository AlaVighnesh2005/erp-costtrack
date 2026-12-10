# CostBridge ↔ Oracle Fusion PPM integration

## What the integration now enforces

1. **Live project-scoped labor roster.** Entry pages refresh PPM `ProjectTeamMembers` and HCM Workers for the selected project and work date. Each assignment's `PersonId` resolves to the actual `PersonNumber`; names are not matching keys. Only assignments covering the work date are offered. `TrackTimeFlag` is preserved as Oracle reports it: it controls expected/missing timecard reporting, not a general permission to import external project costs. The earlier requirement for this flag to be true was removed. [Oracle field definition](https://docs.oracle.com/en/cloud/saas/project-management/26d/fapap/op-projects-projectid-child-projectteammembers-post.html).
2. **Chargeable WBS leaf tasks.** The project/task selector only offers Oracle tasks for which Oracle reports `ChargeableFlag=true` and `LowestLevelTask=true`. The API validates the same rule for plans, timesheet previews/submissions, and ERP push. It never changes a task number behind the user's back.
3. **Original transaction details are preserved.** Project, task, employee, quantity and source expenditure date remain as captured in CostBridge. Production sends the original date. An explicit `ORACLE_DEMO_DATE_OVERRIDES` mapping can select a historical expenditure date for an identified task on an `*.oraclepdemos.com` tenant only. The source date remains on the approved entry and in `CostBridgeSourceExpenditureItemDate`; the ERP screen shows both dates. Other projects/tasks and production tenants are unaffected.
4. **Sponsored projects need a controlled mapping.** Cost Controllers configure an Oracle award/contract and funding source by project (or by task). A sponsored cost cannot be submitted until both are configured. The current standard-cost collection flexfield mapping is `_CONTRACT_ID_Display` for Contract Number and `_RESERVED_ATTRIBUTE1_Display` for Funding Source; verify that those labels and values match the target tenant's configured value sets before production use. This simple project/task mapping assumes one award/funding-source pair applies to a given transaction scope. Projects with multiple awards or funding patterns need a Grants-approved allocation rule (potentially split transaction lines); the current form does not calculate that allocation.
5. **Business Unit configuration is explicit.** The Business Unit is resolved from the synchronized Oracle project. Transaction Source, labor Document/Document Entry, currency, and an optional expenditure-organization override are configured by Business Unit. Leave the organization override blank unless Finance confirms a required value; CostBridge does not substitute the project's owning organization for the employee's HR organization.
6. **Push is idempotency-aware and concurrency-safe.** Queue rows are atomically claimed as `processing`. Before retrying, CostBridge checks Oracle for the stable `OriginalTransactionReference`, avoiding a second create if the first request reached Oracle but the response was lost.
7. **Received is not final import.** A successful create into `unprocessedProjectCosts` is recorded as `sent` / **Received by Oracle**. Use **Check Oracle status** (`POST /api/erp/reconcile`) to read final `projectCosts` and the existing staging record without sending a new cost. A verified final `ExpenditureItemId` is stored beside the original receipt. Only after all project-cost lines are confirmed imported is the parent displayed as **Available in Oracle**. Import Costs must still run separately; this check does not start ESS or prove General Ledger posting.
8. **Push runs in the background.** `POST /api/erp/push` (also `/api/erp/push-oracle`) returns HTTP **202** with a batch ID and `status=running`. It selects queued lines only. Send `{"retry_errors":true}` to retry eligible failed lines separately; confirmed Oracle rejections must be corrected in Oracle and checked again. Poll `/api/erp/batches`, `/api/erp/status`, and `/api/erp/cost-transactions` for completion. Claims and attempts commit before processing; each result commits separately. Renewable ownership leases preserve another worker's active work during startup/recovery. Expired/interrupted claims become unconfirmed errors for review, without automatically resending. This is safer in-process execution, not a claim of a durable external job queue.
9. **Demo task dates are configured explicitly.** This demo's private backend environment sets `ORACLE_DEMO_DATE_OVERRIDES={"SFI20001/217":"2019-03-30"}` to follow the historical-task workflow in the project dossier. The server first recovers the real approved source date, then applies this mapping at the Oracle boundary and retains both dates for review. Without a mapping, dates outside the task window are rejected. Configure Business Unit organization overrides separately using the authoritative tenant values.

## Push failure diagnostics

### Current demo integration account

The user authorized switching the private default Oracle integration credentials to **ramya.dm** after another team changed Curtis.Feitty's password. Fresh Ramya sign-in and the Oracle connection test returned HTTP 200, and its existing CostBridge Admin role was preserved. Sign out of an old Curtis application session and sign in with Ramya before using ERP Integration: session credentials are stored per login and are not silently replaced by environment changes.

Sign-in now validates current credentials against Oracle. The obsolete static demo-password bypass and fallback paths were removed; an outdated demo password, an upstream failure or a returned HTML sign-in page cannot authenticate a user locally.

### Cross-checking Oracle references

The ERP Integration cost table displays **Unprocessed Transaction Reference (Oracle)** beside the CostBridge line reference. The Oracle value is read from the saved response's `UnprocessedTransactionReferenceId`, with one-click copying and a search field for Oracle/CostBridge references. It is different from `OriginalTransactionReference` (the `CB-...` source reference) and from an imported cost's `ExpenditureItemId`.

In **Batch log → Oracle references → View cost lines**, each push opens its linked cost lines with Oracle reference, source reference, project/task, resource, quantity, date and status. Batch details load independently of the table's status/search filter. Retried lines are linked to their most recent batch. The payload detail and **Reports → Transaction detail → ERP cost lines** also expose the Oracle reference. Pending lines show **Awaiting Oracle**; missing response IDs show **Not returned**, without inventing an identifier.

The API derives `oracle_unprocessed_reference` as a string from stored responses so large numeric IDs remain exact in JavaScript. `GET /api/erp/cost-transactions?batch_id=<id>` filters to the selected batch and can be combined with the status filter. These fields work for historical stored responses and need neither a schema migration nor another Oracle push.

### Session renewal during a push

The app's 15-minute access JWT is renewed while a session is active; the server-side session still has its eight-hour hard limit. Oracle-authenticated responses expose `X-CostBridge-Token` to the configured frontend origins and disable response caching. The SPA stores renewed bearer tokens, including the token returned with a push's HTTP 202 response, so follow-up batch/status requests do not keep sending an expired login token.

If a request is rejected for an expired app token, the SPA first tries `/api/me` using its valid HttpOnly cookie, shares that recovery across concurrent requests, and retries the rejected request once. Expired JWTs remain invalid; revoked or absolutely expired sessions cannot be recovered. An upstream Oracle 401 and a temporary recovery/network failure do not automatically log the user out. For local development, the API client matches `localhost`/`127.0.0.1` to the page's loopback hostname so SameSite cookies can be sent between the frontend and API ports.

After installing this fix, refresh the frontend and sign in once if an older client has already cleared the session. A push that returned 202 may still have finished successfully after a subsequent page-refresh request received 401; inspect the batch result before submitting another entry.

The former push handler referenced `asyncio` without importing it, which could raise an unhandled exception and cause the request-wide database transaction to roll back. Browsers could report this as a network/CORS error even if Oracle had already accepted a POST. Parallelizing HTTP calls inside that same database transaction also shares a single asyncpg connection between tasks. The background worker avoids both paths and reports validation/Oracle errors per line. First-time queued submissions post directly because staging collection reads on this demo pod time out even for restrictive filters. Attempts are saved before posting, so interrupted or failed submissions follow the reconciliation path on retry. Retries check staging and imported costs before another POST; read/write timeouts do not trigger an immediate duplicate POST. Reference lookups use the tenant's default response fields: the earlier `projectCosts` fields list returned HTTP 400 on this pod.

Read-only checks against the configured database and Oracle connection:

```powershell
.\.venv\Scripts\python.exe -u scripts/diagnose_push.py
```

The script prints queue counts, stored dates versus source dates, preflight issues and a connection test. It sends no costs and changes no records. Existing-reference checks require read access to both `unprocessedProjectCosts` and `projectCosts`; a failed lookup blocks the POST rather than risking a duplicate.

## Oracle setup / verification sequence

### Equipment and material routing

Labor routing is not valid nonlabor routing. The former code forced equipment/material through `External Time Entry System → Timecard → Straight Time` and guessed a resource organization. Those substitutions have been removed. A Straight Time entry denotes labor and requires a person; use the tenant's enabled Usage/Inventory entries for the respective nonlabor costs. Verify actual names and active dates in Manage Project Transaction Sources.

ERP Integration now has two editors, accessible to Admin and Cost Controller:

- **Equipment / Material routing:** Business Unit, cost type, transaction source, document, document entry, expenditure type, and expenditure organization.
- **Resource mappings:** Business Unit, cost type, the existing CostBridge asset/item number, its exact Oracle Nonlabor Resource or Inventory Item Number, and the resource/inventory organization. Equipment resource ownership is distinct from the cost's expenditure organization. Materials can override the route's expenditure organization with their inventory expenditure organization. Confirm UOM compatibility or an approved Oracle conversion before mapping quantities.

Mappings are stored in the existing settings JSON, with audit events; no schema migration is needed. Saving Setup preserves mappings managed by these editors. Source entries and local asset/item identifiers are retained in `CostBridgeResourceNumber`; references, quantities and costs remain unchanged. Missing mappings stop a cost before POST with a correction message. Material pushes also verify the inventory item through `itemsV2`; an empty `itemCosts` response does not establish that a local sample code is an Oracle inventory item. **Check Oracle item** displays catalog organization codes and primary UOM without altering the mapping.

`GET /api/erp/nonlabor` returns routes/resources. `PUT /api/erp/nonlabor/routes` and `/api/erp/nonlabor/resources` maintain them. `GET /api/erp/nonlabor/inventory-items?number=<exact item number>` performs an authenticated, read-only catalog lookup.

**Recheck / Retry line** sends `POST /api/erp/push` with `{"retry_errors":true,"cost_ids":["<cost-id>"]}` to process only the selected failed cost. Retries reconcile before new mapping/body validation, so previously accepted costs can be recovered even when their original payload used obsolete mappings. Existing staging or imported costs are not posted again. An unavailable lookup blocks resending. Read/write timeouts are displayed as **Oracle result unconfirmed**, including historical timeout responses; they are not proof that the POST was rejected.

During the equipment investigation, `CB-EQP-00005-1` used local demo asset `DMP-031`. The permanent-cost lookup returned no match, but staging lookups timed out, including a batch-scoped request. Its outcome remains unconfirmed. No replacement asset, document mapping or successful staging result has been invented. The read-only [Gemini investigation prompt](ORACLE_NONLABOR_DISCOVERY_PROMPT.md) lists the required tenant values and reconciliation checks.

Validation: 41 offline adapter/mapping/date-policy tests passed, 34 frontend tests passed, and the production build compiled. The existing 7 push and 8 reference tests passed. The new 5 equipment/material queue cases passed after correcting a configuration-save constraint discovered in their first run; these cases also cover protection against stale Setup saves. Live checks confirmed the mapping endpoints, running UI controls, and an Oracle inventory catalog lookup (11 organization rows for the queried item). No equipment/material cost POST was sent during live verification, and the failed equipment line remains at its original one attempt. Successful nonlabor staging is not yet verified: the tenant currently has no CostBridge nonlabor routes/resource mappings configured.

1. Add `ORACLE_FUSION_BASE`, `ORACLE_USER`, and `ORACLE_PASSWORD` to the private backend environment file. Keep these values out of source control and shared ZIP files.
2. Start CostBridge and open **Oracle Fusion PPM**. Select **Test connection**.
3. Entry pages refresh their choices automatically through `/api/entry/projects` and `/api/entry/context`. Explicit **Projects**, **Workers (HCM)**, **Tasks / WBS**, and **Project Teams (PPM)** sync remains available for the wider master-data/planning snapshot. Standalone Project Teams sync pulls Projects and Workers first. A successful sync does not prove that every worker belongs to every project.
4. In **Planning**, choose the correct Oracle project and a chargeable leaf task. Build a crew with employees whose real project assignments cover the entire plan period. Publish the plan. Entry pages only offer crews with a published plan matching the selected project, task and date; manual entry can leave crew blank.
5. For sponsored projects, have the Cost Controller populate **Award & Funding Source** using the authoritative Grants Management values. Do not infer a grant award or source from a project name or screenshot.
6. Configure the Business Unit's Transaction Source, labor Document, Document Entry, and currency to values enabled in the tenant. Only enter an expenditure-organization override when Finance explicitly requires it.
7. Create a small test labor line with a valid project-team worker, chargeable leaf task, real expenditure date, and approved quantity. Review the outgoing payload before pushing. Verify that project, task, PersonNumber, date, BU, transaction source, document and flexfields match the intended source transaction.
8. Push the test line. A CostBridge `Staged in Oracle` status means Oracle accepted the interface record; run or monitor Oracle's Import Costs process and reconcile its result before marking it posted in any downstream report.

## Handling the current demo data

- The former CAP10001 and SFI20001 seed plans used workers that do not match the project team rosters shown in Oracle. Sync the live PPM project teams and rebuild/publish those plans from the filtered roster.
- The previous SFI20001 `Task 100 → Task 217` substitution has been removed. Re-sync the WBS and select the task Oracle actually reports as active, chargeable and lowest-level for the expenditure date. Do not assume `217` is valid simply because an earlier test accepted it.
- Existing CostBridge cost lines retain the task and date they were originally created with. Lines containing an invalid task or missing grant metadata will now fail preflight rather than being rewritten. Correct the source entry / approval and create a new cost line after the project configuration is verified. Reconcile any earlier Oracle `Rejected` interface rows before retrying the same reference.

## Notes and deployment cautions

- The project-team roster is replaced only after the complete PPM pull has resolved its PersonIds to HCM PersonNumbers and all local project/employee references validate.
- `TrackTimeFlag` defaults to false and is retained for audit. False/unknown values alone do not disqualify an otherwise valid project assignment. Other Oracle transaction controls still apply during Import Costs.
- Task transaction start/completion dates are used when present; scheduled task start/finish dates are used as a fallback. Verify task-level transaction controls in the target Oracle tenant; date validity alone does not replace the tenant's other transaction controls.
- Sponsored flexfields, BU values, transaction sources, documents, currencies, and expenditure type names are tenant configuration. Offline tests cannot prove that a target Oracle instance accepts those values.
- Do not reuse credentials or ticket files that were included in the original working archive. Rotate exposed credentials before deploying this package.
