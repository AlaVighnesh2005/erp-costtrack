# CostBridge

Project cost capture for labor, equipment and materials, with plan/budget checks,
approvals, audit history and Oracle Fusion integration.

React frontend, FastAPI backend, PostgreSQL 17. Users can sign in with Oracle Fusion or with Clerk when it is configured.

## Run locally on Windows

The launcher uses Python 3.10+, Node.js, Docker Desktop with Linux containers, and the existing `.venv`. Configure the Oracle host for Oracle sign-in. Clerk keys are required only for email sign-in.

Development builds show demo username shortcuts. To show them in a private demo build, set `REACT_APP_ENABLE_DEMO_ACCOUNTS=true` before building the frontend. Each tester enters their own password.

From PowerShell:

```powershell
cd C:\Projects\erp_costtrack
.\scripts\start-local.ps1
```

The launcher installs missing database/auth and frontend packages, starts PostgreSQL
using `compose.yaml`, then starts the backend and frontend on loopback addresses.
Open http://localhost:3000. API documentation is at http://127.0.0.1:8001/docs.
Server logs are in `.local/logs`. The launcher prints the server process IDs.

The generated database password stays in ignored `.local/postgres.env` and
`backend/.env.local`. PostgreSQL data persists in the Docker Compose volume.
To stop PostgreSQL without removing its data:

```powershell
docker compose --env-file .local/postgres.env stop postgres
```

For an existing PostgreSQL server, set `DATABASE_URL` in the environment or
`backend/.env.local` instead of using the Docker launcher. See `backend/.env.example`.
Run `python -m uvicorn backend.server:app --host 127.0.0.1 --port 8001` from the root;
start the frontend with `REACT_APP_BACKEND_URL=http://127.0.0.1:8001` and `WDS_SOCKET_PORT=0`.

## My work

After sign-in, **My work** shows your date-specific work defaults, recent
selections, drafts, and approvals or Oracle costs that need your attention.
Search by project name or code while the full Oracle list loads. Choose a task,
crew and work period to see which published plans cover those dates. **Open
Planning** carries the selection into a new plan, including when you have yet
to save the defaults. Save the defaults to prefill new entries and plans, or
choose **Manual entry** to record work outside a plan. Work dates follow the
browser's local calendar.

## PostgreSQL migration

The backend uses SQLAlchemy Core and asyncpg directly. Master data, plans, entries,
approvals, ERP batches and audit records are saved in PostgreSQL tables. Foreign keys,
unique constraints and decimal rate/amount columns protect the main relationships.
Nested plan/entry lines, validation details and ERP payloads retain their JSON structure.
Existing Python cost calculations and the frontend API remain compatible.

Requests commit their database changes together. Failed approvals roll back their
status, cost lines and audit writes. Reference counters and ERP upserts are atomic.
Schema creation and sample seeding run on startup; repeated startup preserves data.

No MongoDB data is deleted or automatically imported. The new local database starts
with the existing sample dataset. A rollback requires restoring the previous backend
code/dependencies and its original MongoDB configuration. Keep both databases until
any real-data migration has been verified. Startup creates missing tables and applies
the idempotent `002_master_data`, `003_project_rosters` and `004_cost_delivery` upgrades. Migration 003 adds
HCM PersonId mapping, PPM project-team assignments, WBS leaf/chargeability metadata,
and nullable Business Unit expenditure-organization override support. Migration 004
adds batch ownership leases and Oracle receipt/final-cost tracking without
rewriting existing cost payloads or attempt history.

## Oracle Fusion integration

See [docs/ORACLE_INTEGRATION.md](docs/ORACLE_INTEGRATION.md) for the exact sync, project-team,
chargeable-task, sponsored-project, Business Unit, and cost-staging workflow. Configure
`ORACLE_FUSION_BASE`, `ORACLE_USER`, and `ORACLE_PASSWORD` in the private backend
`.env` / `.env.local` file. Never commit those values or share session-ticket files.

## Verification

The [19 November project-selection review](docs/PROJECT_SELECTION_LOADING_2026-11-19.md)
records the live Oracle timings, overlapping startup, pagination checks and
preservation of current entry behavior.

The [19 November startup review](docs/STARTUP_LOADING_2026-11-19.md) explains the
loading screen after sign-in, compact entry startup, the measured improvement,
and checks that preserve the existing data and workflows.

The [18 November latency-only review](docs/LATENCY_REVIEW_2026-11-18.md) records
measured dashboard timings, reduced query counts, duplicate-refresh suppression,
and checks that preserve the current entry and Oracle workflows.

The [18 November functional refinement](docs/FUNCTIONAL_REFINEMENT_2026-11-18.md)
describes material-return fixes, complete project-team refreshes, safer job recovery,
read-only Oracle result checking, and the current regression evidence. The
[Oracle endpoint assessment](docs/ORACLE_ENDPOINT_REVIEW_2026-11-18.md) reviews the
six endpoints suggested by the Oracle employee and distinguishes direct project
costs from a separate Oracle Time and Labor integration.

See [docs/PERFORMANCE.md](docs/PERFORMANCE.md) for the Labor Entry loading fixes,
measured request timings, and local restart/verification notes.

The [15 November live entry refinement](docs/LIVE_ENTRY_REFINEMENT_2026-11-15.md)
documents current project/task/crew/date choices, automatic Oracle refresh,
assignment eligibility, resource mapping boundaries and final checks.

The [PI30010 equipment investigation](docs/PI30010_EQUIPMENT_REVIEW_2026-11-15.md)
explains project availability, real equipment assignments, draft capture while
Oracle setup is pending, and project-specific setup links.

The [14 November QA assessment](docs/QA_READINESS_2026-11-14.md) records the full
regression and browser checks, measured latency comparison, reproducible commands
and live Oracle configuration blockers. The [endpoint and push guide](docs/ENDPOINTS_AND_PUSH_FLOW.md)
explains staging, Import Costs and the separate accounting/GL steps.

Offline Oracle adapter regression checks:

```powershell
.\.venv\Scripts\python.exe -m pytest backend/tests/test_oracle_adapter.py -n 0
```

The PostgreSQL schema tests additionally require the `asyncpg` dependency from
`backend/requirements.txt`. Full database/API integration tests require a disposable
PostgreSQL database; see the commands below.

With PostgreSQL running, run the full suite against an automatically created temporary
schema. Authentication is replaced only inside tests; Clerk users are not created.
Run serially because older regression cases share state:

```powershell
$env:TEST_DATABASE_URL = 'postgresql://qa:qa@127.0.0.1:5432/costbridge_qa'
.\.venv\Scripts\python.exe scripts/run_qa_tests.py backend/tests -n 0
```

Use credentials for a disposable PostgreSQL database. The QA runner uses the test URL for both database settings, ignores the app's `.env` files and disables live Oracle tests. The same test URL is required by `scripts/qa_browser_server.py`. Without `TEST_DATABASE_URL`, direct pytest runs skip database/API integration tests.

## Dated entries and automatic Oracle sending

Choose the project, task and crew, or choose **Manual entry** for the crew.
Then choose **Day**, **Week**, or **Custom dates**. In a Week or Custom dates entry,
include the days you worked and select **Review work dates**. All included dates
with completed rows go through approval individually. Any edits on excluded
dates are saved as drafts before submission and can be resumed from **My work**.
When several published shifts cover the same selection, choose the
**Published shift plan** you worked from.

**Push queued to Oracle** in ERP Integration previews up to 100 approved cost lines. You can narrow the batch by project and last work date before confirming. Automatic sending uses the same approved queue.

1. Sign in with Oracle and open **ERP Integration → Automatic Oracle sending**. Choose a project, time, and time zone. **Schedule several projects** saves a separate cutoff for each selected project. Each project shows whether your costs are queued, awaiting approval, or need an entry or correction. You can set a schedule for future approvals.
2. **Turn on automatic sending** saves your cutoff and enables a project for its first use. An Admin or Cost Controller can explicitly resume a paused project. Other submitters choose their own cutoffs from the entry page after the project is enabled. Day, Week and Custom dates use the same daily rule. Entry pages also support date exceptions.
3. Use `ORACLE_AUTO_SEND_AUTH=personal` to send with each submitter's Oracle sign-in. This is the default when no service account is configured. Enabling a schedule saves an AES-256-GCM encrypted credential for up to seven days, scoped to the user's account and the configured HTTPS Oracle instance. A new Oracle sign-in renews it for the user's enabled schedules on permitted projects. Pausing the last personal schedule or removing the user's access deletes the saved credential. An expired or rejected credential leaves the costs queued.
4. For an always-on deployment, set `ORACLE_AUTO_SEND_MODE=external` on the API. Run `python -m backend.auto_send_worker` from the repository root as a supervised service with the same `DATABASE_URL`, `AUTH_MASTER_KEY`, HTTPS `ORACLE_FUSION_BASE`, and authentication mode. Keep the master key in the server's secret store. The supervised worker can send while the browser and API are closed. The development launcher uses the API-managed worker by default.

When enabling a schedule or reconnecting it after an Oracle connection change, choose whether to include your already-approved costs queued for the same verified Oracle destination. That choice is off by default. A Cost Controller reviews queued lines whose destination is missing or different. Pausing a project suspends its schedules. When the project resumes, the existing active schedules also pick up eligible costs approved during the pause.

At each cutoff, the worker sends that submitter’s approved, ready costs with a work date on or before the local cutoff date. Later approvals wait for a later cutoff. The worker verifies the user's project access at delivery. Existing deployments can use `service` mode with `ORACLE_SERVICE_USER` and `ORACLE_SERVICE_PASSWORD`, or `user_assertion` with an [Oracle OAuth client](https://docs.oracle.com/en/cloud/saas/project-management/26d/fapap/configure_oauth.html) and the worker settings in [backend/.env.example](backend/.env.example). When changing modes, restart the API and worker together and save the desired schedules again.

**Received by Oracle** means the line reached Unprocessed Costs. The Oracle cost team runs **Import Costs** for the business unit and transaction source shown in the cost details. CostBridge checks the original reference and the values Oracle returns before showing **Available in Oracle**. The sending worker makes a bounded number of background status checks. Finance users can also use **Check Oracle status**.

The worker retries eligible temporary failures before dispatch. An uncertain send stays on hold for a read-only reference check. After verifying the tenant’s visibility delay, set `ORACLE_COST_VISIBILITY_GRACE_SECONDS` to allow administrators to review completed sends with an unknown result and no receipt. The review requires confirmation from the Oracle project owner or Oracle Support and a fresh lookup with the original sending account. Clearing an eligible hold enables a separate manual retry. Interrupted sends without a recorded completion stay on hold for reconciliation.

Material charges require a verified unit price, including an explicitly configured zero when applicable. Older zero prices whose source cannot be distinguished need confirmation in Master Data. Existing approved amounts are preserved, and a full return with no project charge is recorded in CostBridge.

To make equipment or materials available across projects in a Business Unit,
select that unit on the resource in Master Data. Staff can record actual usage
and save drafts. Before they submit costs for Oracle, a Cost Controller sets
the unit’s route and links each resource to its Oracle record in ERP Integration.
Published plans can fill the entry rows for the work dates they cover.

When upgrading from an older worker that does not record dispatch, stop old API and worker processes before starting the upgraded API. The migration holds ambiguous older attempts for read-only checks of their original references.
