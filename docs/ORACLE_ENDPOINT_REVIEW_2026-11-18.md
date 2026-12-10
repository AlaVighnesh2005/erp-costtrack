# Oracle employee's endpoint list: CostBridge assessment

Reviewed on 18 November 2026 against Oracle's published REST documentation and the current application. This is a documentation/source assessment, not a successful call to the customer's Oracle tenant. The screenshot is useful integration input; its module names do not by themselves define a change to CostBridge's approved workflow.

## What the six endpoints mean

| Suggested endpoint | Verified purpose and current fit | Decision |
| --- | --- | --- |
| `GET /fscmRestApi/resources/11.13.18.05/projects/{ProjectId}/child/Tasks` | Project-dependent task choices. Already used by CostBridge. `{ProjectId}` is Oracle's internal project identifier, not the displayed project number. CostBridge also checks positive chargeability, lowest-level status and date validity. | Retain the existing scoped integration. It does not discover actual equipment or create a crew plan. |
| `POST /fscmRestApi/resources/11.13.18.05/unprocessedProjectCosts` | Creates an incoming project-cost transaction. Already used after CostBridge approval and explicit Push. Oracle's processing is a separate milestone. Appropriate equipment/material routes and resource identities are still required. | Retain the existing sending path, stable references and duplicate checks. The screenshot does not justify sending again automatically at approval. |
| `GET /hcmRestApi/resources/11.13.18.05/timeRecords` | The documented collection provides read operations for time records. The screenshot's description of transferring approved records is incomplete for a write implementation. Oracle documents `POST /hcmRestApi/resources/11.13.18.05/timeRecordEventRequests` for creating time entries. | Treat OTL (Oracle Time and Labor) as a separate proposed integration. Its time profiles, attributes, submission/approval processing and status handling require a deliberate design. Do not assume POST to `timeRecords` is supported. |
| `GET /hcmRestApi/resources/11.13.18.05/workers` | Worker identities and related HCM information. Already used to resolve a project's actual PPM team members to employee numbers. A worker-directory entry alone does not prove a valid project assignment for a work date. | Retain project-team and worker checks together; do not offer the entire directory for every project. |
| `/payrollRestApi/.../payrollElements` | This screenshot contains a placeholder, not an executable, verified full URL. Oracle's public HCM documentation includes `GET /hcmRestApi/resources/11.13.18.05/payrollElementDefinitionsLOV` for element-definition lookup and separate element-entry resources. | Obtain the exact proposed tenant API and business use before implementation. Reading a payroll definition does not pay a bonus or establish an employee's eligibility. Current CostBridge bonus costing is not payroll submission. |
| `GET /fscmRestApi/resources/11.13.18.05/contracts` | Documented contract lookup. Potentially useful for a separately defined project/customer-contract relationship. This does not establish that every returned contract is an appropriate sponsored-project award or that every crew requires one. | Consider only when project-specific contract selection is a business requirement. Preserve the current controlled award/funding mapping; do not replace it with an unfiltered contract dropdown. |

## Why adding OTL automatically could duplicate costs

Example: CostBridge records eight hours. Its current direct PPM path creates a project-cost interface transaction. If a new feature also sends the same eight hours to OTL, and Oracle later transfers those approved timecards to Project Costing, the same work could arrive through two sources.

That is a design risk inferred from the two documented processing routes, not a claim that the demo currently has such a duplicate. Before implementing OTL, define which system owns approval and which route creates the project's actual cost. Sending both is not a harmless additional sync.

## Useful additions for the existing workflow

- Read-only result checking through `projectCosts` and `unprocessedProjectCosts`: determine whether an existing original reference was imported, remains received, needs correction or cannot be confirmed. No new financial transaction is sent by this action.
- `POST /fscmRestApi/projectCosts/11.13.18.05/projectCostValidations/validateProjectCost`: a possible future pre-submit validation service. Its payload differs from the cost-creation resource and its behavior, permissions, quantity handling and latency must be checked in the target tenant. This change does not enable that service automatically or use `ValidationScope: SKIP`.
- Automatic Import Costs job submission remains a separate proposal. The current implementation can check results after an Oracle user or a configured Oracle schedule processes the costs; checking does not start the job.

## Primary references

- [Oracle: project task lookup](https://docs.oracle.com/en/cloud/saas/project-management/26d/fapap/op-projects-projectid-child-tasks-get.html)
- [Oracle: create an unprocessed project cost](https://docs.oracle.com/en/cloud/saas/project-management/26d/fapap/op-unprocessedprojectcosts-post.html)
- [Oracle: time-record operations](https://docs.oracle.com/en/cloud/saas/human-resources/farws/api-time-records.html)
- [Oracle: create time entries using event requests](https://docs.oracle.com/en/cloud/saas/human-resources/farws/Creating_Time_Entries.html)
- [Oracle: workers](https://docs.oracle.com/en/cloud/saas/human-resources/farws/api-workers.html)
- [Oracle: payroll element definitions](https://docs.oracle.com/en/cloud/saas/human-resources/farws/op-payrollelementdefinitionslov-get.html)
- [Oracle: contracts](https://docs.oracle.com/en/cloud/saas/sales/faaps/op-contracts-get.html)
- [Oracle: Time and Labor with Project Costing](https://docs.oracle.com/en/cloud/saas/project-management/25c/oapfm/how-time-and-labor-works-with-project-costing.html)
- [Oracle: final Project Costs operations](https://docs.oracle.com/en/cloud/saas/project-management/26d/fapap/api-project-costs.html)
- [Oracle: validate project costs](https://docs.oracle.com/en/cloud/saas/project-management/26d/fapap/op-fscmrestapi-projectcosts-11.13.18.05-projectcostvalidations-validateprojectcost-post.html)
