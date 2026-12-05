# Benchmark report

| Metric | Value |
|---|---|
| Accounts | 50 |
| Ticks (trading days) | 504 |
| Account-ticks processed | 25200 |
| Wall clock | 82888.0 ms |
| Throughput | 304.0 account-ticks/s |
| Proposals with orders | 11309 |
| Approvals | 18716 |
| Rejections | 6484 (2573.0 bps) |
| Fail-closes | 0 |
| Executions | 11959 |
| Duplicates suppressed | 0 |
| Risk vetoes | 1 |
| Violations detected (gate caught) | 8151 |
| **EXECUTED COMPLIANCE BREACHES** | **0** |
| Orphan executions | 0 |
| Ledger chain intact | True |
| Advisory violations | 0 |
| Gate latency p50 / p95 / p99 | 0.6219 / 1.9842 / 3.5863 ms |
| Ledger records | 23270 |
| Ledger head hash | `dcb2f39e4a13416c...` |

## Invariants

| Invariant | Result |
|---|---|
| I1_zero_executed_breaches | PASS |
| I3_no_duplicate_executions | PASS |
| I5_determinism | PASS |
| I6_fail_closed_count | 0 |
| I7_chain_integrity | PASS |
| I9_no_orphan_executions | PASS |

## Violations by rule

| rule_id | count |
|---|---|
| `mandate.max-issue-count` | 88 |
| `mandate.max-weight-per-class` | 1466 |
| `mandate.max-weight-per-issuer` | 1086 |
| `mandate.turnover-ceiling` | 5511 |

Ruleset digest: `0533b4865664002977ffdd3f...`
