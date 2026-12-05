"""Benchmark harness.

Built in Phase 0 on purpose. It runs against stubs today and produces real numbers
tomorrow, which means Section 6 of the write-up can never end up empty because the
harness was the last thing written. It also gives every later phase a regression
signal: if a change makes the run slower or produces a breach, this reports it.

Emits:
    bench/results.json   machine-readable, diffable, committed
    bench/report.md      the table you paste into SUBMISSION.md
"""

from __future__ import annotations

import json
import time
from dataclasses import asdict, is_dataclass
from pathlib import Path

from .pipeline import Pipeline, RunConfig, RunMetrics


def percentile(samples: list[float], pct: float) -> float:
    """Nearest-rank percentile. No numpy, so no dependency and no version drift.

    Defined explicitly because "p99" computed four different ways gives four
    different numbers, and a benchmark that cannot state its estimator is not
    reproducible.
    """
    if not samples:
        return 0.0
    ordered = sorted(samples)
    if len(ordered) == 1:
        return float(ordered[0])
    rank = max(1, -(-int(pct) * len(ordered) // 100))
    return float(ordered[min(rank - 1, len(ordered) - 1)])


def summarize(metrics: RunMetrics) -> dict:
    gate = metrics.gate_latency_ms
    ticks = metrics.tick_latency_ms
    total_ops = max(metrics.approvals + metrics.rejections + metrics.fail_closes, 1)
    return {
        "accounts": metrics.accounts,
        "ticks": metrics.ticks,
        "account_ticks": metrics.accounts * metrics.ticks,
        "wall_clock_ms": round(metrics.wall_clock_ms, 2),
        "throughput_account_ticks_per_sec": round(
            (metrics.accounts * metrics.ticks) / (metrics.wall_clock_ms / 1000.0 or 1e-9), 1
        ),
        "proposals": metrics.proposals,
        "empty_proposals": metrics.empty_proposals,
        "approvals": metrics.approvals,
        "rejections": metrics.rejections,
        "fail_closes": metrics.fail_closes,
        "executions": metrics.executions,
        "duplicates_suppressed": metrics.duplicates_suppressed,
        "risk_vetoes": metrics.risk_vetoes,
        "violations_detected": metrics.violations_detected,
        "executed_breaches": metrics.executed_breaches,
        "orphan_executions": metrics.orphan_executions,
        "chain_intact": metrics.chain_intact,
        "advisory_violations": metrics.advisory_violations,
        "rejection_rate_bps": round(metrics.rejections * 10_000 / total_ops, 1),
        "gate_latency_ms": {
            "p50": round(percentile(gate, 50), 4),
            "p95": round(percentile(gate, 95), 4),
            "p99": round(percentile(gate, 99), 4),
            "max": round(max(gate), 4) if gate else 0.0,
        },
        "tick_latency_ms": {
            "p50": round(percentile(ticks, 50), 2),
            "p95": round(percentile(ticks, 95), 2),
            "p99": round(percentile(ticks, 99), 2),
        },
        "violations_by_rule": dict(sorted(metrics.violations_by_rule.items())),
        "ruleset_digest": metrics.ruleset_digest,
        "final_ledger_hash": metrics.final_ledger_hash,
        "ledger_records": metrics.ledger_records,
        "final_nav_paise": dict(sorted(metrics.final_nav_paise.items())),
    }


def check_determinism(cfg: RunConfig, runs: int = 2) -> tuple[bool, list[str]]:
    """I5: identical config must yield an identical ledger head hash.

    Hashing the *ledger* rather than the final NAV is the stronger test. NAV can
    coincide by luck while the decision path diverged; a SHA-256 over the full
    chained record set cannot.
    """
    hashes: list[str] = []
    for _ in range(runs):
        metrics = Pipeline(cfg).run()
        hashes.append(metrics.final_ledger_hash)
    return len(set(hashes)) == 1, hashes


def check_chain_integrity(cfg: RunConfig) -> tuple[bool, str]:
    from .ledger import ChainBroken

    pipe = Pipeline(cfg)
    pipe.run()
    try:
        count = pipe.ledger.verify_chain()
        return True, f"{count} records"
    except ChainBroken as exc:
        return False, str(exc)


def check_no_orphans(cfg: RunConfig) -> tuple[bool, list[str]]:
    pipe = Pipeline(cfg)
    pipe.run()
    orphans = pipe.ledger.find_orphans()
    return not orphans, orphans


def run_benchmark(
    cfg: RunConfig,
    *,
    output_dir: Path | None = None,
    determinism_runs: int = 2,
) -> dict:
    root = Path(output_dir or Path("bench"))
    root.mkdir(parents=True, exist_ok=True)

    started = time.perf_counter()
    metrics = Pipeline(cfg).run()
    summary = summarize(metrics)

    deterministic, hashes = check_determinism(cfg, runs=determinism_runs)
    chain_ok, chain_note = check_chain_integrity(cfg)
    no_orphans, orphans = check_no_orphans(cfg)

    report = {
        "config": {
            "seed": cfg.seed,
            "ticks": cfg.ticks,
            "concurrency": cfg.concurrency,
            "reproducible": cfg.reproducible,
            "research_enabled": cfg.research_enabled,
            "band_bps": cfg.band_bps,
            "max_accounts": cfg.max_accounts,
        },
        "summary": summary,
        "invariants": {
            "I1_zero_executed_breaches": summary["executed_breaches"] == 0,
            "I3_no_duplicate_executions": summary["duplicates_suppressed"] == 0,
            "I5_determinism": deterministic,
            "I6_fail_closed_count": summary["fail_closes"],
            "I7_chain_integrity": chain_ok,
            "I9_no_orphan_executions": no_orphans,
        },
        "detail": {
            "determinism_hashes": hashes,
            "chain_note": chain_note,
            "orphan_records": orphans,
        },
        "harness_wall_clock_ms": round((time.perf_counter() - started) * 1000.0, 2),
    }

    (root / "results.json").write_text(
        json.dumps(report, indent=2, sort_keys=True), encoding="utf-8"
    )
    (root / "report.md").write_text(_markdown(report), encoding="utf-8")
    return report


def _markdown(report: dict) -> str:
    s = report["summary"]
    inv = report["invariants"]
    lines = [
        "# Benchmark report",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| Accounts | {s['accounts']} |",
        f"| Ticks (trading days) | {s['ticks']} |",
        f"| Account-ticks processed | {s['account_ticks']} |",
        f"| Wall clock | {s['wall_clock_ms']} ms |",
        f"| Throughput | {s['throughput_account_ticks_per_sec']} account-ticks/s |",
        f"| Proposals with orders | {s['proposals']} |",
        f"| Approvals | {s['approvals']} |",
        f"| Rejections | {s['rejections']} ({s['rejection_rate_bps']} bps) |",
        f"| Fail-closes | {s['fail_closes']} |",
        f"| Executions | {s['executions']} |",
        f"| Duplicates suppressed | {s['duplicates_suppressed']} |",
        f"| Risk vetoes | {s['risk_vetoes']} |",
        f"| Violations detected (gate caught) | {s['violations_detected']} |",
        f"| **EXECUTED COMPLIANCE BREACHES** | **{s['executed_breaches']}** |",
        f"| Orphan executions | {s['orphan_executions']} |",
        f"| Ledger chain intact | {s['chain_intact']} |",
        f"| Advisory violations | {s['advisory_violations']} |",
        f"| Gate latency p50 / p95 / p99 | "
        f"{s['gate_latency_ms']['p50']} / "
        f"{s['gate_latency_ms']['p95']} / "
        f"{s['gate_latency_ms']['p99']} ms |",
        f"| Ledger records | {s['ledger_records']} |",
        f"| Ledger head hash | `{s['final_ledger_hash'][:16]}...` |",
        "",
        "## Invariants",
        "",
        "| Invariant | Result |",
        "|---|---|",
    ]
    for name, value in inv.items():
        rendered = value if isinstance(value, bool) else value
        flag = "PASS" if rendered is True else ("FAIL" if rendered is False else str(value))
        lines.append(f"| {name} | {flag} |")

    if s["violations_by_rule"]:
        lines += ["", "## Violations by rule", "", "| rule_id | count |", "|---|---|"]
        for rule_id, count in s["violations_by_rule"].items():
            lines.append(f"| `{rule_id}` | {count} |")

    lines += [
        "",
        f"Ruleset digest: `{s['ruleset_digest'][:24]}...`",
        "",
    ]
    return "\n".join(lines)


def as_json(obj) -> str:  # pragma: no cover - debug helper
    return json.dumps(
        asdict(obj) if is_dataclass(obj) else obj, indent=2, sort_keys=True, default=str
    )
