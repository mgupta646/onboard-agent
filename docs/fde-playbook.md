# FDE onboarding playbook

How a forward deployed engineer uses onboard-agent to take a customer from "here are some exports" to trusted data in the product, with the customer's data owner signing off along the way.

```mermaid
gantt
    title Typical onboarding with onboard-agent
    dateFormat  YYYY-MM-DD
    axisFormat  %b %d
    section Discovery
    Kickoff, data request sent         :a1, 2026-01-05, 1d
    Exports received, profile run      :a2, after a1, 1d
    section Mapping
    Agent proposes spec                :b1, after a2, 1d
    Review call with data owner        :b2, after b1, 1d
    Overrides, approval                :b3, after b2, 1d
    section Go live
    First governed run + DQ report     :c1, after b3, 1d
    Fix-at-source loop on quarantine   :c2, after c1, 3d
    Scheduled runs + drift monitoring  :c3, after c2, 2d
```

## 1. Discovery call

Ask for, and write into `customer.yaml`:

* Which systems hold accounts, contacts, invoices (CRM, ERP, billing, spreadsheets) and which one is the source of truth when they disagree (`system_priority`)
* Default country for phone numbers, reporting currency, fiscal calendar quirks
* Known data problems ("our ERP revenue is in thousands", "status codes changed in 2024")
* Who signs off on mappings (the `--reviewer`)

## 2. Data request template

> Please send a full export (not a sample) of each system below, in whatever format your tool produces natively. Do not clean or reformat it: we want to see exactly what your system emits, including report headers. Include a few months of history for invoices.

Native, uncleaned exports matter: the same files will arrive every month, so the pipeline has to handle them as they are.

## 3. First proposal

```bash
onboard propose data/customers/<c> --provider anthropic
```

Read `specs/REVIEW.md` yourself before the customer sees it. Look at every **REVIEW** row and at:

* Ambiguous date order (`01/02/2026`): confirm with the customer, never guess
* Scaled money (`REV_K`, `(000s)`): confirm the unit
* Enum value maps: confirm every code, including rare ones
* Unmapped columns: often contain a field the customer cares about

## 4. Review call with the data owner

Share the review UI. Walk through flagged fields only; the confident ones are backed by a 100% dry run. Record decisions with `onboard set ... --reviewer <name>`, so every override is attributable.

## 5. First run and the DQ report

```bash
onboard approve data/customers/<c> --reviewer <data owner>
onboard run data/customers/<c>
```

Send `out/quality_report.md` to the customer. The quarantine reasons are a to-do list for their side ("12 contacts without email", "3 invoices reference deleted customers"). Fixing at the source beats patching in our pipeline.

## 6. Steady state

Schedule `POST /customers/<c>/run`. Alert on any status other than `succeeded`. When drift blocks a run, the suggested rename is usually right; confirm it, override, approve, rerun.

## What to measure and report back to your team

| Metric | Source | Good |
|---|---|---|
| Time from exports received to first approved spec | spec `created_at` vs `approved_at` | < 2 days |
| Fields needing human review | review queue size | trending down per customer vertical |
| Silent errors found after go-live | incidents | 0 |
| Load rate | DQ report | > 98% after the fix-at-source loop |
| Duplicate accounts merged | DQ report | explained to and accepted by the customer |
