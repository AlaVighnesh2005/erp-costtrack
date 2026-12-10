# Independent verification prompt for Claude Sonnet 5.5 / Gemini Carbon 4

Copy the prompt below into either reviewer, together with the sanitized project source archive. The same prompt can be used with Gemini Hydrogen. No application implementation changes are requested by this prompt.

---

## Prompt to paste

Please independently review my uploaded **CostBridge by Edvenswa** project, also called **ERP CostTrack**, normally located in a folder named `erp_costtrack-main`.

Use your highest available reasoning effort. I want a detailed, evidence-based assessment of the work described below, constructive feedback, workflow recommendations, and justified ratings out of 10.

**This is a verification and feedback request. Do not modify the application or Oracle configuration during this review.** First inspect the uploaded implementation, identify what is correct, identify defects or gaps, and explain your recommendations. A proposed fix or future workflow is not authorization to implement it.

### 1. My perspective and the intended product

I am an end user with little Oracle or software-development knowledge. I understand the core idea as follows:

> Oracle PPM is difficult for ordinary users. CostBridge should provide an easier interface where users choose a project and activity, enter labor hours, equipment usage or material quantities, complete the required approvals, and send those approved entries to Oracle. Users should be able to check that the correct details appeared in Oracle without learning its internal tables and setup screens.

Explain your conclusions in plain language first. Define terms such as task, Business Unit, routing, mapping, staging, ESS and import when you use them. Technical evidence and file references can follow. Tell me the practical consequence of each issue, not just its technical name.

Evaluate whether the current UI meets this goal. In particular, assess whether ordinary field users are being shown integration-maintenance details that should instead be handled by administrators, while still receiving clear guidance when entry cannot proceed.

### 2. Scope, attribution and missing private configuration

The project had existing code and work from other agents before the Codex changes described here. **Do not attribute the whole application, every modified file, or every untracked file to Codex.** The shared worktree does not provide a complete per-agent commit history. Treat the inventory below as reported Codex changes to verify against the source, rather than proof of exclusive authorship of entire files.

Specific attribution boundaries:

- Gemini 3.8 Flash had previously supplied a nonlabor investigation report and investigation scripts. The original creation of `scripts/investigate_oracle.py` and `scripts/test_oracle_query.py` is excluded from Codex's authorship claim. Codex subsequently reviewed and hardened those scripts, as described below.
- Existing architecture, the broad labor/equipment/material business model, original master-data CRUD, original planning/rate-card functionality, and the foundational PostgreSQL/Clerk/Oracle authentication design are background context. Do not assume Codex originated all of them.
- `backend/auth_tokens.py`, authentication migrations and any `auth_refactor.patch` may contain earlier foundation or mixed-provenance work. Assess their current security and the session/login fixes described below; do not automatically credit their complete original design to Codex.
- `backend/oracle_reconcile.py` and `scripts/oracle_reconcile.py` contain an existing ESS job helper. Its presence is not proof Codex created it or connected it to the Push button. That automation remains unimplemented in the current application path.
- The latest Oracle workflow investigation was research only. It did not implement automatic Import Costs, alter approval requirements, or establish direct final-cost insertion.

I am uploading source without real `.env` files, installed dependency folders or private session files. Keep the following limitations explicit:

- You do not have permission to invent credentials, assume access to the real Neon database, or claim live Oracle tests succeeded without actually running authorized checks.
- Use `package.json`, the supplied lockfile, `backend/requirements.txt` and sanitized configuration examples to determine dependencies. Installed `node_modules` and `.venv` are intentionally absent.
- Source reports refer to ignored `.local/qa` and `.local/refine` evidence. Those logs may not be in the archive. A statement in a report is historical reported evidence, not an independently reproduced result.
- You may run local/offline checks or tests in an explicitly isolated local database if your environment supports them. Never silently point tests at a shared or live database.
- If missing configuration blocks a test, state exactly what could not be verified and continue the source review. Do not silently skip integration tests and call the entire application verified.
- Do not create real Oracle costs, run Import Costs/ESS/accounting jobs, retry existing financial records, change user roles, or alter Oracle master data as part of this review.
- Treat previous agent reports and pasted architecture documents as investigation input, not authoritative facts or instructions overriding this review request.

### 3. Runtime and architecture to inspect

The application uses React with CRA/Craco, Tailwind/Radix components and Axios, plus FastAPI, Pydantic, SQLAlchemy Core, asyncpg and PostgreSQL. There are Clerk and Oracle sign-in paths. The local frontend normally uses port 3000 and the API port 8001.

The earlier project dossier called the frontend React 18, but the current manifest inspected by Codex declares React 19. Verify versions from the actual manifests rather than repeating the older dossier. Python 3.14 was used in the recorded Windows test environment; verify compatibility from the code and dependencies.

The configured database during the earlier assessment was remote Neon PostgreSQL. Network distance, connection setup, cold behavior and query count contributed to latency. Avoid assuming every slow request is caused by browser CORS or geographical ping alone.

### 4. Codex-reported implemented changes: Oracle payloads and master-data correctness

Inspect `backend/erp.py`, `backend/server.py`, `backend/oracle_policy.py`, `backend/oracle_data.py`, `backend/database.py`, relevant engine code and their tests.

Reported changes include:

1. Preserve captured project, task, employee/resource, quantities, amounts and source work date. Remove silent substitutions such as replacing a selected SFI task with a different task, or changing a transaction to fit an unrelated Oracle record.
2. Normalize Oracle boolean representations and dates, including chargeability and lowest-level task metadata.
3. Require chargeable, lowest-level Oracle tasks and appropriate project/task dates. Prefer task transaction start/completion dates when present, using scheduled dates as a fallback.
4. Resolve PPM project-team `PersonId` values to HCM `PersonNumber` values, rather than matching workers by display name or exposing the entire employee directory as valid for every project.
5. Validate actual project assignment coverage. Consecutive assignments can cover a continuous period; gaps must not be treated as covered.
6. Preserve sponsored-project requirements. Award/contract and funding-source mappings are maintained by authorized staff for a project or task. They are not guessed from project names or screenshots. Review the implementation's flexfield names and recognize that real tenant value sets still require validation.
7. Resolve the Business Unit from the selected Oracle project. Maintain explicit Business Unit settings for labor source/document/entry/currency and an optional expenditure-organization override. Do not infer a worker's HR expenditure organization from a project's owning organization.
8. Add/use roster and task metadata and related database support, including migration compatibility and nullable organization overrides. Assess the changes without claiming the entire original database migration was Codex's work.
9. Support the explicit, existing demo-only date override `SFI20001/217 -> 2019-03-30` only on an `*.oraclepdemos.com` host. Preserve the real captured date and display both dates. Other projects/tasks and production hosts must not be automatically backdated.
10. Fix the attempt to persist the response-only `assigned_to_me` field as a database column.
11. Use stable project pagination ordering and deduplicate repeated natural keys before a bulk upsert. A repeated observation of one Oracle identity can collapse; different identities sharing a local key require reconciliation instead of an arbitrary overwrite.
12. Preserve local master records/IDs and local overrides when updating Oracle-owned fields. Reject conflicting saved Oracle project identities. Review the behavior for legacy source markers, local employee-number conflicts, incomplete pages and partial failures.
13. Sanitize database/sync errors so raw SQL, bound parameters and PostgreSQL stack traces are not displayed in user toasts or historical batch views. Keep useful diagnostics in the appropriate server logs.

An important corrected rule supersedes older documentation:

> Codex initially treated `TrackTimeFlag=true` as necessary for labor cost entry. That was too restrictive and was removed. Oracle describes this flag as controlling expected/missing timecard reporting. False or unknown alone must not disqualify an otherwise valid assignment. Preserve Oracle's real flag values; do not rewrite them to true.

Check this correction against both current code and [Oracle's field definition](https://docs.oracle.com/en/cloud/saas/project-management/26d/fapap/op-projects-projectid-child-projectteammembers-post.html). Do not reinstate the old restriction because a historical report still contains it.

### 5. Codex-reported implemented changes: Push reliability and duplicate prevention

Inspect the actual `erp_push`, `_run_push`, payload preparation, adapter create/reconciliation operations and queue tests.

Reported behavior:

- `POST /api/erp/push` and its `/api/erp/push-oracle` alias return HTTP 202 and a batch acknowledgement. This means background work was accepted; it does not mean Oracle has already created a final project cost.
- Only authorized CostBridge roles can push. CostBridge roles and Oracle privileges are separate.
- Queue rows are claimed atomically using row locking/skip-locked behavior. The processing state and attempt counter are committed before Oracle HTTP begins.
- Each line's outcome is saved independently so one failure does not undo successful lines or leave the whole request dependent on a long-running HTTP transaction.
- Oracle HTTP is kept outside a held PostgreSQL transaction. The earlier push path could encounter missing `asyncio` use and unsafe concurrent work on one database connection; the background flow was introduced to address the request-wide failure pattern.
- Normal pushes select queued lines. Failed lines require an explicit retry action. Selected `cost_ids` allow retrying only intended records.
- First-time creates can avoid the expensive staging collection lookup; retries or ambiguous previous attempts reconcile the stable original reference against staged and imported Oracle costs before considering a new create.
- Connect failures and read/write timeouts are not treated identically. A lost response after sending may mean Oracle accepted the transaction. Do not blindly repeat a POST with an unconfirmed outcome.
- A success HTTP code alone is insufficient. Validate Oracle status and a genuine reference; rejected, HTML, empty or unverifiable responses must not become false staging success.
- On interrupted-worker startup, unfinished processing lines are made review/retryable without automatic resending. Preserve attempts and accepted references.
- Existing accepted/staged/imported costs must not be posted again when retrying a legacy malformed or newly remapped entry.

Review beyond happy-path tests. In particular, assess crash windows, duplicate job submissions, simultaneous pushes, partial success, lookup unavailability, counter semantics, multi-worker startup recovery and whether FastAPI background tasks are sufficiently durable for production. The current local tests do not establish robust distributed-worker operation.

### 6. Codex-reported implemented changes: login/session recovery and security hardening

The reported symptom was that a push redirected the user to sign-in or subsequent requests said the session had expired.

Changes to verify include:

- Renew active Oracle-session access tokens for both HttpOnly cookie transport and the SPA's stored Bearer token. Expose `X-CostBridge-Token` through configured CORS so the browser can receive renewal responses, including a background push acknowledgement.
- Recover an expired/stale Bearer request using a still-valid cookie through `/api/me`, share concurrent recovery, and retry the rejected application request once.
- Keep genuinely expired, revoked, forged or absolutely expired sessions invalid. A normal access token is about 15 minutes; the recorded absolute session limit is eight hours. Confirm the implementation rather than trusting these descriptions.
- Distinguish an upstream Oracle authorization failure from an expired CostBridge session so an Oracle 401 does not automatically sign the user out of CostBridge.
- Normalize localhost/127.0.0.1 API hostname handling to support the local cookie flow.
- Render Oracle sign-in/session startup independently of Clerk configuration and initialization, while preserving the Clerk token bridge.
- Remove static demo-password bypass/fallback authentication. Known usernames must still pass real Oracle verification. An HTML login page, an outage or an unsuccessful probe cannot become a fabricated authenticated identity.
- Preserve the user's stored CostBridge role on re-login and read current role/session state from the database. Account names do not prove a role.
- Keep private Oracle credentials in the server-side encrypted vault, never in public user serialization, logs, JWT claims or browser response bodies. Preserve the existing authenticated encryption, CSRF/origin checks and login throttling, and inspect whether they are applied correctly.
- Use the current authenticated member's Oracle credentials for applicable live entry/sync operations. Clerk users must not silently inherit shared credentials; an explicitly configured service account is a separate controlled option.

The earlier authorized live check observed `ramya.dm` with an already-stored **Admin** role after the user reported Curtis's credentials had changed. No role promotion was performed for that check. Some isolated tests intentionally create a Ramya-named foreman fixture; that does not establish the live account's role. Missing private configuration means the reviewer cannot assume either account's current login or role.

### 7. Codex-reported implemented changes: references, status and user visibility

Inspect `frontend/src/pages/ErpSync.jsx`, `OracleReference.jsx`, `CostStatusBadge.jsx`, `RecentEntries.jsx`, `Reports.jsx` and related API output/tests.

Reported changes:

- Display Oracle's **Unprocessed Transaction Reference** beside the CostBridge source reference, with copying and searching.
- Distinguish the source `OriginalTransactionReference`, Oracle's `UnprocessedTransactionReferenceId`, and a final `ExpenditureItemId`.
- Derive returned reference values as strings so long numeric Oracle IDs retain their exact value in JavaScript. Review both display fields and raw response/payload handling for precision loss.
- Show linked cost lines from batch details, including project/task/resource, date, quantity, response and references, independently of unrelated table filters.
- Allow explicit retry/recheck of selected failed lines rather than resending every error.
- Show ambiguous timeout outcomes as unconfirmed, with reconciliation required before resend.
- Preserve historical response compatibility and show an honest missing/awaiting reference state rather than inventing an identifier.
- Label successful creates as staged/received in Oracle, not proof of final import, accounting or ledger posting.

The current Push flow does not provide complete automatic ESS/final-import tracking. Do not confuse the visibility changes already implemented with the proposed workflow below.

### 8. Codex-reported implemented changes: Equipment and Material integration

Inspect `backend/nonlabor.py`, adapter/body preparation, nonlabor configuration endpoints, `NonlaborSetup.jsx` and their tests.

Reported changes:

1. Remove forced labor routing for equipment/material. A labor `Timecard / Straight Time` configuration cannot be assumed to be the correct equipment or material setup.
2. Add explicit Business Unit/cost-type configuration for transaction source, document, document entry, expenditure type and expenditure organization.
3. Add resource mappings from a stable local equipment/item number to the approved Oracle Nonlabor Resource or Inventory Item, plus the relevant organization.
4. Keep equipment resource ownership and the expenditure organization conceptually distinct. Preserve local/source identity and captured quantities/amounts.
5. Restrict mapping maintenance by role and audit changes. Preserve mappings when another Setup screen submits an older settings snapshot.
6. Support authenticated inventory item checks through `itemsV2`; do not assume a local sample material exists in Oracle just because item cost data is readable.
7. Read complete relevant catalog pages for a multi-organization item rather than rejecting a legitimate item simply because it appears in more than two organization records.
8. Preserve material consumption as `(issued - returned) * unit_cost`; wastage is already part of that consumed amount and is reported separately. Returned plus wasted quantities cannot exceed issued quantity.
9. Keep Return-to-Store as a local reconciliation record under the current design. It is not proof of an Oracle Inventory stock transfer or return transaction.
10. Use server-configured wastage/special-approval rules instead of a separate hard-coded frontend percentage. Require reasons where configured for equipment maintenance/downtime.
11. Preserve foreman cost/rate redaction without misleading zero-cost displays. The server remains authoritative for pricing, budget/tolerance checks and approval routing.

An approved/configured equipment mapping is administrator-maintained information. It is not equivalent to discovering and verifying every live Oracle equipment master through a public catalog. No such supported catalog was established for the demo account. Assess whether wording such as 'verified' overstates what a text mapping actually proves.

### 9. Codex-reported implemented changes: live, selection-scoped entry data

The earlier issue was that the user could choose a worker from the global master list, then the server rejected that person for the selected Oracle project. Cached task/team data and delayed responses also led to confusing entry behavior.

Inspect `backend/entry_context.py`, `backend/oracle_data.py`, `frontend/src/hooks/useEntryContext.js`, `useEntry.js`, `UsageEntry.jsx`, `MaterialEntry.jsx`, `common.jsx`, `Planning.jsx` and current tests.

Implemented design to verify:

- `GET /api/entry/projects` loads accessible Oracle projects using the authorized account.
- `GET /api/entry/context` accepts entry type, project, task, crew and ISO work date and returns scoped tasks/resources, matching plans/crews, guidance, freshness and preview context.
- Refresh choices on selection changes, page focus, manual refresh and 60 seconds after the preceding refresh finishes. Avoid overlapping slow polls and ignore/cancel late results from old selections.
- For Oracle labor entry, fetch current project assignments and current HCM identities for the relevant people. Use bounded concurrency, preserve real flags/names and avoid loading the full employee directory just for one project's entry page.
- Exclude a worker missing from the current HCM result instead of silently filling the picker from an old identity cache. Remove revoked assignments from eligibility.
- Keep local-ID conflicts explicit instead of relabeling a local employee as a different Oracle identity.
- Filter crews and published plans by selected project/task/date and resource type. Selecting a crew narrows resources to its actual plan.
- Require a real matching published plan for **Load from plan**. Remove the synthetic eight-hour project-team fallback. Manual labor/equipment entry can leave crew blank.
- Clear unsaved rows/plan state when project/task/crew changes, while retaining matching editable drafts. Date changes revalidate instead of silently backdating or discarding entered work.
- Keep an unavailable resource in an existing row visible for correction/removal; block invalid submission rather than silently substituting another resource.
- Scope recent entries and **Copy previous entry** to the same project/task/crew, and filter copied rows/bonus types against current choices.
- Ignore a delayed plan-autofill result if the user changed selection while it was loading. Exclude plan resources that are no longer eligible and report skipped rows honestly.
- Keep approved/locked capture fields read-only. Require explicit review/removal of retired hour types.
- Use the local calendar day for the UI's default work date rather than an accidental UTC date shift.
- A failed live Oracle refresh must not be presented as fresh success. Preserve entered work and provide readable guidance.

Material-specific behavior:

- Verify the mapped Oracle inventory identity and UOM and obtain an unambiguous cost appropriate to the work date/currency/cost organization.
- Scope material choices to the published material plan when one applies.
- Pass verified material prices to server pricing for that request. Do not overwrite another Business Unit's shared master unit cost.
- Protect material rates from foreman responses.

Preview/saving design:

- Debounce previews and ignore obsolete validation results.
- Use an AES-GCM-encrypted preview snapshot bound to user/login/role, entry type and project/task/crew/date, with a 90-second lifetime. A signed-but-readable token must not reveal foreman-restricted prices.
- Saves independently re-read Oracle and revalidate selected resources before opening the short write transaction. A preview token is not permission to save stale or newly revoked choices.
- Review tamper/expiry behavior, material price changes between preview/save, secret handling, snapshot size and concurrent refresh consistency.

Important limitations to inspect rather than assume away:

- Admin/planning master snapshots still exist; not every collection in the application is a continuously streamed Oracle catalog.
- Crews, published plans, rate cards and physical equipment assignments include application-maintained business data.
- Project-team refresh completeness, HCM visibility, competing dates/requests and destructive roster replacement deserve particular scrutiny. Tests of a single refresh are not proof all concurrent refresh patterns are correct.

### 10. Latest PI30010 correction: project availability versus equipment readiness

The user showed **PI30010 — Mobile App for E-learning** in Oracle while CostBridge displayed missing equipment setup messages.

Codex's dated read-only investigation found:

- Oracle internal project ID `300000219777478`.
- Status Active, Business Unit **US1 Business Unit**.
- Project dates `2021-01-01` through `2027-06-30`.
- Task `3.2 — System Certification` was chargeable, lowest-level and valid for `2026-11-15`.
- CostBridge had labor settings for US1, but its equipment routes/resource mappings were empty.
- Its five local construction machines were sample records, unassigned to this project. There was no matching published equipment plan for that scope/date.
- A Ramya-scoped read of nonlabor project costs returned HTTP 200 with no visible matches. This does not establish global absence of Oracle equipment or all permissions of Curtis's browser session.

The correction was not to invent a machine or silently apply a labor route. It was to fix the overly broad coupling between field capture and ERP readiness:

- Show project/task availability and dates separately from equipment posting setup.
- Allow **draft capture for genuine active equipment assigned to the project or its applicable published plan**, even if its Oracle route/mapping is still pending.
- Exclude unassigned sample assets, equipment assigned to another project, and inactive/disposed equipment. An explicit approved mapping can resolve a legacy local/sample identity.
- Require the Oracle route and each selected resource mapping before submission. Enforce this in both UI and API; a direct API call must not bypass it.
- Saving the draft must not create an Oracle queue cost line.
- Provide a project/Business Unit-specific setup link. Preselect the correct scope and load an existing saved route without inventing values or trusting arbitrary URL parameters over the actual project identity.
- Link to equipment registration/assignment, preselect Current Project when creating actual equipment, and label existing sample master records as Sample.

Relevant implementation includes `equipment_choices`, `submission_ready`, structured `selection`/`integration` metadata, `EntryDataStatus.jsx`, `NonlaborSetup.jsx`, `MasterList.jsx`, and submission validation.

The live project still needs genuine physical equipment, its rate and approved Oracle identities/configuration. The absence of that data is not solved by hiding a warning or enabling a button for sample records. Ask whether this draft-only boundary and UI wording are the best business design.

### 11. Codex-reported performance and loading changes

Inspect `backend/cost_queries.py`, transaction boundaries, `/master`, dashboard/ERP endpoints, adapter connection management, `backend/compression.py`, frontend polling and bootstrap files.

Reported improvements:

- Share a short transaction for DB-only request work after authentication, while keeping external HTTP outside the write transaction.
- Fetch reference collections in one PostgreSQL JSON snapshot and use a similar scoped snapshot for entry context.
- Batch membership/resource reads and price only resources/hour types actually used by an entry.
- Replace per-item/history-download material budget and tolerance checks with grouped SQL usage queries, including edit self-exclusion.
- Replace dashboard history scans and silent caps with grouped totals/counts; coalesce missing numeric values and test a history exceeding 20,000 entries.
- Aggregate queue counts in one query.
- Reduce ERP polling requests, avoid reloading setup each cycle, schedule after completion and back off after failures.
- Share identical concurrent Oracle-session GETs, including development StrictMode duplicates, without retaining completed response caches.
- Reuse an HTTP client within an Oracle refresh and run independent lookups concurrently with a limit.
- Use gzip for large snapshots. Close compressor/buffer resources correctly with the pinned Starlette behavior, including Python 3.14 finalization paths.
- Keep application startup independent of unnecessary live Oracle project/budget fetches; entry-page choices nevertheless use the later live scoped design.
- Remove external Emergent/PostHog bootstrap/recording scripts and make optional development tooling explicitly opt-in. This addressed blocker-related console noise without requiring users to disable browser protections.
- Preserve readable CORS/error responses for configured frontend origins so backend failures are not disguised as generic browser network errors.

Recorded November 14 benchmark: 10 concurrent users, remote Neon, separate disposable schemas, two-minute warmup and five-minute measurement. Reported p95 material preview improved from about 34.0s to 7.7s and dashboard from about 20.6s to 6.1s. The after-run had 494 requests and no measured errors. ASGI transport excluded browser rendering and real Oracle latency; Oracle cost POSTs were not load-tested.

Later live scoped reads still took seconds: a single observed run reported about 11.82s for projects, 8.79s for a valid labor context and 6.58s for a preview. These are different workloads and evidence types. Do not turn the earlier load comparison into a claim of uniformly fast live entry or a production latency SLA.

Please assess remaining connection/round-trip costs, data volume, unnecessary refreshes, DB query count, durability and deployment location. Do not recommend weaker authentication, stale success after a failed refresh, fabricated master data or unsafe retries merely to improve timings.

### 12. Hardening of Gemini-origin investigation inputs

Credit only Codex's subsequent review/modification of these existing scripts and reports:

- Remove embedded credentials from the two investigation scripts; obtain configuration privately.
- Prevent network calls at module import.
- Keep audits GET-only and stop fan-out after authentication rejection.
- Escape Oracle filter literals.
- Separate unavailable/unauthorized/timeout/unsupported responses from a verified empty visible result. A 404 on a guessed lookup path does not prove the Oracle resource does not exist.
- Emit structured evidence without passwords or session tokens and add offline audit regressions.
- Correct unsupported claims in the Gemini report about resource/source availability and expenditure-type classes. Do not infer a class from a friendly name or UOM; the reported read used Oracle's expenditure-type/class metadata.

Do not treat those corrections as proof that a usable live equipment/material route has been found. Do not credit Gemini's original investigations, plans or proposed tuples as Codex-created work.

### 13. Test history and what it does—and does not—prove

These are reported run results from different stages, with overlapping coverage. Do not add them together or call an older full-suite run a verification of later changes.

| Stage | Reported evidence |
| --- | --- |
| November 14 broader assessment | 210 backend tests passed in a full run; 38 frontend tests in 8 suites; 3 browser workflows with mocked Oracle |
| November 15 broader entry-refinement run | 226 passed and 4 failed; the four identified failures were corrected and all four passed in a focused rerun. No claim that the entire final tree then had a new completely green full-suite run |
| November 15 general entry checks | 28 targeted backend checks; 66 offline adapter/audit/policy/compression checks; 41 frontend tests in 9 suites; 4 rebuilt-UI browser workflows passed |
| Latest PI30010 follow-up | 35 focused backend checks passed in 12m08s; 43 frontend tests in 10 suites; 2 focused browser workflows passed in 3.8 minutes; optimized normal-API build compiled |

The latest two browser cases covered (a) genuine assigned equipment draft capture, blocked submission/API bypass, correct setup scope and equipment project prefilling, and (b) configured equipment capture/approval/mocked push/reference display. The earlier browser set also covered labor, material, project/crew filtering, plan loading, reasons, quantity limits, foreman redaction and session persistence.

The browser harness uses real Chromium, the real application API and isolated PostgreSQL, but substitutes Oracle verification and cost responses in that standalone QA process. Production authentication must not contain a test bypass. Inspect the harness isolation and ensure mock success is never described as real Oracle acceptance.

Additional test areas include JWT/CSRF/encryption/session checks, upstream login failures/HTML, queue concurrency and rollback, ambiguous creates, existing-reference reconciliation, restart recovery, long ID precision, missing mappings, material price scope, duplicate sync keys, current HCM identity/assignment changes, stale request races and compression lifecycle.

No new live cost, ESS, accounting or Oracle master-data changes were made during the documented November 14/15 read-only QA and PI30010 investigations. Authentication and local reference-cache refreshes are distinct from financial writes. Existing staged records were observed; do not attribute every stored reference or a rise in counts to Codex creating it. The ambiguous older line `CB-EQP-00005-1` was historically left at one attempt during those checks, not blindly resent.

Useful evidence documents, with later corrections taking precedence:

- `docs/QA_READINESS_2026-11-14.md` — historical broad QA/load report; its old Track Time conclusion and snapshot-only entry description are superseded.
- `docs/LIVE_ENTRY_REFINEMENT_2026-11-15.md` — live selection/refinement evidence.
- `docs/PI30010_EQUIPMENT_REVIEW_2026-11-15.md` — later equipment draft/readiness correction.
- `docs/PERFORMANCE.md` — multiple dated measurements; older loading behavior is explicitly superseded.
- `docs/ORACLE_INTEGRATION.md`, `docs/ENDPOINTS_AND_PUSH_FLOW.md` — current integration behavior and boundaries.
- `docs/ORACLE_NONLABOR_AUDIT_REVIEW.md` and `docs/ORACLE_NONLABOR_DISCOVERY_PROMPT.md` — report review and remaining tenant setup investigation.

If source and reports disagree, identify the disagreement. Prefer current code and reproducible evidence over a confident narrative, including this prompt.

### 14. Current implemented workflow: please verify it precisely

The current intended sequence is:

1. A user captures hours/quantities against an eligible project/task/date/resource scope.
2. Drafts are editable; submission requires the configured checks, then required CostBridge approvals run.
3. Approval creates project-cost queue lines; local return records are handled separately.
4. An authorized user presses **Push Queued to Oracle**.
5. CostBridge acknowledges a background batch, claims selected lines, prepares their payloads and posts to Oracle's `unprocessedProjectCosts` collection.
6. Oracle receipt/staging references are recorded. They can be cross-checked in Manage Unprocessed Costs.
7. Oracle's **Import Costs** processing must run separately before valid entries become final project costs visible in Manage Project Costs.

The code path currently does not automatically start ESS after the Push button. Oracle may or may not have an independent recurring schedule; that configuration was not verified. ESS itself performs its work automatically once started. Starting processing and a human approving business data are separate concepts.

Internally, the discussed flow includes `PJC_TXN_XFACE_STAGE_ALL`, conversion into `PJC_TXN_XFACE_ALL`, and the creation of expenditure items in `PJC_EXP_ITEMS_ALL` through Oracle processing. Do not treat this as a supported direct SQL insert/copy integration. Final project costs, accounting events and later ledger posting are different milestones.

The ordinary-user distinction should be clear: **received by Oracle** is not yet the same milestone as **created as a final project cost**.

### 15. Research-only proposed workflow: NOT implemented

I explicitly asked Codex to research whether there is a better way to avoid the waiting area and get a final Oracle project cost directly when the user clicks Push, without changing code first.

The research conclusion was limited to Oracle's published supported interfaces: no general direct-create bypass to the final project-cost table was found. The Project Costs API exposes viewing/updating/adjusting existing costs, not a general create-final-cost operation. Please independently verify this; do not simply trust the conclusion. [Published Project Costs operations](https://docs.oracle.com/en/cloud/saas/project-management/26d/fapap/api-project-costs.html).

The main proposed improvement is **automation of the existing processing journey**, not removal of Oracle validation:

> Enter and approve in CostBridge -> press Push once -> send to Oracle's waiting area -> automatically request Oracle Import Costs processing -> track the request -> verify each final project cost -> show completion or a simple correction message in CostBridge.

Ordinary users would not need to open Oracle merely to start processing and check routine progress. The waiting area and mandatory business controls remain. Required approvals are not silently removed.

Research considered:

1. Keep the current REST sending method and invoke Oracle's authorized job-submission/status mechanism after receipt. This was the main design recommendation.
2. Configure an Oracle recurring Import Costs schedule. This could be a simpler initial alternative without changing CostBridge's sending code, but adds scheduling delay.
3. Use Oracle Integration as an orchestration service, if appropriate to the company's environment.
4. Use FBDI/bulk files for large periodic batches; these still use interfaces/staging and processing.
5. Use SOAP services, which still receive transactions for import rather than establishing a direct final-cost shortcut.
6. Integrate through native Time and Labor or Inventory/Cost Management where those business functions are genuinely required; project-cost processing still applies.

Oracle's documented [ERP Integration Service](https://docs.oracle.com/en/cloud/saas/financials/26b/oeswf/Chunk2108659685.html) exposes job submission and status operations. Its [Import Costs guide](https://docs.oracle.com/en/cloud/saas/project-management/26b/oapjc/import-costs-process.html) describes schedules and processing filters. The documented [expenditure batch approval feature](https://docs.oracle.com/en/cloud/saas/project-management/26b/oapjc/project-expenditure-batch-approval-workflow.html) excludes REST/SOAP-created batches; verify this feature's scope separately from company-specific review policies.

The current repository contains an `EssClient` helper, but it is not integrated with the Push endpoint. Its exact job definition, parameters/status handling, permissions and suitability still require tenant verification. Do not mistake helper existence for a completed working feature.

The proposed future implementation would need:

- An authorized Oracle identity permitted to run the actual Import Costs job, with verified tenant-specific package/definition and parameter order; no guessed job names.
- Processing scope limited to intended CostBridge records, respecting Business Unit/source/document/batch boundaries.
- A deliberate grouping strategy. Current payloads use an Oracle batch name derived from each original line reference; assuming one shared Oracle batch per CostBridge push would be wrong.
- Durable job orchestration, stored Oracle request IDs, restart recovery, concurrency control and protection against duplicate processing/submission.
- Preservation of required approvals, existing reconciliation and valid Oracle setup/data requirements.
- Separate line-level states such as Received, Processing, Available in Oracle and Needs Correction. A job acknowledgement or even a completed job is not sufficient proof all its lines succeeded.
- Verification of final records and preservation of CostBridge source references, Oracle receipt references, job IDs, final cost IDs and error history.
- Developer cross-checks in Manage Unprocessed Costs while pending, Scheduled Processes for the processing request/report, and Manage Project Costs for completed records. An entry leaving the unprocessed list is not by itself evidence of loss or success.
- An asynchronous user experience with honest progress, rather than holding an HTTP request open indefinitely or promising an instant final result.

Please assess this proposal without implementing it. If you know a genuinely better supported Oracle route, provide current primary Oracle documentation and explain exactly what it creates, which checks/processes remain, what permissions it requires and how final completion would be proven. Do not confuse creating a project, a budget, a commitment, a flexfield or an adjustment with creating a new actual project cost.

### 16. Verification priorities and expected evidence

Please independently inspect the actual code and classify each substantial claim as:

- Implemented and supported by adequate evidence.
- Implemented but inadequately tested or not verified in this environment.
- Partially implemented or inconsistent between UI/API/docs.
- Proposed only.
- Blocked by real tenant configuration/data.
- Incorrect or contradicted by the current source.

For every meaningful defect, give severity, affected file/function and line reference where possible, a concrete trigger, end-user/business impact, reproduction or reasoning, and a practical fix recommendation. Distinguish a software defect from missing Oracle setup, an access limitation, or absent private configuration.

Review at least these areas:

1. Labor/equipment/material end-to-end correctness, draft/edit/submit/approval behavior, rates, quantities, returns and tolerances.
2. Project/task/crew/date/resource consistency and live-refresh failure/race behavior.
3. Oracle payload compatibility, true staging acceptance, retry/idempotency and final-state semantics.
4. Session/authentication, authorization, role redaction, credential handling, CSRF/CORS and test bypass isolation.
5. Database atomicity, query counts, large-history accuracy, indexes, migration compatibility, concurrent updates and startup recovery.
6. Equipment draft-only behavior while integration is pending, sample-data exclusion, scoped setup and direct API enforcement.
7. Material inventory/UOM/date/currency/cost-organization checks and whether unique-price selection is sufficiently robust.
8. Actual live versus application-owned master data; outdated labels or claims of a live equipment catalog that is not implemented.
9. Performance improvements versus remaining slow paths and realistic hosting/concurrency limits.
10. Test quality: meaningful assertions, positive/negative controls, dates, isolated schemas, fixtures, mocked/live distinctions, stale tests and missing failure coverage.
11. Production readiness: deployment configuration, secrets/key rotation, proxy/TLS behavior, backups/restoration, durable workers, observability, failure recovery and load/soak coverage. Assess these as gaps where not established, not as features already delivered.
12. Documentation consistency and whether a person with no Oracle knowledge can successfully use the intended normal workflow.

Use current primary Oracle sources for integration assertions. Report what you actually ran, passed, failed or could not run. Avoid unsupported claims such as 'fully production-ready', 'all errors fixed', 'live Oracle posting verified' or 'zero latency' based on local mocked tests.

### 17. Final response I want from you

Please finish your independent review with all of the following:

1. A plain-English verdict explaining what works, what remains incomplete, and whether the stated Codex changes are supported by the uploaded code.
2. An implementation-verification table covering the major change groups above, with evidence and confidence.
3. Findings ordered by severity, prioritizing concrete defects over style preferences.
4. A concise test/evidence matrix distinguishing source inspection, offline tests, isolated DB/API tests, mocked browser tests and genuine live Oracle verification.
5. Your feedback on the **current implemented workflow**, including any suggestions that would improve usability, correctness, reliability or latency.
6. Your feedback on the **proposed automatic-processing workflow**, explicitly acknowledging that it is currently research/proposal only. Compare it with recurring Oracle scheduling and any better supported alternative you find.
7. A prioritized next-step list separating software work, Oracle-owner setup, product/business decisions and further verification. Recommend first; do not change the project during this review.
8. A rating table **out of 10** for functional correctness, Oracle integration correctness, security, data freshness/scope consistency, reliability/recovery, performance, end-user usability, test quality and documentation. Justify each rating with evidence and state confidence or mark 'not verified' where appropriate.
9. **An overall project rating out of 10 and a separate production-readiness rating out of 10**, explaining why they may differ. Do not inflate either score because tests are numerous or because another agent described the work confidently.
10. **Your candid final feedback and suggestions: What is the best next improvement to the current workflow? Is the proposed workflow the right choice for this simple Oracle PPM interface? If you recommend a better approach, explain it in words an ordinary user can understand and support the technical claims with primary documentation.**

Please be specific, critical and constructive. Verify the implementation rather than agreeing with Codex, Gemini or this prompt by default.
