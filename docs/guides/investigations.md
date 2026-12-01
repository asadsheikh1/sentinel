# Investigations: the job queue and evidence collection

When an incident opens, SENTINEL queues an **investigation**. A separate
process, the **worker**, runs it. In Step 17, an investigation gathers
**evidence** and does no analysis yet. It reads the incident's context, queries
logs, metrics, traces and SENTINEL's own records, and saves what it finds as
numbered evidence items (`E-1`, `E-2`, …). Step 18 adds the analysis, which
reasons over this evidence and cites it by number.

```mermaid
flowchart LR
  I[incident opens] -->|same transaction| Q[(jobs: investigate, due in 90 s)]
  Q -->|NOTIFY, or poll every 5 s| W[worker claims it - SKIP LOCKED]
  W --> C[load context: entities, neighbours, signals, deployments, error groups, changes, checks]
  C --> P[collectors in parallel, 60 s each]
  P --> S[redact, cap at 64 KiB, flag instruction-like text]
  S --> E[(evidence E-1 … E-n)]
  E --> T[timeline: investigation_finished]
```

## The job queue

Jobs live in the `jobs` table ([ADR-0006](../adr/0006-postgres-job-queue.md)).
Postgres is the only moving part: there's no broker.

| Behaviour | How |
|---|---|
| Atomic with the incident | The job is inserted in the same transaction as the incident, so a rollback removes both |
| No double work | Workers claim with `SELECT … FOR UPDATE SKIP LOCKED`. Two workers never get the same job (tested with 6 workers and 40 jobs) |
| Fast pick-up | `enqueue` sends `NOTIFY sentinel_jobs`, and idle workers `LISTEN`. Polling every 5 s is the fallback |
| Crash recovery | A running job updates `heartbeat_at` every 10 s. If a job has no heartbeat for 120 s, the reaper puts it back in the queue (`last_error`: "worker stopped responding") |
| Retries | Failures retry with backoff (10 s, 20 s, 40 s … capped at 10 min) up to `max_attempts` (3 for investigations) |
| Dead letter | A job that runs out of attempts becomes `dead`, and keeps its last error. A handler can mark a job `failed` immediately when retrying can't help (for example, the incident was deleted) |
| Time limit | 15 min per job by default (`SENTINEL_WORKER_JOB_TIMEOUT_S`) |
| Retention | Finished jobs (succeeded, failed, dead) are deleted after 14 days |

Run the worker with `sentinel worker`. In compose, it runs as the `worker`
container, from the same image as the API. Its settings:

| Setting | Default | |
|---|---|---|
| `SENTINEL_INVESTIGATION_DELAY_S` | 90 | How long after an incident opens its investigation starts, so related signals are grouped first and the telemetry shows the change. `make stack-up-fast` sets 5 |
| `SENTINEL_COLLECTOR_TIMEOUT_S` | 60 | Per collector |
| `SENTINEL_WORKER_CONCURRENCY` | 2 | Jobs at once |
| `SENTINEL_WORKER_POLL_INTERVAL_S` | 5 | |
| `SENTINEL_WORKER_HEARTBEAT_S` / `_STALE_AFTER_S` | 10 / 120 | |

## What gets collected

The **scope** is the incident's own entities plus their direct neighbours in
the topology. For example, a service's container and host, or a service it
calls (`uses`). The scope is capped at 6 services, 6 containers, 2 hosts and
3 endpoints.

The **window** runs from 30 minutes before the earlier of the incident and its
deployment, up to now, and is at most 2 hours long. The **pivot** for
before/after comparisons is the latest deployment before the incident, or else
the incident's start.

| Entity | Collector gathers | Evidence kinds |
|---|---|---|
| Service | Error groups (top 5 in the window); error log lines (up to 100, identical lines folded); 5xx ratio, p95 latency and request rate with a before/after comparison; error traces, or the slowest recent traces when there are no errors | `error_group`, `log_excerpt`, `metric_series`, `metric_comparison`, `trace` |
| Host | CPU busy, memory available, filesystem use per mount (with before/after); the busiest and largest processes; warning-or-worse log lines; error groups | `metric_series`, `metric_comparison`, `log_excerpt`, `error_group` |
| Container | Restarts (10 min), memory used (with before/after); error log lines; error groups | `metric_series`, `metric_comparison`, `log_excerpt`, `error_group` |
| Endpoint | Each health check: probe success over the window, failed probes, state changes | `probe_history` |
| Incident | Deployments of the services involved (within the deploy lookback, 1 h); other changes (pushes, CI runs, cloud changes); telemetry gaps and how they were classified | `deployment`, `change_event`, `telemetry_gap` |
| Incident | Affected-entity analysis: in error traces, the service whose span fails first and the services the error passes through; the topology between the entities; dependencies several entities share | `affected_entities` |

Each collector runs on its own, with its own time limit. If one store is down,
only the evidence from that store is lost. Each run is recorded in the
investigation's `collect_evidence` step (ok or failed, evidence count,
duration). This is what "collector success rate" is measured from.

### Before/after comparison

`metric_comparison` compares the values in the 30 minutes before the pivot
with the values after it, using a Mann-Whitney U test. The test is rank-based,
so it doesn't assume normal data and isn't thrown by a few outliers. A change
is reported as a **shift** only when it's both clear (p < 0.01) and large (at
least 20%, or from zero to non-zero). Otherwise the evidence says "unchanged",
which is also useful to an analysis, for example "latency did not move after
the deploy".

## Evidence items

| Field | |
|---|---|
| `short_id` | `E-n`, numbered per incident without gaps. A re-investigation continues the numbering |
| `kind` | One of the kinds above, plus kinds for later steps (`commit`, `diff`, `code_excerpt`, `similar_incident`, `test_result`) |
| `summary` | One line, at most 300 characters. This is what the digest shows |
| `source` | What was asked of which store, over which window (a PromQL or LogQL query, or a table and row ID), so the evidence can be reproduced |
| `payload` | The snapshot. Redacted, and at most 64 KiB of compact JSON. Point series are thinned, and other lists keep their most important entries first |
| `truncated`, `redactions` | Whether caps cut it, and what kinds of secrets were removed |
| `suspicious_content` | The text looks like instructions to a model ("ignore previous instructions", "you are now", tool-call JSON). It's still evidence; the UI will show a badge, and the analyst prompt treats all evidence as data |

Evidence is **immutable**: a trigger rejects any change except the
`SET NULL` of a deleted investigation or entity, and the app's database role
can't delete it. It goes only with its incident.

### The digest

`sentinel.evidence.digest.build_digest` turns the evidence into one line per
item, which is what the analyst model reads first in Step 18:

```
E-3 [deployment] orders deployed v2 abc1234def56 at 11:58, 2 min before the incident started; succeeded (linked to the incident)
E-9 [affected_entities] errors start in orders in 5 of 5 error traces; then reach gateway; 3 entities in the incident, 2 related
E-1 [error_group] orders: KeyError: 'currency' at app/orders.py:42 create_order x150 in the window (new, first seen 12:00)
E-5 [metric_comparison] orders 5xx ratio up after the deployment: median 0.0% → 40.0%, p=1.1e-09
```

Lines are ordered by kind: changes and where the problem starts come first,
raw series last. The digest stops at about 6k tokens.

## API

| | |
|---|---|
| `GET /api/v1/incidents/{id}/evidence` | Every item in `E-n` order. `?kind=trace` filters by kind. Viewer and above |
| `GET /api/v1/incidents/{id}/investigations` | Newest first, each with its steps (`load_context`, `collect_evidence` with every collector's outcome, `save_evidence`) |
| `GET /api/v1/incidents/{id}` | `investigation` is the latest investigation's status and stats |

The timeline gets `investigation_started` and `investigation_finished`
events.
