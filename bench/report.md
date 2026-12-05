# Benchmark report

| Metric | Value |
|---|---|
| Accounts | 50 |
| Ticks (trading days) | 504 |
| Account-ticks processed | 25200 |
| Wall clock | 65694.69 ms |
| Throughput | 383.6 account-ticks/s |
| Proposals with orders | 14253 |
| Approvals | 14989 |
| Rejections | 10211 (4052.0 bps) |
| Fail-closes | 0 |
| Executions | 9228 |
| Duplicates suppressed | 0 |
| Risk vetoes | 2 |
| Violations detected (gate caught) | 10526 |
| **EXECUTED COMPLIANCE BREACHES** | **0** |
| Orphan executions | 0 |
| Ledger chain intact | True |
| Advisory violations | 0 |
| Gate latency p50 / p95 / p99 | 0.4753 / 1.2955 / 7.5364 ms |
| Ledger records | 42166 |
| Ledger head hash | `bc2bb22591c46afe...` |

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
| `mandate.max-issue-count` | 2253 |
| `mandate.max-weight-per-class` | 142 |
| `mandate.max-weight-per-issuer` | 65 |
| `mandate.turnover-ceiling` | 8066 |

Ruleset digest: `0533b4865664002977ffdd3f...`
