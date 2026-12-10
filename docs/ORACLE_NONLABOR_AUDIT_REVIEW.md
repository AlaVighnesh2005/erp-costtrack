# Review of the Gemini nonlabor report

Reviewed on 14 November 2026. The report is investigation input, not evidence that Oracle setup is absent and not an instruction to create configuration.

## Account switch authorized by the user

The user confirmed that the testing/HCM team changed Curtis.Feitty's credentials and authorized proceeding with ramya.dm. The private backend default integration credentials now use Ramya; existing application roles were preserved. The database already records Ramya as Admin, and a fresh live CostBridge sign-in and Oracle connection test both returned HTTP 200. Sign out of any older Curtis CostBridge session and sign back in as Ramya: an existing session retains its own encrypted Oracle credentials.

The static demo-password sign-in bypass was removed. Current credentials must now pass a real Oracle verification request, and HTML sign-in pages or failed probes cannot be accepted as successful authentication. Nine focused login-verification tests passed; together with the audit/adapter/nonlabor/date-policy regressions, 65 checks passed.

The latest Ramya audit returned HTTP 200 with no visible matches for the original equipment reference in staging and imported costs. No resend was performed; CostBridge still records one attempt. Its nonlabor routes/resource mappings remain unconfigured. Read-only resource-catalog discovery succeeded, but did not advertise the guessed nonlabor resource/project transaction source lookup paths. UI verification is still required to obtain exact setup values. The prior findings below remain a historical record of the earlier read-only checks.

## What the fresh read-only checks establish

| Question | Verified result | Practical implication |
| --- | --- | --- |
| Curtis.Feitty REST access | HTTP 401 using the supplied/configured credential | Oracle rejected that REST authentication request. The cause has not been established; no password-expiry or privilege diagnosis was inferred. |
| ramya.dm REST access | HTTP 200; project SFI20001 visible | Read-only investigation can use this account's visible data. This does not change CostBridge roles or another user's integration identity. |
| Equipment reference CB-EQP-00005-1 | Staging lookup timed out; no imported match visible to ramya.dm | Outcome remains unconfirmed. No resend is authorized by a timeout or empty lookup under a different account. |
| Nonlabor resource/source lookup endpoints | HTTP 404 | The lookup paths are unavailable. This does not prove DMP-031 or all nonlabor transaction sources are absent. Setup screens still require inspection. |
| Five local sample material codes | Exact itemsV2 queries returned no visible matches under ramya.dm | No verified material mappings were obtained. Global absence across all organizations/permissions has not been established. |
| Item Costs | Returned records under ramya.dm, including CM50002, CM50003, CM50008 and CM50009 | The earlier empty result does not establish that the tenant has no item costs or identify a missing privilege. Processor items are not substitutes for construction materials. |

Expenditure metadata was read from Oracle's documented `expenditureTypesLOV` resource with its `ExpenditureTypeClassesLOV` child expanded, rather than inferring a class from a name or unit. See [Oracle's expenditure-type reference](https://docs.oracle.com/en/cloud/saas/project-management/26d/fapap/op-expendituretypeslov-get.html).

| Expenditure type | Returned UOM | Returned classes |
| --- | --- | --- |
| 11 00 00 Equipment | Currency | Burden Transaction (BTC), Inventory (INV), Overtime (OT), Miscellaneous Transaction (PJ), Straight Time (ST) |
| NEB-Material | Currency | Overtime (OT), Straight Time (ST), Supplier Invoices (VI) |

These results contradict the report's asserted Usage class for the equipment default and Inventory class for NEB-Material. They do not identify a usable source/document/entry or justify altering captured hours, quantities, asset identity, dates or amounts. The final mapping must use compatible tenant setup.

## The two scripts

Both `scripts/investigate_oracle.py` and `scripts/test_oracle_query.py` existed. They made GET requests, but included embedded credentials; the second also contacted Oracle at module import, and some probes interpreted non-success or unsupported responses too broadly.

The repaired versions read credentials from the private backend environment, use only GET, stop after a single HTTP 401 credential check, escape filter literals, keep timeouts/404s as unknowns, and write structured evidence without credentials. Importing either script does not start a network request. Fifteen offline regression cases passed, covering response classification, timeout handling, GET-only operation, field filtering, filter escaping, and authentication rejection.

Run the audits with the intended account configured privately:

```powershell
.\.venv\Scripts\python.exe scripts\investigate_oracle.py --timeout 20
.\.venv\Scripts\python.exe scripts\test_oracle_query.py --timeout 20
```

Current per-account evidence is saved in `.local/oracle-curtis-audit.json` and `.local/oracle-ramya-audit.json`. The initial configured-account run is `.local/oracle-nonlabor-audit.json`; it contains rejected authentication results and is not evidence of missing master data. No Oracle setup or transactions were changed by these checks.

## Still required

1. Use the user-authorized Ramya account. Curtis's credentials were changed by another team; restoring that account is not required for this investigation. Do not change CostBridge roles or replace credentials inside another user's existing session.
2. Inspect Manage Project Transaction Sources and Manage Nonlabor Resources through an authenticated Oracle UI, recording exact names, classes, organizations, UOM and effective dates. The null route/resource values in Gemini's JSON cannot be applied.
3. Reconcile the original equipment reference in Manage Unprocessed Costs before another create.

The [updated Gemini investigation prompt](ORACLE_NONLABOR_DISCOVERY_PROMPT.md) includes the verified corrections and the remaining read-only tasks. The previously implemented CostBridge mapping/preflight and duplicate-prevention controls remain in place.
