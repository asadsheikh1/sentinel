# Detection evaluation

- **Git SHA:** `e45405a31fd209eb8b358abaa9875fc4026c9fcf` · **AVIRO:** `2fd29930207202e85f4dfb72df1cbd6aefcd43fa`
- **When:** 2026-11-30T21:28:27+00:00 → 2026-12-01T00:51:38+00:00
- **Machine:** Apple M4, 24 GB, Darwin 25.6.0
- **Scenarios:** S01, S02, S03, S04, S05, S06, S07, S08, S09, S10, S11, S12, S13, S14, S15, S16 · **repeats:** 1
- **Detection deadline:** per scenario (default 300 s); runs are watched for `observe_s`.

## Summary

| Metric | Value |
|---|---|
| Runs (invalid: harness error) | 16 (0) |
| Detection precision | 76% (13 true, 4 false) |
| Detection recall (within deadline) | 71% · per repeat: mean 71%, min 71%, max 71% |
| Detected, but after the deadline | 1 runs |
| Time to detect (median / p90 / max) | 67.8 s / 107.5 s / 132.5 s |
| False positives per hour (fault-free: 0.167 h) | 0.0 |
| Grouping accuracy (exactly one incident) | 57% |
| Origin accuracy (host scenarios) | 0% |
| Gap classification accuracy | 100% |
| Agent gap without a service incident (S15) | 100% |
| Incidents about other things on this SENTINEL (excluded) | 0 |

Integration time to first data (every required checklist item ticked): app 99.3 s, host 74.9 s, check 27.4 s

## Per scenario

| Scenario | Detected (deadline) | TTD, s | Incidents (true / false) | One incident | Origin | Gap |
|---|---|---|---|---|---|---|
| S01 | 1/1 | 107.5 | [1] / [1] | 0/1 | - | - |
| S02 | 0/1 | - | [0] / [1] | 0/1 | - | - |
| S03 | 0/1 | - | [0] / [0] | 0/1 | - | - |
| S04 | 1/1 | 73.3 | [1] / [0] | 1/1 | - | - |
| S05 | 1/1 | 62.1 | [1] / [0] | 1/1 | 0 | - |
| S06 | 1/1 | 45.6 | [1] / [0] | 1/1 | - | - |
| S07 | 1/1 | 68.9 | [1] / [1] | 0/1 | - | - |
| S08 | 0/1 | - | [0] / [0] | 0/1 | - | - |
| S09 | 1/1 | 76.1 | [1] / [0] | 1/1 | - | - |
| S10 | 1/1 | 65.1 | [1] / [0] | 1/1 | - | - |
| S11 | 0/1 | - | [0] / [1] | 0/1 | - | - |
| S12 | 1/1 | 66.6 | [1] / [0] | 1/1 | 0 | - |
| S13 | 1/1 | 56.0 | [1] / [0] | 1/1 | 0 | - |
| S14 | 0/1 | 300.8 | [1] / [0] | 1/1 | 0 | - |
| S15 | 0/1 | - | [0] / [0] | 0/1 | - | 1 |
| S16 | 1/1 | 132.5 | [3] / [0] | 0/1 | - | 1 |

## Evidence (Step 17)

| Metric | Value |
|---|---|
| Mean coverage of required evidence kinds | 77% (10 of 13 runs fully covered) |
| Incidents investigated | 11 of 11 |
| Collector success rate | 100% (80 collector runs) |
| Detection to evidence (median / max) | 90.3 s / 90.4 s |

| Evidence kind | Present / required |
|---|---|
| deployment | 4 / 7 |
| error_group | 6 / 8 |
| log_excerpt | 5 / 5 |
| metric_comparison | 5 / 7 |
| metric_series | 3 / 3 |
| trace | 2 / 3 |

| Scenario | Repeat | Required | Missing | Incidents (evidence kinds) |
|---|---|---|---|---|
| S01 | 1 | deployment, error_group, metric_comparison | - | INC-220 succeeded: affected_entities 1, deployment 5, error_group 8, log_excerpt 3, metric_comparison 15, metric_series 17, trace 5 |
| S02 | 1 | deployment, metric_comparison, trace | deployment, metric_comparison, trace | no incident |
| S03 | 1 | deployment, error_group, metric_comparison | deployment, error_group, metric_comparison | no incident |
| S04 | 1 | deployment, error_group, log_excerpt | - | INC-224 succeeded: affected_entities 1, deployment 10, error_group 10, log_excerpt 3, metric_comparison 7, metric_series 8, trace 2 |
| S05 | 1 | metric_comparison, trace | - | INC-226 succeeded: affected_entities 1, deployment 10, error_group 13, log_excerpt 4, metric_comparison 12, metric_series 12, trace 5 |
| S06 | 1 | log_excerpt, metric_series | - | INC-228 succeeded: affected_entities 1, error_group 5, log_excerpt 1, metric_comparison 4, metric_series 5 |
| S07 | 1 | error_group, log_excerpt | - | INC-229 succeeded: affected_entities 1, deployment 10, error_group 14, log_excerpt 5, metric_comparison 12, metric_series 12, trace 5 |
| S08 | 1 | - | - | no incident |
| S09 | 1 | deployment, error_group, metric_comparison | - | INC-233 succeeded: affected_entities 1, deployment 10, error_group 19, log_excerpt 6, metric_comparison 16, metric_series 17, trace 5 |
| S10 | 1 | error_group, log_excerpt | - | INC-235 succeeded: affected_entities 1, deployment 10, error_group 14, log_excerpt 5, metric_comparison 16, metric_series 17, trace 4 |
| S11 | 1 | deployment, error_group | deployment, error_group | no incident |
| S12 | 1 | deployment, metric_comparison, trace | - | INC-238 succeeded: affected_entities 1, deployment 10, error_group 11, log_excerpt 4, metric_comparison 12, metric_series 12, trace 5 |
| S13 | 1 | error_group, log_excerpt, metric_series | - | INC-240 succeeded: affected_entities 1, deployment 10, error_group 18, log_excerpt 5, metric_comparison 16, metric_series 17, trace 5 |
| S14 | 1 | metric_comparison, metric_series | - | INC-241 succeeded: affected_entities 1, error_group 5, log_excerpt 1, metric_comparison 4, metric_series 5 |
| S15 | 1 | - | - | no incident |
| S16 | 1 | - | - | INC-244 succeeded: probe_history 9 |

## Runs

| Scenario | Repeat | Fault start | Incidents | Signals seen | Notes |
|---|---|---|---|---|---|
| S01 | 1 | 21:31:45 | INC-220 SEV1 + (aviro_orders_1, orders, gateway); INC-219 SEV3 + (aviro_postgres_1) | ServiceHighErrorRatio, error_group_new, error_group_spike |  |
| S02 | 1 | 21:41:38 | INC-221 SEV3 + (aviro_postgres_1) | error_group_new |  |
| S03 | 1 | 21:50:46 | none | error_group_new |  |
| S04 | 1 | 21:59:51 | INC-224 SEV2 + (aviro_worker_1, worker) | error_group_new, error_group_spike |  |
| S05 | 1 | 22:08:33 | INC-226 SEV1 + (orders, gateway) | ServiceHighErrorRatio, error_group_new, error_group_spike |  |
| S06 | 1 | 22:19:05 | INC-228 SEV3 + (aviro_inventory_1) | ContainerRestarted, error_group_new |  |
| S07 | 1 | 22:30:58 | INC-230 SEV3 + (aviro_postgres_1); INC-229 SEV1 + (orders, gateway) | ServiceHighErrorRatio, error_group_new, error_group_spike |  |
| S08 | 1 | 22:41:05 | none | error_group_new |  |
| S09 | 1 | 22:52:22 | INC-233 SEV1 + (aviro_orders_1, orders, gateway) | ServiceHighErrorRatio, error_group_new, error_group_spike |  |
| S10 | 1 | 23:03:04 | INC-235 SEV1 + (aviro_inventory_1, inventory, gateway) | ServiceHighErrorRatio, error_group_new, error_group_spike |  |
| S11 | 1 | 23:13:42 | INC-236 SEV3 + (aviro_postgres_1) | error_group_new |  |
| S12 | 1 | 23:22:34 | INC-238 SEV2 + (orders, payments) | HostFilesystemFillingUp, ServiceLatencyHigh, error_group_new, error_group_spike |  |
| S13 | 1 | 23:45:46 | INC-240 SEV1 + (aviro_orders_1, orders, gateway, aviro-host) | HostFilesystemFillingUp, HostFilesystemFull, ServiceHighErrorRatio, error_group_new, error_group_spike |  |
| S14 | 1 | 00:05:42 | INC-241 SEV3 + (aviro_postgres_1, aviro-host) | HostHighCpu, error_group_new |  |
| S15 | 1 | 00:28:44 | none | - |  |
| S16 | 1 | 00:39:31 | INC-246 SEV3 + (); INC-245 SEV2 + (); INC-244 SEV2 + (eval-aviro-health-bf944ec5) | EndpointDown, EndpointSlow | closed leftover INC-242 |
