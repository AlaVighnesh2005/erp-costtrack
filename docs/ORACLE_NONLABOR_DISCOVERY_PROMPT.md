# Prompt for the Gemini browser agent

## Current account: ramya.dm

The user confirmed that another team changed Curtis.Feitty's credentials and explicitly authorized proceeding with **ramya.dm**. Use ramya.dm for this investigation; its password will be provided separately. Do not retry the obsolete Curtis credentials. Fresh verification confirmed Ramya's Oracle REST access, CostBridge sign-in and connection test (HTTP 200). Its existing CostBridge role is Admin; no role was changed during the switch.

The default private backend integration account has been switched to ramya.dm. The latest staging and imported-cost lookups returned no visible match for CB-EQP-00005-1 under this account. That is an account-scoped result, not proof of global absence or permission to create a duplicate. The failed CostBridge line remains at one recorded attempt. The Oracle resource catalog does not advertise the guessed nonlaborResourcesLOV/projectTransactionSources services; inspect the setup UI for authoritative names and organization mappings.

## Corrections from the verified audit on 14 November 2026

The previous Gemini report did not access the setup UI. Its claims that no nonlabor resource or source exists were not established by the HTTP 404 lookup responses. Treat both as **NOT VERIFIED**, not NONE. Do not create replacement setup from those claims. If the browser agent cannot access Oracle, explicitly report the UI objectives as unverified; do not change Chrome remote-debugging flags or claim they were resolved through unsupported endpoint probes.

The fresh read-only audit found:

- The supplied Curtis.Feitty credentials received HTTP 401 from Oracle REST. The ramya.dm account authenticated successfully and could see project SFI20001. Do not bypass account permissions or change either user's roles.
- Under ramya.dm, `itemCosts` returned cost records, including CM50002/CM50003 processor items. Those are not physical matches for the local construction materials, and must not be mapped to cement/rebar merely to produce a successful POST.
- The five exact local material codes below returned no matches in ramya.dm's visible inventory catalog. This establishes visibility for that account, not global absence across the tenant.
- `11 00 00 Equipment` has UOM **Currency** and classes **Burden Transaction, Inventory, Overtime, Miscellaneous Transaction, Straight Time**. The response did not include Usage.
- `NEB-Material` has UOM **Currency** and classes **Overtime, Straight Time, Supplier Invoices**. The response did not include Inventory. Do not choose it for an Inventory route without verifying a compatible tenant configuration. Do not change captured equipment hours or material quantities to currency amounts to bypass validation.
- The equipment staging lookup still timed out; no imported match was visible. The original equipment POST remains unconfirmed. The earlier observed attempt count of one is not a permanent lock.

The task below still requires actual UI verification of the enabled source/document entries, corresponding resources, compatible expenditure classes and UOM. Leave unverified values null.

## Investigation task

Inspect the Oracle Fusion demo instance at https://fa-eubg-test-saasfademo1.ds-fa.oraclepdemos.com using the ramya.dm login whose password I will supply separately. This is a read-only investigation for CostBridge integration. Do not create/update/delete master data, costs, documents, transactions or scheduled jobs. Do not run Import Costs. Never include passwords, cookies or tokens in your output.

CostBridge's labor POST works in Project Management → Costs → Manage Unprocessed Costs. The failed equipment reference is **CB-EQP-00005-1**, expenditure batch **CB_BATCH_CB-EQP-00005-1**, Project **SFI20001 / FIT3000**, Task **217 / Project Close and Debrief**, Business Unit **Supremo US Business Unit**. It contains local asset **DMP-031 / Dump Truck 25T**, **6 hours**, **USD 510**. The original source date is 2026-11-13; this demo task explicitly maps its Oracle expenditure date to **2019-03-30**. The original POST timed out, and the staging REST collection also times out. Its outcome is UNKNOWN; do not resend it.

1. Search Manage Unprocessed Costs by the original reference/batch, and Manage Project Costs if needed. Report whether this exact reference exists, its Unprocessed Transaction Reference / Expenditure Item ID, status, resource, quantity, amount, dates, and any validation errors. Do not infer that a timeout means rejection.
2. In Setup and Maintenance, find **Manage Project Transaction Sources** (or the matching task via setup search). Identify an enabled third-party source/document/document entry suitable for **Equipment Usage** and another for **Inventory / Material costs**. Record exact case-sensitive names and IDs where shown, expenditure type class (Usage/Inventory), active dates, import raw-cost settings and Business Unit applicability. The old CostBridge code incorrectly forced equipment/material into External Time Entry System → Timecard → Straight Time. A labor entry requiring a person is not a valid substitute.
3. Find **Manage Nonlabor Resources** and check whether DMP-031 or Dump Truck 25T has a genuine corresponding Oracle resource. Return the resource's exact name/ID, owning Nonlabor Resource Organization, applicable expenditure type and active dates. If no matching resource exists, explicitly report NONE. Do not map it to a different asset merely to make a POST work. If useful, list a few actual equipment resources for a separate future test.
4. Inspect valid material inventory items assigned to the appropriate inventory organization. CostBridge's current local sample codes are CEM-OPC53, REBAR-GR60-25MM, RMC-M30, PIPE-CS-6IN and CBL-4C-95. For exact genuine matches, return Oracle Item Number/ID, inventory organization code/name, primary UOM, project expenditure organization eligibility and effective dates. If absent, report NONE. The itemCosts REST API currently returns no rows for this login; itemsV2 does return catalog items. Do not treat a catalog item as a verified physical match or invent a cost/unit conversion.
5. Verify the actual expenditure types/classes for the two nonlabor routes. The old defaults were '11 00 00 Equipment' and 'NEB-Material'; validate their compatibility with the selected document entry and date rather than assuming their names prove compatibility.

Return a short findings table, exact navigation breadcrumbs and screenshots if possible, plus this JSON populated ONLY with verified values:

```json
{
  "existing_equipment_result": {"reference":"CB-EQP-00005-1","found":null,"oracle_id":null,"status":null,"errors":[]},
  "routes": [
    {"business_unit_name":"Supremo US Business Unit","type":"equipment","transaction_source":null,"document":null,"document_entry":null,"expenditure_type":null,"expenditure_org":null},
    {"business_unit_name":"Supremo US Business Unit","type":"material","transaction_source":null,"document":null,"document_entry":null,"expenditure_type":null,"expenditure_org":null}
  ],
  "resources": [
    {"business_unit_name":"Supremo US Business Unit","type":"equipment","local_number":"DMP-031","oracle_resource":null,"organization":null}
  ],
  "material_matches": [],
  "missing_setup_or_permissions": []
}
```

Leave unverified values null and explain the reason. Do not change Oracle configuration or submit test transactions during this investigation.
