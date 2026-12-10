# Independent CostBridge review prompts

Send each reviewer the same updated source snapshot and copy one prompt at a time. The two follow-up prompts cover the current My Work, bonus, resource and sending changes. The full application reviews below cover earlier workflows.

Upload a source-only archive with the lockfile, README, tests, `backend/.env.example`, and `scripts/qa_browser_server.py`. Exclude real `.env` files, session tickets, logs, database dumps, raw HAR recordings, `.git`, `.local`, `node_modules`, virtual environments, and old builds. Use the timing summary below in place of the recordings. Fixture credentials belong in the isolated test harness.

## Gemini 4 Neon — My Work and browser latency

```text
Review the latest CostBridge source from the perspective of a construction manager and a foreman. CostBridge is a React and FastAPI application that records actual labor, equipment and materials. Oracle Fusion authorizes the project and task. CostBridge keeps plans, approvals and delivery receipts in PostgreSQL.

Start with frontend/src/components/WorkDefaults.jsx, frontend/src/hooks/useEntryContext.js, frontend/e2e/project-loading.spec.js, frontend/e2e/refinement-resume.spec.js, frontend/e2e/cost-workflows.spec.js, and scripts/qa_browser_server.py. Read the current files before evaluating the claims. Use a disposable PostgreSQL database, fixture sign-ins and simulated Oracle. Keep application source read-only. If archive contents or execution are unavailable, name the exact missing files or tools and report source evidence only.

1. Hold the full GET /api/entry/projects response after sign-in. In My Work, select an owned, published project or search for another by name or code. Verify the quick search can return and populate the task and crew while the full list is still held. Type two different searches quickly and check that the earlier result cannot overwrite the later one. Verify full-list loading across Day, Week and Custom entry and that switching among the three entry modules reuses the loaded list.
2. Use a published crew on its covered date, then choose a different task, crew or date without a published plan. Confirm the guidance explains what is available. Click Open Planning before saving defaults and verify the project, task, crew and dates. Enter actual hours through an entry page and check that opening or refreshing a plan preserves entry edits.
3. Create a dated bonus rate. Verify that Labor Entry offers it on the first and last effective dates and omits it outside the window in Day, Week and Custom dates. Check an older bonus with a rate but no lookup. For equipment and material, verify resources from the selected Business Unit are available for manual drafts without a plan, while Oracle submission still requires the unit’s route and a verified resource mapping. Test the setup links from a finance role and the helper text from a field role.
4. Open ERP Integration while its status request is delayed. Observe whether equipment and material setup begins in parallel. Verify retries remain usable and tab focus can reuse a fresh project check while Refresh data forces a new one.

Browser evidence to compare with the current source. The earlier project-list request was 64.2 seconds for 277 projects, with 58.6 seconds recorded in Oracle and 2.3 seconds in PostgreSQL work inside that request. My Work took 6.8 seconds and ERP batch history 7.4 seconds. A later read-only targeted lookup for PI30010 on the same demo host took 4.35 seconds. The requests return different scopes. Measure any fixture-only estimates independently and label their scope.

Return the smallest set of reproducible findings. For each, provide role, steps, relevant request and response timing, observed result, expected result, source lines and a minimal proposed fix. Include an executed-test count and identify any result that needs tenant verification.
```

## Claude Sonnet 5.5 — consistency and scheduled delivery

```text
Review the latest CostBridge source for release correctness. CostBridge starts with My Work, captures daily or dated labor, equipment and material entries, routes them for approval and stages approved costs in Oracle Fusion PPM. A dedicated Oracle integration account lets a server process send at each opted-in submitter’s cutoff when their browser is closed. Import Costs is an Oracle operation after staging.

Keep the application source read-only. Use disposable PostgreSQL for DATABASE_URL and TEST_DATABASE_URL, fixture accounts, and simulated Oracle. Start with backend/auto_send.py, backend/auto_send_worker.py, backend/tests/test_scheduled_delivery.py, backend/server.py, backend/entry_context.py, backend/database.py, and backend/tests/test_entry_context.py. Confirm the archive exposes file contents. If execution is unavailable, cite the relevant code path and label it source-only.

1. Verify a missing integration account, an unavailable Oracle connection, an offline worker and a ready worker have distinct outcomes. Prove the managed worker can claim and stage a due approved cost after the browser closes. A project must be enabled by finance and the submitter must opt in. Test two time zones, a later approval, a future work date and a disabled submitter. Confirm manual and scheduled sends share the same claim. Simulate a lost Oracle response and confirm another attempt looks up the first reference while the cost stays held against another send.
2. Trace Business Unit equipment and material availability in manual and plan-based entry. Test two projects in one unit and a project in a different unit. A unit-owned resource without a mapping is available to draft, and approval for Oracle still requires its configured route and its own verified mapping. Check a configured zero material cost, a missing cost and a full return. Verify older project-bound resources still open in existing drafts.
3. Trace a dated bonus type created in Rate Cards and an older rate-only type. Compare Day and Week/Custom selection with server-side validation, including an inactive lookup and dates at the ends of a window. Check that approved pricing history is preserved.
4. Check that the PostgreSQL read optimization leaves writes, locking reads and reads inside an explicit transaction on the transaction connection. Verify live session revocation and role checks still run on each request. Compare the My Work approval count with the Approvals endpoint for the same role. Confirm the quick Oracle project search uses the request’s authenticated Oracle identity.

For a short executable check, run the managed-worker, missing-account, Business Unit resource and quick project-search tests in the two test files named above. Give a clear release verdict, identify the highest-impact failure you can prove, and give the smallest regression test and proposed correction. Explain what requires the live Oracle tenant, especially whether the designated sending identity can stage and find costs for the intended Business Units.
```

## ChatGPT 6.2 SOL or Astra

```text
Review and test the attached CostBridge source as a developer, QA tester, and first-time user. CostBridge is a React and FastAPI application for construction crews. A planner schedules resources, site users record actual labor, equipment and material usage, and authorized reviewers approve costs for Oracle Fusion PPM.

Verify that the archive includes readable source. Start with README.md, frontend/src/App.js, frontend/src/context/AppContext.jsx, frontend/src/components/LoadingState.jsx, frontend/src/components/auth, frontend/e2e, and scripts/qa_browser_server.py. Look into backend handlers and tests as each workflow requires. This revision keeps the authenticated navigation visible while page data loads, gives catalog and initial page failures a retry, and offers Oracle and email sign-in. Verify those claims in the supplied source and browser. Include sign-in and sign-out for an Oracle user awaiting a role.

Use a copy of the app, a disposable PostgreSQL instance for both DATABASE_URL and TEST_DATABASE_URL, test-only authentication, and simulated Oracle. The QA browser server has fixture accounts for Admin, Project Manager, Foreman, Store Manager, Cost Controller, Master Data Admin, and Awaiting Access. Read the harness for the names. Use its fixture sign-in and the provided test commands. Keep app source read-only and run no live Oracle or Clerk actions. If a browser or database is unavailable, report the exact blocker and continue the source review.

Check Dashboard and project search, Master Data and rate cards, Planning and existing-worker assignment, Day/Week/Custom entries, draft resumption, manager and controller approvals, Setup, Users & Roles, Reports, and ERP Integration. Check authorization from both the UI and API. Confirm crew planning stays separate from actual hours, approval queues only eligible costs, fully returned material stays visible, and ambiguous sends cannot be blindly repeated. A staged Oracle receipt and a verified imported expenditure item are different results.

Run the provided frontend, backend, and Playwright suites if feasible. Reproduce the loading case by holding /api/master after Oracle sign-in and navigating between Master Data, Planning, and Labor Entry. Report the root cause of each verified problem with severity, role, exact steps, observed versus expected behavior, and the smallest fix. Separate live-tenant gaps, mocked tests, and code-only conclusions. If time allows, measure time to usable content and identify which request takes it. Leave performance changes for a separate pass after correctness review.
```

## Gemini 4 Neon

```text
Independently evaluate the attached CostBridge application from the browser as a construction manager, field user, and Oracle project cost user, with a developer’s check of what the UI actually does. CostBridge uses React, FastAPI and PostgreSQL. It takes labor, equipment and material entries from Planning and capture through approvals to Oracle Fusion PPM.

Verify the ZIP includes readable current source. Open frontend/src/App.js, frontend/src/components/Layout.jsx, frontend/src/components/auth/OracleSignIn.jsx, frontend/e2e/startup.spec.js and frontend/e2e/layout.spec.js. Follow the screenshots and test harness rather than assuming the described changes work. Use only the fixture accounts and simulated Oracle in scripts/qa_browser_server.py with disposable PostgreSQL. Keep the application source read-only. Do not make live API calls or use any customer or demo Oracle credentials. Mark unexecuted checks clearly.

Check the redesigned sign-in on a desktop and phone. Can you read every label, use the keyboard, recognize a failed sign-in, and switch to email sign-in? Confirm sign-in and slow module transitions show progress, and that the navigation remains usable while Master Data or Oracle data is delayed. Try a failed catalog request and Retry. Include roles that can reach only part of the menu.

Walk through the main modules. Check Dashboard filters and Reports, Master Data and rates, Planning with an existing worker assigned to a project, the three entry types with a published plan, Day/Week/Custom entry, draft resumption, approvals, and ERP Integration. Exercise Settings and Users & Roles using the fixture Admin. Check that a Cost Controller can follow one cost from approval to a simulated staged receipt, then verify its separate imported reference. Try an invalid worker, missing equipment routing, or a full material return to see whether the UI tells the user what to do.

Give a concise list of what you actually executed, the most important usability and functional findings with reproducible steps and file or test evidence, and the changes you would make first. If you can measure loading, compare cold and warm navigation and name the slow requests. Explain the limits of timings from a local simulated Oracle. If you cannot run the browser, state what you could inspect and which files or screenshots would resolve the gap.
```

## Claude Sonnet 5.5 part 1 — Sign-in and navigation

```text
Review just sign-in, role access, and module navigation in the attached CostBridge React/FastAPI app. A signed-in construction user should keep the header and menu when destination data loads. Oracle sign-in retains two demo autofill buttons and an alternate email/Clerk option.

Start with frontend/src/App.js, frontend/src/context/AppContext.jsx, frontend/src/components/LoadingState.jsx, frontend/src/components/auth/OracleSignIn.jsx, and frontend/e2e/startup.spec.js. Confirm source files are readable. Keep them read-only. Where the disposable QA server and browser are usable, run up to two cases from startup.spec.js. Prioritize holding /api/master while switching from Labor Entry to Master Data and Planning, and recovering from a failed catalog request. Note what happens for pending-role Oracle users, for keyboard navigation, and when the email option is opening. Verify any extra behavior through source only if time is short.

Use disposable PostgreSQL and fixture logins with simulated Oracle. Skip live Oracle and Clerk. If setup stalls, trace the source and mark the browser outcomes unverified. Give one short report with evidence for each case, one reproducible defect or remaining gap, and the smallest change that would help.
```

## Claude Sonnet 5.5 part 2 — Planning and field entry

```text
Review one planning-to-capture path in the attached CostBridge React/FastAPI app. CostBridge schedules resources and lets crews record actual labor hours, equipment hours, and material quantities by work date.

Start with frontend/e2e/weekly-planning.spec.js, frontend/e2e/staffing.spec.js and frontend/e2e/cost-workflows.spec.js. Read only the relevant Planning, staffing, entry, and My Work code. Trace a project manager choosing an existing Oracle worker, verifying the project team assignment, publishing a crew plan, then a foreman loading it into Labor Entry. Check whether local plan scheduling and verified Oracle project membership stay distinct. Check date-specific worker eligibility and one Day/Week/Custom or reopened draft case. Briefly scan equipment and material entry for differences that affect operators, including missing routing and a returned quantity.

Run at most two focused browser cases if the QA harness is ready. Use fixture roles, disposable PostgreSQL, and simulated Oracle. Keep source read-only and skip live calls. Report the highest-impact verified problem with steps and source or test evidence, one first-time user improvement, and any case you could only trace.
```

## Claude Sonnet 5.5 part 3 — Approvals and Oracle delivery

```text
Review the approval-to-Oracle delivery path in the attached CostBridge React/FastAPI app. Final approval makes eligible cost lines ready to send. A manual or scheduled push sends one line to Oracle Fusion Unprocessed Project Costs. Oracle Import Costs creates the final expenditure item separately.

Start with frontend/e2e/functional-refinement.spec.js, backend/tests/test_send_ownership.py, backend/tests/test_scheduled_delivery.py and backend/tests/test_cost_delivery_api.py. Open backend/server.py, backend/erp.py, backend/delivery_jobs.py or frontend/src/pages/ErpSync.jsx only as needed. Pick one approved labor cost. Trace role checks, work date and amount, concurrent claims, a response lost after dispatch, and how Check Oracle proves or fails to prove receipt and import. Check whether the UI makes the CostBridge reference, staging receipt, and final expenditure item easy to compare. If time allows, check one rejected or fully returned line.

Use test authentication, simulated Oracle, and disposable PostgreSQL. Keep source read-only and skip live Oracle or scheduled runs. Run at most two relevant cases. Report the observed outcome and test or line evidence, the highest-impact confirmed risk and smallest fix, and what still requires a real Oracle tenant.
```
