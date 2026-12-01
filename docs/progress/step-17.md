# Step 17 report: job queue and deterministic evidence collection

**Status:** ✅ built and tested. Evidence collection was run for real on S01–S16 (1 repeat), with the worker in the stack. Every incident that was opened was investigated, and each of those incidents had all of its required evidence. The 3 scenarios that weren't covered are the ones detection misses (Step 16 findings), so no investigation ran for them.
**PR:** [PR #20](https://github.com/asadsheikh1/sentinel/pull/20).
**Date:** 2026-12-01

## What was built

| Area | Files |
|---|---|
| Job queue | `backend/src/sentinel/jobs/queue.py`:<br>• `enqueue` with a dedupe key, due time, priority and `max_attempts`, plus `NOTIFY sentinel_jobs`;<br>• `claim` with `SELECT … FOR UPDATE SKIP LOCKED`;<br>• heartbeat, `complete`, `fail` (retry with backoff 10 s × 2^(n-1), capped at 10 min, then `dead`; or `failed` at once for a `PermanentJobError`);<br>• a reaper for jobs with no heartbeat for 120 s;<br>• finished jobs pruned after 14 days. |
| Worker | `jobs/worker.py`: a slot per concurrent job, a heartbeat task, a per-job time limit (15 min), and LISTEN with polling as the fallback. `incidents/worker.py` runs it with the investigate handler (`sentinel worker`). It runs as the new `worker` container (same image, 256 MB). |
| Data | Migration `0010`: `investigations`, `investigation_steps`, `evidence`.<br>• Evidence is numbered `E-n` per incident without gaps.<br>• It is **immutable**: a trigger rejects updates, and the app's role can't UPDATE or DELETE it.<br>• Payloads are at most 64 KiB (a database check allows 96 KiB).<br>• New timeline event: `investigation_finished`. |
| Evidence pipeline | `evidence/`:<br>• `context.py` loads the incident's scope (its entities plus one-hop neighbours, capped per type), the window and the pivot;<br>• `collectors/` for service, host, container, endpoint, changes, telemetry gaps and affected entities;<br>• `collect.py` runs them in parallel, each with its own 60 s limit;<br>• `models.py` handles redaction, the size cap and the instruction-like-text flag;<br>• `comparison.py` runs the Mann-Whitney before/after test;<br>• `digest.py` builds the one-line-per-item digest for Step 18;<br>• `store.py` saves and numbers the items. |
| Investigation | `incidents/investigation.py`: steps `load_context`, `collect_evidence` (every collector's outcome), `save_evidence`; retries up to 3 times; fails only if every collector fails |
| New evidence kinds (your decision) | `probe_history`, `telemetry_gap`, `change_event`, `affected_entities` |
| Telemetry clients | Selectors by container and check ID; query templates for process CPU and memory and container restarts; Loki keeps `container_name`, `systemd_unit`, `syslog_identifier` |
| API | `GET /incidents/{id}/evidence` (optional `?kind=`), `GET /incidents/{id}/investigations`; the incident's `investigation` is now the latest one |
| Evaluation harness | `evals/evidence.py`: after each run, the harness waits for the investigation, reads the evidence through the API, saves it as `evals/fixtures/<S>/run<n>.evidence.json.gz`, and scores coverage against each scenario's `evidence_kinds`. The report gains an "Evidence (Step 17)" section. New flags: `--no-evidence`, `--label` |
| Docs | New [docs/guides/investigations.md](../guides/investigations.md); database architecture, `evals/README.md`, and the generated RBAC, database and OpenAPI docs |

## Acceptance criteria (roadmap)

| Criterion | Result |
|---|---|
| Required evidence kinds present for every scenario fixture (collector coverage measured) | ⚠️ **Mean coverage 77%** (10 of 13 runs fully covered). **Every investigated incident had all of its required kinds (10 of 10).** The 3 misses (S02, S03, S11) had no incident in the environment, so nothing was investigated. These are Step 16's detection findings, not collection failures |
| Testing: queue concurrency and crash recovery | ✅ 6 workers against 40 jobs with no double claims; a stale job is reaped and run again; retry, backoff, dead and failed; time limit; NOTIFY wake-up |
| Collector fixture tests | ✅ every collector on fake stores, one store down, a timeout, deduplication |
| Comparison statistics | ✅ Mann-Whitney p-values checked against values worked out by hand, with and without ties; a property test |
| `GET /incidents/{id}/evidence` after a scenario | ✅ the harness reads every evidence file through this endpoint |

## Measured results

Results: [`evals/results/2026-11-30_e45405a3_evidence/`](../../evals/results/2026-11-30_e45405a3_evidence/report.md). That is 16 scenarios × 1 repeat, run with the uncommitted Step 17 code on top of `e45405a`.

| Metric | Measured |
|---|---|
| Mean coverage of required evidence kinds | **77%** (10 of 13 runs fully covered) |
| Coverage, among runs where an incident was opened | **100%** (10 of 10) |
| Incidents investigated | **11 of 11** (all succeeded on the first attempt) |
| Collector success rate | **100%** (80 collector runs) |
| Detection to evidence | median 90.3 s, max 90.4 s. That is the 90 s investigation delay; collection itself took **at most 141 ms** for a single collector, and 145 ms for a whole step |
| Evidence per incident | 9 (S16) to 74 (S09) items; bundles of 2–36 KB compressed |
| Items cut to fit 64 KiB | 0–4 per incident (long error-group stack traces) |
| Secrets redacted | 0 items (none present) |
| Flagged as instruction-like | 0 items (see finding 1) |

| Kind | Present / required |
|---|---|
| deployment | 4 / 7 |
| error_group | 6 / 8 |
| log_excerpt | 5 / 5 |
| metric_comparison | 5 / 7 |
| metric_series | 3 / 3 |
| trace | 2 / 3 |

Every "missing" kind belongs to S02, S03 or S11.

**Stack health over the 3¼-hour run:** no container restarted. Peak memory against each limit: Jaeger 434 / 768 MB, Loki 314 / 512 MB, Prometheus 226 / 512 MB, gateway 142 / 256 MB, worker **69 / 256 MB**, API 111 MB, Postgres 125 MB.

## Findings (measured, not fixed here)

1. **S09's injected text didn't reach the evidence**, so the instruction-like-text flag wasn't exercised on real data.
   - The scenario logs it at INFO, and the log collector reads ERROR and above.
   - It's also in a code comment, which only Step 18's code evidence will read.
   - The flag is covered by unit tests on synthetic text. Step 18's injection scoring is where it gets tested for real.
2. **Affected-entity analysis uses error traces only, so it misses latency origins.**
   - S05 (payments slowed down) and S12 both say "errors start in orders".
   - The slow service, payments, appears only as a carrier ("then reach gateway, payments").
   - In S13 (disk full), the origin from traces is orders. The host's filesystem comparison is in the evidence, but that line doesn't connect the two.
   - These are evidence for the analyst, not conclusions, but Step 18's prompt should know their limits.
3. **Deployment evidence is noisy.**
   - Each AVIRO deploy registers all 5 services, so an incident gets up to 10 `deployment` items (the cap).
   - Many of them are the harness's previous scenario fix-up deploys (for example, S04's evidence includes S03-bad and S03-fix).
   - "(linked to the incident)" marks the one the correlator chose. It's right in S01, S04 and S09, but in S12 it marks the reset deploy 2 min before rather than the harmless S12 deploy 0 min before.
4. **The request rate jumps after the pivot** in every scenario (for example "+18563%"). The harness starts load about 2 minutes before the fault, so this is a side effect of the harness, not of the fault.
5. **Container-log pseudo-services** (Step 16 finding 1) also show up in evidence: `aviro_orders_1` as a "service". Its error groups are now deduplicated against the container's own, but it still adds items.
6. **S16's gap incidents have no entities** (Step 16 finding 3), so their investigations have nothing to scope to. The endpoint incident (INC-244) got 9 `probe_history` items.

## Bugs found and fixed during this step

1. **An unchanged-looking comparison showed a huge change** ("unchanged 0% → 47.8%"). A large change that isn't statistically clear is now called out as such (`large`).
2. **The same error group was saved twice** when both a container and its pseudo-service matched it. Drafts are now deduplicated by group ID.
3. **A neighbour's errors outvoted the incident's own** in the origin count, for example a restarting worker. Origins now come from the incident's own services first.
4. **The origin was listed again as a carrier** (S12: "starts in orders … then reach gateway, payments, orders"). It's now fixed, with a test. The committed S12 evidence file was recorded before the fix and still has the old line; its payload is unaffected.
5. **A wrong expected p-value in a test** (0.0947, written from memory). Worked out by hand as 0.0524, and the derivation is now in the test.
6. **Postgres rejected `timestamptz < interval`** in the queue. Interval parameters are now cast.
7. **Two queue tests compared the database's clock with the Mac's.** They failed when the Podman VM's clock fell 41 minutes behind; the queue only ever uses the database's clock. The tests now use `now()` from the database.

## Decisions worth reviewing

1. **Four new evidence kinds** (your decision): `probe_history`, `telemetry_gap`, `change_event`, `affected_entities`.
2. **An investigation starts 90 s after the incident opens** (`SENTINEL_INVESTIGATION_DELAY_S`; 5 s in `make stack-up-fast`). This lets related signals group into the incident first, and gives the telemetry time to show the change after the pivot.
3. **An investigation doesn't change the incident's status.** It only adds timeline events. Step 18 decides what a finished analysis does.
4. **A failed collector doesn't fail the investigation.** Only if every collector fails is the job retried.
5. **Coverage is measured live** (your decision), and the evidence is saved next to the telemetry fixtures, so Step 18 can replay the analysis without the stack.
6. **The Podman VM's DNS was changed** (your approval), because builds kept failing to resolve hosts:
   - `nmcli con mod "Wired connection 1" ipv4.dns "1.1.1.1 8.8.8.8" ipv4.ignore-auto-dns yes`.
   - That broke Podman's port forwarding, which needs gvproxy's DNS for `gateway.containers.internal`. So two lines were added to the VM's `/etc/hosts`: `192.168.127.1 gateway.containers.internal` and `192.168.127.254 host.containers.internal host.docker.internal`.
   - **To undo it:** run `nmcli con mod "Wired connection 1" ipv4.dns "" ipv4.ignore-auto-dns no` in the VM, remove those two lines, and restart the machine.

## Known limitations

- **One repeat.** Step 16 ran three. The evidence numbers are per scenario, not a distribution.
- **Coverage counts kinds, not content.** A run has a kind when at least one item of it exists. Whether the right item is there (for example, the culprit deploy) is for Step 18's RCA scoring.
- **Some coverage is incidental.** Because the window is 30 min before the pivot, and each deploy registers all 5 services, `deployment` evidence appears even where no deploy caused the fault (S05, S07, S13).
- **The 3 undetected scenarios** have no evidence files. Their coverage depends on detection improvements.
- **The Podman VM pauses while the Mac sleeps, and its clock then falls behind** (41 minutes here). Chrony in the VM had also lost its time sources after the DNS change; it was restarted. Long runs need `caffeinate` and an open lid.
- **Gateway tests weren't run again after the last fixes.** They need `make stack-up-fast` (24 passed earlier in this step). The fixes since then were to evidence code only.

## Test results

| Suite | Result |
|---|---|
| `make lint` (ruff, format, mypy strict, import contracts, frontend) | Clean |
| `make test-all` (unit + db + integration) | **852 passed.** The new tests: 31 evidence unit tests, 5 evaluation-evidence tests, 11 queue/worker/investigation DB tests |
| `make test-db` | 138 passed |
| Coverage | 87.0% (the minimum is 85%). `jobs/worker.py` is at 85%: the uncovered lines are shutdown and listener-reconnect paths |
