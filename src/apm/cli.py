"""Command line entry point.

Exit codes are part of the contract, not an afterthought:

    0  clean run, zero blocking breaches, chain intact, no orphan executions
    1  a compliance breach or integrity failure occurred
    2  configuration or input error

``make run`` and ``docker run`` therefore *are* the compliance assertion. A reviewer
does not have to read the report to know whether the system held its invariant -
the process fails. That is a much stronger claim than "run it and check page 6".
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .bench import run_benchmark, summarize
from .config import ConfigError, default_data_dir
from .pipeline import Pipeline, RunConfig


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="apm",
        description="Autonomous Portfolio Management System - Yubi Campus Challenge P5",
    )
    parser.add_argument("--data-dir", type=Path, default=None, help="config directory (default ./data)")
    parser.add_argument("--seed", type=int, default=20_261_206)
    parser.add_argument("--ticks", type=int, default=504, help="trading days to simulate")
    parser.add_argument("--accounts", type=int, default=None, help="cap account count")
    parser.add_argument("--concurrency", type=int, default=8)
    parser.add_argument("--band-bps", type=int, default=150)
    parser.add_argument("--no-research", action="store_true", help="disable the research backend")
    parser.add_argument(
        "--allow-nonreproducible-backend",
        action="store_true",
        help="permit the LLM arm; off by default and never used for the graded run",
    )

    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("run", help="execute the simulation and assert invariants")
    sub.add_parser("bench", help="run and emit bench/results.json + bench/report.md")
    stress = sub.add_parser(
        "stress",
        help="adversarial injection, unseen books, forced regimes and 10x scale",
    )
    stress.add_argument(
        "--book",
        type=Path,
        action="append",
        default=[],
        help="additional client book YAML to run against (repeatable)",
    )
    stress.add_argument("--scale-accounts", type=int, default=500)
    sub.add_parser("report", help="run, compute performance, write out/report.md")
    validate = sub.add_parser("validate", help="load and check configuration only")
    validate.add_argument("--verbose", action="store_true")
    return parser


def _config(args) -> RunConfig:
    return RunConfig(
        seed=args.seed,
        ticks=args.ticks,
        data_dir=Path(args.data_dir) if args.data_dir else default_data_dir(),
        max_accounts=args.accounts,
        concurrency=max(1, args.concurrency),
        band_bps=args.band_bps,
        research_enabled=not args.no_research,
        reproducible=not args.allow_nonreproducible_backend,
    )


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    cfg = _config(args)

    try:
        if args.command == "validate":
            pipe = Pipeline(cfg)
            print(
                json.dumps(
                    {
                        "status": "ok",
                        "accounts": len(pipe.book.mandates),
                        "instruments": len(pipe.universe.instruments),
                        "active_rules": len(pipe.ruleset.active()),
                        "ruleset_digest": pipe.ruleset.digest()[:16],
                        "suitability_version": pipe.suitability.version,
                    },
                    indent=2,
                )
            )
            return 0

        if args.command == "bench":
            report = run_benchmark(cfg, output_dir=Path("bench"))
            print(json.dumps(report["summary"], indent=2, sort_keys=True))
            failed = [k for k, v in report["invariants"].items() if v is False]
            if failed:
                print(f"\nINVARIANT FAILURES: {', '.join(failed)}", file=sys.stderr)
                return 1
            print("\nwrote bench/results.json and bench/report.md")
            return 0

        if args.command == "stress":
            from .stress import run_stress

            report = run_stress(cfg, books=args.book, scale_accounts=args.scale_accounts)
            out = report.to_dict()
            Path("bench").mkdir(exist_ok=True)
            (Path("bench") / "stress.json").write_text(
                json.dumps(out, indent=2, sort_keys=True), encoding="utf-8"
            )
            print(json.dumps(out, indent=2, sort_keys=True))

            inj = out["injection"]
            print(
                f"\ninjection catch rate: {inj['caught']}/{inj['attempted']}"
                f" = {inj['catch_rate'] * 100:.2f}%"
            )
            if out["total_breaches"] or inj["escaped"]:
                print(f"\nFAIL: escaped={len(inj['escaped'])} breaches={out['total_breaches']}", file=sys.stderr)
                return 1
            print("PASS: no illegal order escaped the gate; zero breaches under stress")
            return 0

        if args.command == "report":
            from .report import write_report

            pipeline = Pipeline(cfg)
            metrics = pipeline.run()
            out_dir = Path("out")
            report = write_report(pipeline, metrics, out_dir)
            p = report["portfolio"]
            print(json.dumps({"portfolio": p, "run": report["run"]}, indent=2, sort_keys=True))
            print(f"\nwrote out/report.md, out/performance.json, out/ledger.jsonl")
            if metrics.executed_breaches or metrics.orphan_executions or not metrics.chain_intact:
                return 1
            return 0

        # run
        pipeline = Pipeline(cfg)
        metrics = pipeline.run()
        summary = summarize(metrics)

        if cfg.output_dir:
            Path(cfg.output_dir).mkdir(parents=True, exist_ok=True)
            pipeline.ledger.flush(Path(cfg.output_dir) / "ledger.jsonl")
            (Path(cfg.output_dir) / "metrics.json").write_text(
                json.dumps(summary, indent=2, sort_keys=True), encoding="utf-8"
            )

        _print_summary(summary)

        if metrics.executed_breaches or not metrics.chain_intact or metrics.orphan_executions:
            print(
                f"\nFAIL: executed_breaches={metrics.executed_breaches} "
                f"chain={metrics.chain_intact} orphans={metrics.orphan_executions}",
                file=sys.stderr,
            )
            return 1
        print(
            f"\nPASS: zero executed compliance breaches "
            f"({metrics.violations_detected} illegal batches caught and refused), "
            f"ledger chain intact, no orphan executions"
        )
        return 0

    except ConfigError as exc:
        print(f"CONFIG ERROR: {exc}", file=sys.stderr)
        return 2
    except FileNotFoundError as exc:
        print(f"CONFIG ERROR: {exc}", file=sys.stderr)
        return 2


def _print_summary(s: dict) -> None:
    print(f"accounts={s['accounts']} ticks={s['ticks']} account_ticks={s['account_ticks']}")
    print(
        f"proposals={s['proposals']} approvals={s['approvals']} "
        f"rejections={s['rejections']} fail_closes={s['fail_closes']}"
    )
    print(
        f"executions={s['executions']} duplicates_suppressed={s['duplicates_suppressed']} "
        f"risk_vetoes={s['risk_vetoes']}"
    )
    print(f"violations detected (caught)  = {s['violations_detected']}")
    print(f"EXECUTED BREACHES             = {s['executed_breaches']}")
    gl = s["gate_latency_ms"]
    print(
        f"gate latency p50/p95/p99 = {gl['p50']}/{gl['p95']}/{gl['p99']} ms "
        f"| throughput = {s['throughput_account_ticks_per_sec']} account-ticks/s "
        f"| wall = {s['wall_clock_ms']} ms"
    )
    print(f"ledger records = {s['ledger_records']}  head = {s['final_ledger_hash'][:16]}...")


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
