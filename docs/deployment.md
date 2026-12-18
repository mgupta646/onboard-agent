# Deploying onboard-agent at a customer

This is the runbook for installing onboard-agent inside a customer's environment. It assumes the common enterprise constraints: data cannot leave their network, outbound internet is restricted, and security review happens before anything runs.

## Deployment topology

```mermaid
flowchart LR
    subgraph Customer VPC / on-prem
        direction LR
        S[(Export drop<br/>SFTP / S3 / share)] --> V[/data/customers volume/]
        V --> A[onboard-agent container<br/>read-only FS, non-root]
        A --> W[(Warehouse<br/>SQLite today, Postgres next)]
        A --> UI[Review UI :8000<br/>behind customer SSO proxy]
        A -. optional .-> G[LLM gateway<br/>Azure OpenAI / Bedrock / vLLM]
        SCH[Scheduler<br/>cron / Airflow] -->|POST /customers/x/run| A
    end
    G -. only masked profiles .-> M[(Model endpoint)]
```

## Modes

| Mode | `ONBOARD_PROVIDER` | Data sent outside the container | When to use |
|---|---|---|---|
| Air-gapped | `offline` | Nothing | Regulated customers, first install, security review not done yet |
| Customer gateway | `anthropic` or `openai` + `*_BASE_URL` | Column stats and **masked** samples only, to the customer's own gateway | Default for production |
| Direct API | `anthropic` or `openai` | Column stats and masked samples | Internal pilots, sandbox data |

Raw rows never go to a model in any mode. The pipeline (`run`) is fully deterministic and never calls an LLM.

## Install

```bash
cp .env.example .env               # choose provider, set keys or gateway URL
docker compose up -d --build
curl localhost:8000/health
```

The compose file mounts `./data/customers` from the host so customer data is never baked into the image, runs with a read-only root filesystem, and runs as a non-root user.

## Security review checklist

- [ ] Container runs as UID 10001 with a read-only root FS
- [ ] Only the customers volume is writable; specs and outputs stay on customer storage
- [ ] Outbound network: none (offline) or the gateway host only
- [ ] Secrets via `.env` or the platform secret store, never in specs or logs
- [ ] Review UI placed behind the customer's SSO reverse proxy (the app has no auth of its own by design)
- [ ] LLM prompts contain no raw PII (enforced by `test_llm_never_sees_raw_pii`)
- [ ] Every loaded row traceable to spec version and reviewer (`lineage`, `approved_by`)

## Operating it

| Task | Command |
|---|---|
| New export arrived | `POST /customers/{c}/run` from the scheduler; non-200 or `blocked_by_drift` pages the FDE |
| Drift blocked a run | `onboard drift ... --raw-dir new/`, then `onboard set` the renamed column, `approve`, rerun |
| Customer asks why a row is missing | `SELECT reasons, raw FROM quarantine WHERE run_id = ?` |
| Customer asks why two accounts merged | `SELECT * FROM match_log WHERE key_a = ? OR key_b = ?` |
| Upgrade the agent | Re-run `make eval` against the customer's golden set before rollout |

## Scaling notes

The current pipeline is single-process and handles hundreds of thousands of rows comfortably. For larger tenants: swap the SQLite writer for Postgres (same schema), stream files in chunks through `transform_rows`, and run entity resolution on blocked partitions in parallel. Proposal cost scales with columns, not rows, so LLM spend per onboarding stays in the cents range.
