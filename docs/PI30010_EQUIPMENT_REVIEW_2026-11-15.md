# PI30010 equipment entry investigation — 15 November 2026

## Verified root cause

PI30010 **Mobile App for E-learning** is present in CostBridge and Oracle. A fresh,
authenticated Oracle GET returned project ID **300000219777478**, status **Active**,
Business Unit **US1 Business Unit**, and dates **2021-01-01 to 2027-06-30**.
Task **3.2 — System Certification** is a chargeable lowest-level task with the same
valid date window. The screenshot's work date, **2026-11-15**, is valid.

The project has not failed synchronization. CostBridge's saved US1 configuration
contains a **labor** route (`Timecard / Straight Time`), while its equipment
routes and resource mappings are empty. Project visibility and the configuration
for creating nonlabor costs are separate requirements. Oracle's cost interface
requires a real nonlabor resource and owning organization for a nonlabor cost.
[Oracle cost resource fields](https://docs.oracle.com/en/cloud/saas/project-management/26d/fapap/op-unprocessedprojectcosts-get.html).

The local equipment master contains five sample construction machines: EXC-014,
LDR-009, CRN-022, DMP-031 and GEN-007. None is assigned to PI30010. There is no
published equipment crew plan covering PI30010 / 3.2 / 2026-11-15. Existing crew
names alone do not establish equipment assignments or a published plan.

The earlier entry logic treated missing Oracle posting configuration as a reason
to remove all equipment choices and disable all capture. Its generic messages
also made a valid, available project appear unusable without identifying the
Business Unit or the actual missing resource assignment. That coupling was too
restrictive for recording genuine field equipment drafts.

## Corrections implemented

- Entry status separately displays the fetched project name/status/dates,
  Business Unit, selected task validity, and Oracle posting setup.
- Genuine active equipment assigned to the selected project or its published
  plan can be saved as a **draft** while Oracle equipment setup is pending.
  Assignment and task validity are still checked live/on save. An asset assigned
  to another project, inactive/disposed equipment and unassigned sample machines
  are excluded. An explicit approved mapping can resolve a legacy local identity.
- Submission requires the equipment route and a verified mapping for each
  selected resource. Both the UI and API enforce this requirement. The existing
  push preflight, reconciliation and duplicate-prevention checks remain enforced.
  Saving a draft creates no Oracle queue cost line.
- **Configure equipment for this Business Unit** opens ERP Integration with the
  selected project, cost type and Business Unit preselected. Saved route values
  load for that scope; no route or Oracle resource name is invented.
- **Register / assign actual equipment** opens the equipment master with the
  project context. **New** preselects Current Project; equipment identity, class
  and other required fields are supplied by the administrator. Sample records
  are now labeled **Sample**, rather than appearing as ordinary local assets.
- Crews and **Load from plan** still require an actual published plan matching
  project, task, resource type and work date. Manual capture can leave crew blank.

## Live verification boundaries

The authenticated API investigation used **ramya.dm**, following the user's earlier
authorization to use that account after Curtis's credentials changed. It confirms
the project/task data above and the saved CostBridge configuration. It does not
claim to verify every privilege of Curtis's current browser session.

A read-only `projectCosts` query for PI30010 with a nonlabor resource ID returned
HTTP 200 and no visible records under Ramya. That is not evidence that all Oracle
equipment/setup is globally absent, and historical costs would not by themselves
prove that a route is currently enabled. No supported live nonlabor master catalog
has been established for this account. Actual Oracle source/document/entry,
resource/organization and compatible expenditure metadata must come from the
tenant's authorized setup owner. A project name cannot determine physical asset
identity or its cost route.

No Oracle equipment, project configuration, financial transaction, retry or ESS
job was created or changed by this investigation. Live requests were GETs;
reference refreshes update CostBridge's project/task metadata. The initial audit
observed 22 staged lines and 10 existing errors; concurrent user activity is
independent of the isolated tests.

## Validation

- Frontend: **43 tests passed in 10 suites**, including project availability,
  scoped correction links, role restrictions, and loading a saved Business Unit
  route without using arbitrary URL values over the selected project's identity.
- Backend: **35 focused entry/assignment/nonlabor checks passed** in 12m08s in a
  disposable PostgreSQL schema. They cover actual equipment assignments, sample exclusion, draft
  capture, submission rejection without mappings, no queued cost for drafts, and
  existing configured equipment/material push paths.
- Browser: **both focused Chromium workflows passed** in 3.8 minutes. The isolated
  real API/PostgreSQL with mocked Oracle verifies draft-only
  behavior, API bypass rejection, the exact setup scope, equipment master project
  prefilling, and the configured equipment push workflow. The resulting draft
  screen was also visually inspected. No live Oracle costs are submitted by these tests.
- The optimized production build compiled successfully and points to the normal
  API on localhost:8001. The backend was restarted after confirming zero active
  pushes/batches. A fresh application login and project-context GET returned HTTP
  200 with PI30010/task 3.2 available, US1 equipment route/mapping missing, and no
  fabricated equipment choices. The disposable browser schema was removed; live
  queue counts remained 22 staged and 10 existing errors during the final check.

## What remains for this project

After refreshing the application, PI30010 and task 3.2 should show as available.
To capture equipment, register the **actual equipment used by the project** and
assign it to PI30010, or publish its real crew plan. Configure its effective rate
in Rate Cards. Drafts can then be recorded while the authorized owner completes
the US1 equipment route and resource mapping. Submit after refreshing the setup.

The project is already correctly synchronized. Its equipment picker will remain
empty until genuine equipment is registered/assigned or explicitly mapped; no
excavator, truck, Oracle organization or source is fabricated to enable the button.
