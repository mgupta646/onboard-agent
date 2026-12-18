# onboard-agent

**AI-assisted customer data onboarding for forward deployed engineering.** Point it at a new customer's messy exports (CRM CSVs, ERP spreadsheets, billing API dumps, foreign-language files) and it proposes a mapping into your product's canonical schema, proves each mapping against the real data, routes anything uncertain to a human, and then runs a governed pipeline with entity resolution, quarantine, lineage and schema-drift protection.

[![ci](https://github.com/mgupta646/onboard-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/mgupta646/onboard-agent/actions/workflows/ci.yml)
![python](https://img.shields.io/badge/python-3.10%2B-blue)
![license](https://img.shields.io/badge/license-MIT-green)

> The first weeks of almost every enterprise deployment go to the same job: figuring out what the customer's columns mean and getting their data into the product without breaking anything. This project turns that job into a repeatable, reviewable, measurable workflow.

![Architecture](docs/img/architecture.svg)

## What it does

| Stage | What happens | Why it matters at a customer |
|---|---|---|
| **Load** | Reads CSV, TSV, XLSX, JSON (nested envelopes), JSONL. Skips report title rows and "Total" footers, sniffs delimiters. | Real exports are never clean tables. |
| **Profile** | Infers semantic type per column (email, phone, date + exact format, epoch, money, country, currency, enum, id), null and unique rates. | Evidence for the mapper, and for the customer conversation. |
| **Propose** | Heuristic matcher (synonyms x type compatibility, optimal assignment) plus an optional LLM that reasons over profiles and candidates. | Works offline and air-gapped; gets much better with an LLM on hard files. |
| **Verify** | Every proposed mapping is *executed* against the real column values. Failures go back to the model with concrete errors for bounded self-repair. | The model can't approve its own work. |
| **Govern** | Low confidence, LLM vs heuristic disagreement, dry-run failures and currency mismatches go to a review queue (web UI + CLI). Specs are versioned YAML with `approved_by`. | Nothing reaches production without a human signature. |
| **Run** | Transform, validate, quarantine bad rows with reasons, resolve duplicate companies across systems into golden records, remap foreign keys, write lineage. | Bad data is visible and fixable, never silently dropped. |
| **Monitor** | Each run fingerprints source columns against the approved spec. A renamed column blocks the load and suggests the rename. | Customers change exports without telling you. |
| **Evaluate** | Golden mappings and ground-truth entities; a CI gate fails the build on any regression or any silent error. | You can prove quality to the customer and to your team. |

## Quickstart

```bash
git clone https://github.com/mgupta646/onboard-agent && cd onboard-agent
pip install -e ".[dev]"
make demo          # end-to-end on a sample customer, offline, no API key needed
make test          # 41 tests
make eval          # eval suite + regression gate
make serve         # review UI at http://localhost:8000
```

Demo output (offline mode):

```text
== 1. propose mapping for acme_corp (provider=offline)
   acme_corp.v1.yaml: 4 field(s) flagged for review
   - erp_customers.xlsx:account_id
   - erp_customers.xlsx:annual_revenue_usd
   - crm_contacts.csv:first_name
   - crm_contacts.csv:last_name
== 2. reviewer approves (demo accepts flagged fields; in real life a human checks REVIEW.md)
== 3. run pipeline
   status=succeeded golden_accounts=58 merged=35 orphans=7
   crm_accounts.csv         in=48   loaded=45   quarantined=3
   erp_customers.xlsx       in=48   loaded=48   quarantined=0
   crm_contacts.csv         in=102  loaded=101  quarantined=1
   erp_invoices.xlsx        in=220  loaded=218  quarantined=2
== 4. next month's export arrives: drift check
   crm_accounts.csv: blocking missing=['Phone #'] new=['Main Phone', 'Owner'] renames={'Phone #': 'Main Phone'}
   run on new export without fixing the spec: status=blocked_by_drift (blocked instead of loading bad data)
```

Use an LLM:

```bash
export ANTHROPIC_API_KEY=...            # or OPENAI_API_KEY
onboard propose data/customers/globex_gmbh --provider anthropic
make eval PROVIDER=anthropic
```

Set `ANTHROPIC_BASE_URL` / `OPENAI_BASE_URL` to route through a customer-approved gateway (Azure OpenAI, a Bedrock proxy, vLLM). There is no vendor SDK dependency; providers are plain HTTPS with retries and token/cost accounting.

## Review UI

![Review UI](docs/img/review-ui.png)

Every row shows the proposed source column, the transform chain with arguments, a calibrated confidence, the dry-run pass rate on real values, and a plain-English rationale. Approval is blocked while anything is flagged.

## How the agent works

```mermaid
sequenceDiagram
    autonumber
    participant FDE as FDE / CLI / UI
    participant P as Profiler
    participant H as Heuristic matcher
    participant L as LLM
    participant V as Dry-run verifier
    participant R as Review queue
    FDE->>P: raw export + customer.yaml
    P->>P: infer types, formats, mask PII
    P->>H: column profiles
    H-->>L: profiles (masked) + candidate matches + transform registry
    L-->>V: JSON mapping proposal
    V->>V: reject invented columns / transforms
    V->>V: execute chains on real values
    alt any field below 95% success
        V->>L: failed fields + concrete errors (max 2 rounds)
        L-->>V: corrected mappings
    end
    V->>R: merge with heuristic, flag disagreements and low confidence
    R->>FDE: REVIEW.md + web UI
    FDE->>R: override / approve (new spec version)
```

## Safety model

| Risk | Control |
|---|---|
| Customer PII sent to a model | Samples are masked before prompting (`a***@hooli.io`, `(219) 999-9942`). Tested. Offline mode sends nothing. |
| Model invents a column or a function | Columns are checked against the file; transforms must come from a 16-function registry. No `eval`, ever. Tested. |
| Plausible but wrong mapping | Dry run on real values, LLM vs heuristic cross-check, currency mismatch guard, human approval gate. |
| Wrong mapping reaches production unnoticed | **Silent error rate** is a first-class eval metric with a hard floor of 0 in CI. |
| Bad rows | Quarantined with reasons (`duplicate primary key`, `orphan foreign key`, `invalid email`, ...), never dropped. |
| Customer changes their export | Fingerprint drift detection blocks the run and suggests renames. |
| LLM outage | Automatic fallback to the heuristic mapper; the run never depends on model uptime. |
| "Why did these two accounts merge?" | Every merge is logged with its score and which signals fired (name, domain, phone). |

## Evaluation

Two sample customers ship with hand-labelled golden mappings, golden enum value maps, and ground-truth company identities:

* **acme_corp**: US manufacturer. Salesforce CSV with title rows, footers and seven phone formats; legacy ERP XLSX with revenue in thousands and `dd.mm.yyyy` dates; contacts with "Last, First" names; invoices with status codes `P/U/OD/V`; planted duplicates, orphans and impossible dates.
* **globex_gmbh**: German distributor. Nested billing JSON with epoch timestamps, semicolon CSV with `1.234,56` amounts and German headers and status words (`bezahlt`, `offen`, `überfällig`, `storniert`).

Offline baseline (heuristic only, no LLM), produced by `make eval`:

| Customer | Mapping accuracy | Wrong | Caught by review | Silent errors | Entity resolution P / R | Load rate |
|---|---|---|---|---|---|---|
| acme_corp | 100.0% | 0 | 0 | **0** | 100% / 100% | 98.6% |
| globex_gmbh | 77.3% | 5 | 5 | **0** | 100% / 100% | 100% |

The baseline cannot read German, so it misses `Kundennr`, swaps the invoice and due dates, and cannot map `bezahlt -> paid`. It flags all five, so a reviewer catches them instead of production. This is the gap the LLM path closes; run `make eval PROVIDER=anthropic` to measure it with your key. The LLM path itself (hallucination rejection, self-repair, PII masking, outage fallback, disagreement routing) is covered by deterministic tests with a scripted provider.

## Spec lifecycle

```mermaid
stateDiagram-v2
    [*] --> Draft: propose (vN)
    Draft --> Draft: override field (vN+1, proposed_by=human)
    Draft --> Approved: approve (blocked while fields need review)
    Approved --> Running: run
    Running --> Succeeded
    Running --> BlockedByDrift: export changed
    BlockedByDrift --> Draft: fix mapping (new version)
    Succeeded --> Running: next scheduled export
```

## Warehouse model

```mermaid
erDiagram
    ACCOUNTS ||--o{ ACCOUNT_XREF : "golden_id"
    ACCOUNTS ||--o{ CONTACTS : "golden_account_id"
    ACCOUNTS ||--o{ INVOICES : "golden_account_id"
    RUNS ||--o{ LINEAGE : run_id
    RUNS ||--o{ QUARANTINE : run_id
    RUNS ||--o{ MATCH_LOG : run_id
    ACCOUNTS {
        string golden_id PK
        string name
        string domain
        string phone
        string country
        real annual_revenue_usd
        json member_keys
    }
    ACCOUNT_XREF {
        string source_key PK
        string golden_id
        string system
    }
    INVOICES {
        string invoice_key PK
        real amount
        string currency
        date issued_on
        string status
    }
    LINEAGE {
        string target_field
        string file
        string source_column
        json transforms
        int spec_version
        string proposed_by
    }
    QUARANTINE {
        string file
        int row_number
        json reasons
        json raw
    }
```

## Onboarding a new customer

```bash
mkdir -p data/customers/newco/raw && cp ~/Downloads/*.csv data/customers/newco/raw/
cat > data/customers/newco/customer.yaml <<'EOF'
customer: newco
default_country: US
context: Freight broker. Accounts in HubSpot (system hubspot), invoices in QuickBooks (system qbo).
system_priority: [hubspot, qbo]
sources:
  - {file: companies.csv, entity: account, system: hubspot}
  - {file: invoices.xlsx, entity: invoice, system: qbo}
EOF
onboard propose data/customers/newco --provider anthropic
onboard review  data/customers/newco
onboard set     data/customers/newco --file invoices.xlsx --target status --source "Txn Status" \
                --transforms '[{"name":"map_values","args":{"mapping":{"Paid":"paid","Open":"open"}}}]'
onboard approve data/customers/newco --reviewer you
onboard run     data/customers/newco
```

See [docs/deployment.md](docs/deployment.md) for running inside a customer VPC, and [docs/fde-playbook.md](docs/fde-playbook.md) for the onboarding process this tool supports.

## Repository layout

```text
onboard_agent/
  canonical.py   target schema: entities, semantic types, synonyms
  sources.py     robust loaders for CSV/XLSX/JSON/JSONL
  profiler.py    type inference, date-format detection, PII masking
  heuristics.py  deterministic matcher + transform suggestions
  llm/           provider abstraction (Anthropic, OpenAI, scripted), retries, cost tracking
  mapper.py      agent loop: propose, verify, repair, merge, flag
  transforms.py  sandboxed transform registry
  spec.py        versioned, reviewable mapping specs
  drift.py       schema drift detection
  resolve.py     blocking + scoring entity resolution, survivorship
  pipeline.py    governed run: quarantine, golden records, lineage
  report.py      review sheet and data quality report
  api.py, ui.html  FastAPI service and review UI
evals/           eval harness, committed baseline, CI gate
data/            synthetic customers, generator, golden labels
tests/           41 tests, no network
```

## Roadmap

* Postgres / Snowflake / BigQuery writers behind the same interface as SQLite
* Embedding-based column matching for very wide tables
* Active learning: reviewer overrides become new synonyms per customer vertical
* Row-level PII classification and column-level access tags carried into the warehouse

## License

MIT
