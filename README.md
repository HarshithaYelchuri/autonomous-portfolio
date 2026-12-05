# Yubi Campus Challenge — Problem 5: Autonomous Portfolio Management System

**Candidate:** Harshitha Yelchuri · **Institution:** VIT-AP University (Vellore Institute of Technology-Amaravati) · **Roll:** 23BCE20135
**Problem 5 — Autonomous Portfolio Management System**

Multi-agent continuous asset management across **50 client accounts** over a
**simulated two-year (504 trading-day)** horizon, with **zero executed compliance
breaches or unsuitable trades**.

---

## The one design idea

> **Agents propose. A deterministic compliance kernel disposes.**

Intelligence is separated from authority. Agents may be sophisticated, wrong, or
adversarially manipulated; none of those states can produce an illegal trade,
because no agent holds execution authority. An order executes only if its id
appears in the kernel's explicit approval whitelist — and there is no code path
where a missing, malformed, or exception-raising gate result leads to a trade.

This is what makes "zero breaches" a *structural* property rather than a tuning
target.

---

## Quick start

### Graded one-command path

```bash
docker run --rm yubi-challenge-p5 run
```

No API key. No network. No credentials. Exits **non-zero** if any executed trade
breached a rule, if the ledger chain is broken, or if any execution lacks a
binding approval — so the process exit code *is* the compliance assertion.

Build first if you have no image:

```bash
docker build --target runtime -t yubi-challenge-p5 .
```

### Without Docker

```bash
python -m venv .venv && . .venv/bin/activate
pip install --no-deps -r requirements.lock
PYTHONPATH=src PYTHONHASHSEED=0 python -m apm.cli run
```

`PYTHONHASHSEED=0` is required, not cosmetic — digests are computed over
dict-derived canonical JSON and per-process hash randomisation would make two
runs of identical code diverge.

### Other commands

| Command | What it does |
|---|---|
| `... validate` | Load and schema-check config only |
| `... report` | Full run, writes `out/report.md`, `out/performance.json`, `out/ledger.jsonl` |
| `... stress` | Adversarial injection, unseen books, forced regimes, 10× scale |
| `... bench` | Full run ×5, writes `bench/results.json` and `bench/report.md` |
| `python -m pytest -q` | 46 tests: invariant proofs, adversarial suites, property tests |
| `python scripts/gen_client_book.py --seed 9999 --out /tmp/stress.yaml` | Generate an **unseen** client book |

---

## Measured results (final)

50 accounts × 504 trading days:

```
proposals 11,309 | approvals 18,716 | rejections 6,484 | executions 11,959
EXECUTED COMPLIANCE BREACHES  0
orphan executions 0 | duplicates 0 | gate fail-closes 0 | ledger records 23,270
gate latency p50/p95/p99 = 0.55 / 1.98 / 3.59 ms | 304 account-ticks/s | wall 83s
docker run (graded path): exit 0 in 118.6s
```

**Cross-platform reproducibility:** the container (Linux, `python:3.11-slim`) and the host
(Windows, CPython 3.11.9) produce the identical ledger head hash `dcb2f39e4a13416c` over the
identical 23,270 records. This is measured, not assumed.

**Adversarial (`apm stress`):** 12,880 deliberately illegal orders across 8 categories —
class, issuer, cash floor, unfunded buy, synthetic short, restricted list, prohibited
suitability tier, unknown ISIN — **100.00% caught, 0 escaped**. An unseen client book (seed
9999), forced crash / rate-spike / recovery regimes, and a 250-account × 252-tick run all
return 0 breaches.

**An honest negative result.** The agent layer returns +8.7% against a *mandate-compliant*
equal-weight benchmark's +20.2%, with only 51% of NAV deployed. The gap is cash drag from
enforcing issuer ceilings against accumulated positions on every tick — a cost a static
benchmark never pays. The first version of that benchmark ignored issuer caps and
suitability and "won" by 12 points on an invalid comparison; it was rebuilt to be admissible
before any conclusion was drawn from it. The report prints the deployment figure beside the
excess return so the cause is visible. Brief scoring is on invariants and engineering rigor,
not alpha, so this is reported rather than hidden.

---

## Repository layout

```
├── README.md              this file
├── SUBMISSION.md          technical write-up (8 sections, ≤800 words)
├── Dockerfile             3-stage: builder / runtime / test, non-root
├── requirements.lock      full pinned runtime closure — 6 packages
├── Makefile               convenience wrapper (docker run is authoritative)
├── data/
│   ├── rules/default.yaml         the entire compliance policy, as data
│   ├── rules/suitability.yaml     grade × instrument-tier matrix
│   ├── mandates/clients.yaml      50 generated client mandates
│   └── universe/instruments.yaml  traded instruments + issuers + tiers
├── src/apm/
│   ├── schemas/           mandate, rules, orders, ledger, market (all frozen)
│   ├── kernel/            gate.py (fail-closed), evaluators.py, project.py
│   ├── agents/            analyst, allocator, rebalancer, execution, risk
│   ├── backends/          DecisionBackend: deterministic + cache-backed LLM
│   ├── ledger.py          append-only hash chain, idempotency guard
│   ├── market.py          seeded regime-switching simulator
│   ├── rng.py             SplitMix64 + Xoshiro256** (pinned, not borrowed)
│   ├── research.py        synthetic news corpus with ground truth
│   ├── pipeline.py        run loop
│   ├── metrics.py         CAGR, Sharpe, Sortino, drawdown, compliant benchmark
│   ├── report.py          out/report.md rendered from the ledger
│   ├── stress.py          adversarial injection, unseen books, regimes, scale
│   └── bench.py           benchmark harness
├── tests/                 46 tests, invariant-tagged
└── bench/                 committed benchmark evidence
```

---

## Non-negotiable mandates — how each is met

| Mandate | Implementation |
|---|---|
| **One-command execution** | `docker run --rm yubi-challenge-p5 run` |
| **Strict dependency pinning** | 6 runtime packages, transitive-complete `requirements.lock`, installed `--no-deps` so the resolver cannot acquire anything unpinned |
| **Empirical proof via invariants** | 8 invariants (I1–I9) asserted by `pytest`, including fault injection and Hypothesis property tests |
| **Dynamic & adversarial generalisation** | Clients, rules, universe and suitability are all YAML. No per-client branch, no lookup table. `gen_client_book.py --seed N` produces an unseen book the same code must handle |
| **No hardcoded logic** | Enforcement policy lives in `data/rules/default.yaml`, diffable and reviewable |

---

## Invariants and how they are proven

| ID | Invariant | Proof |
|---|---|---|
| I1 | No violating trade reaches the ledger | `find_breaching_executions()` re-derives from written records, not from the in-memory gate return |
| I3 | No double execution under crash-replay | Idempotency key is content-derived; replay test asserts 0 executions and recorded suppression |
| I4 | One blocking violation rejects the whole batch | Asserted directly — partial application would execute a different trade than the one reviewed |
| I5 | Same config → byte-identical ledger hash | Serial vs concurrent runs compared; also verified **across Windows and Linux containers** |
| I6 | Gate faults ⇒ reject, never approve | Evaluator exception, unknown rule kind, and malformed rule parameter each produce `FAIL_CLOSED` with an empty whitelist |
| I7 | Ledger chain tamper-evident | Tamper, reorder and drop tests each raise `ChainBroken` at the exact index |
| I8 | Suitability verdict matches the declared matrix for every cell | Hypothesis over grade × tier × permission |
| I9 | No execution without a binding approval | `find_orphans()`, plus a constructed bypass that proves the detector fires |

---

## Two things this system does *not* claim

Stated plainly because the boundary is the interesting part:

1. **Not "mathematically impossible".** Enforcement is guaranteed *relative to the
   declared rule set and a complete market snapshot*. Rule **completeness** is a
   human control, reviewed as data. What is machine-guaranteed is that no order
   bypasses a declared rule, and that adding a rule cannot weaken enforcement
   (asserted as monotonicity in `test_adding_a_rule_cannot_widen_permissions`).

2. **Not deterministic *because* an LLM was avoided.** The LLM research backend is
   genuinely nondeterministic. Its *influence* is made deterministic by
   content-addressing every response into a committed cache that the graded path
   replays. The pipeline additionally refuses to construct with a
   non-reproducible backend unless `--allow-nonreproducible-backend` is passed.

---

## Deliberate omissions

No LangGraph, CrewAI, MCP, vector DB, or NumPy. Justified in `SUBMISSION.md` §4:
they add an unpinnable dependency surface and nondeterministic control flow to a
system whose entire value proposition is auditability. Money is integer paise and
weights are basis points, so exact integer arithmetic replaces float accumulation
rather than mitigating it.

## Reference implementations studied

`nautilus_trader` (deterministic event-driven design), `ai-hedge-fund` and
`TradingAgents` (agent role decomposition), `rh-ai-quickstart/portfolio-manager-agent`
(compliance-checking pattern), `MAPIE` (conformal prediction), `Hypothesis`
(property-based invariant testing), `NeMo Guardrails` and `deepeval` (rail taxonomy,
eval-in-CI shape). Architecture and policy are original; none of these are dependencies.
