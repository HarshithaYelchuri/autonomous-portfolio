# Submission Header

**Problem:** 5 — Autonomous Portfolio Management System
**Candidate:** Nihith Yelchuri
**Institution & Roll:** VVIT | `<ROLL_NUMBER>`
**GitHub Repository:** `<REPO_URL>`
**Target Commit Hash:** `<COMMIT_SHA>`

## 1. Problem Definition

Continuous autonomous management of 50 portfolios over a simulated two-year horizon,
where the binding requirement is not returns but *zero compliance breaches or unsuitable
trades*. This is an invariant-enforcement problem in portfolio clothing: the
intelligence proposing trades is probabilistic, the constraint is absolute.

## 2. Solution Approach, with Use Case

Overnight the system marks a client's book: HDFC Bank has drifted 180bps above target
while the equity class nears its ceiling, so it wants to rotate into a 91-day T-bill. The
analyst scored factors, the allocator recomputed targets inside *their* mandate, the
rebalancer judged the drift worth trading, execution sized it to lot and cash, and an
independent risk agent checked drawdown. All four agreed. The kernel still refused: the
account's own mandate capped that class below the firm-wide default. Nothing traded.

Trade-off: agents *propose*, a deterministic kernel *disposes*. I gave up end-to-end LLM
elegance for a permission boundary no agent can influence. Rules are tighten-only — a
firm-wide rule may lower a client's ceiling but never raise it, which caught a bug where a
global 1500bps issuer cap silently overrode a conservative client's 800bps.

## 3. User Interface

CLI (`run`, `bench`, `validate`), `bench/report.md`, and a JSONL ledger with per-account
NAV and rejection reasons. Kept minimal: the artefact is provable behaviour.

## 4. System Architecture & Technical Approach

Formulation: a trade is admissible iff it satisfies every declared constraint on the
*projected* post-trade book. Projection values fills at the order's limit price —
conservative for buys and sells alike — so a cleared batch cannot be made violating by an
adverse fill.

Pipeline: seeded regime-switching market → mandates → analyst → allocator → rebalancer →
execution → risk veto → **kernel** → append-only hash-chained ledger.

Money is integer paise, weights basis points; no float enters a hash path. The PRNG is
implemented locally (SplitMix64 + Xoshiro256**) because neither `random` nor NumPy
guarantees cross-version stream stability, which the claim requires.

Rules are declarative YAML over a closed set of 13 evaluator kinds. I rejected
LangGraph/CrewAI/NumPy: they add an unpinnable dependency surface and nondeterministic
control flow to a system whose value *is* auditability. Runtime closure is six packages,
installed `--no-deps`.

## 5. Invariants, Concurrency & Edge Conditions

Guaranteed: no execution lacks a whitelist entry; gate faults resolve to
rejection (`FAIL_CLOSED`, kept distinct from `REJECTED` so a bug cannot masquerade as a
correct refusal); one blocking violation rejects the whole batch; adding a rule cannot
widen permissions.

Concurrency: accounts fold in parallel over immutable state, then commit **serially in
sorted order**. Threads append nothing — otherwise every record hash would depend on OS
scheduling, failing I5 only under load.

Edge cases: unpriceable instruments are refused rather than valued at zero (a stale zero
shrinks NAV and *loosens* every weight ceiling); dust positions that cannot be partially
trimmed are force-exited; and an order mislabelling its own `risk_tier` to evade
suitability is caught — the kernel derives instrument facts from reference data, never
from an agent's assertion.

## 6. Empirical Benchmarks

50 accounts × 504 ticks = 25,200 account-ticks; 14,253 proposals; 9,228 executions;
10,526 illegal batches caught and refused; **0 executed breaches**, 0 orphans, 0
duplicates, 0 fail-closes; 27,913 records. Gate latency p50/p95/p99 =
0.46/1.24/7.31 ms; throughput 425 account-ticks/s; wall 59s (local, 8 threads).
Determinism confirmed by identical ledger head hash across Windows/CPython 3.11.9 and a
Linux `python:3.11-slim` container, with `PYTHONHASHSEED=0` and pinned `requirements.lock`.

## 7. Trade-Off Analysis & Scalability

Measured, not assumed: inside the container 1 thread ran in 143.6s versus 216.4s at 8 —
the workload is CPU-bound under the GIL, so concurrency costs more than it buys. I kept
the parallel path because sorted commit makes it *safe*, and default to 1.

At 10× (500 accounts, 5,040 ticks) the bottleneck is ledger hashing, which scales with
records rather than accounts. Remediation: batch per-tick digests under a Merkle root,
move commits to a checkpointed append-only store, and shard accounts by ruleset digest so
gate evaluation spans processes.

## 8. AI Assistance Audit Log

Claude (via QwenWork) assisted architecture, code and tests; decisions and defense are mine.

**Flawed logic produced:** the agent wrote an idempotency check consulting a non-existent
`out._seen` attribute behind a helper that did nothing — plausible shape, zero effect. It
would pass every happy-path test and silently double-execute on crash-replay, the exact
failure I3 exists to prevent. Diagnosis: my replay test reported 0 suppressions where it
expected N. Fix: made the key set an explicit parameter of the fold (`seen_keys` in,
`new_seen` out) instead of hidden state, so recovery rebuilds it from the ledger. AI writes
convincing *shapes*; only a test aimed at the failure mode separates shape from behaviour.
