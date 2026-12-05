# Submission Header

**Problem:** 5 — Autonomous Portfolio Management System
**Candidate:** Harshitha Yelchuri
**Institution & Roll:** VIT-AP UNIVERSITY (VELLORE INSTITUTE OF TECHNOLOGY-AMARAVATI) | 23BCE20135
**GitHub Repository:** https://github.com/HarshithaYelchuri/autonomous-portfolio
**Target Commit Hash:** 40c9913ba57c57b9bb2c53595bac1bb6ee363d8a

## 1. Problem Definition

Continuous autonomous management of 50 portfolios over a simulated two-year horizon, where
the binding requirement is not returns but *zero compliance breaches or unsuitable trades*.
This is an invariant-enforcement problem in portfolio clothing: the proposer is
probabilistic, the constraint is absolute.

## 2. Solution Approach, with Use Case

Overnight a book is marked: HDFC Bank drifted 180bps above target while the equity class
nears its ceiling, so the system wants to rotate into a 91-day T-bill. Analyst, allocator,
rebalancer, execution and an independent risk agent all cleared it. The kernel refused — the
account's own mandate capped that class below the firm-wide default. Nothing traded.

Trade-off: agents *propose*, a deterministic kernel *disposes*. I gave up end-to-end LLM
elegance for a permission boundary no agent can influence. Rules are tighten-only — a
firm-wide rule may lower a client's ceiling but never raise it, which caught a bug where a
global 1500bps issuer cap silently overrode a conservative client's 800bps.

## 3. User Interface

CLI (`run`, `bench`, `stress`, `report`, `validate`) writing `out/report.md`. The report
renders *from the audit trail*, so it cannot disagree with evidence.

## 4. System Architecture & Technical Approach

A trade is admissible iff it satisfies every declared constraint on the *projected*
post-trade book. Projection values fills at the order's limit price — conservative for buys
and sells alike — so a cleared batch cannot be made violating by an adverse fill.

Pipeline: seeded regime-switching market → mandates → analyst → allocator → rebalancer →
execution → risk veto → **kernel** → append-only hash-chained ledger.

Money is integer paise, weights basis points; no float enters a hash path. The PRNG is local
(SplitMix64 + Xoshiro256**) because neither `random` nor NumPy guarantees cross-version
stream stability, which the claim requires. Rules are declarative YAML over a closed set of
13 evaluator kinds. I rejected LangGraph/CrewAI/NumPy: they add an unpinnable dependency
surface and nondeterministic control flow to a system whose value *is* auditability.

## 5. Invariants, Concurrency & Edge Conditions

Guaranteed: no execution lacks a whitelist entry; gate faults resolve to rejection
(`FAIL_CLOSED`, kept distinct from `REJECTED` so a bug cannot masquerade as a correct
refusal); one blocking violation rejects the whole batch; adding a rule cannot widen
permissions.

Concurrency: accounts fold in parallel over immutable state, then commit **serially in
sorted order**. Threads append nothing — otherwise every record hash would depend on OS
scheduling, failing I5 only under load.

Edge cases: unpriceable instruments are refused rather than valued at zero, since a stale
zero shrinks NAV and *loosens* every ceiling; a zero target forces a full exit, because
band-gating an exit deadlocks the issue slot; and an order mislabelling its own `risk_tier`
is caught — the kernel derives instrument facts from reference data, not an agent's claim.

## 6. Empirical Benchmarks

50 accounts × 504 ticks = 25,200 account-ticks; 11,309 proposals; 11,959 executions; 8,151
illegal batches refused; **0 executed breaches**, 0 orphans, 0 duplicates, 0 fail-closes;
23,270 records. Gate latency p50/p95/p99 = 0.62/1.98/3.59 ms; 304 account-ticks/s; wall 83s.
Identical ledger head hash across Windows/CPython 3.11.9 and a Linux `python:3.11-slim`
container.

Adversarial: 12,880 injected illegal orders across 8 categories — **100% caught**; an unseen
book (seed 9999), forced crash/rate-spike/recovery regimes, and 250 accounts × 252 ticks all
return 0 breaches.

Performance: +8.7% against a *mandate-compliant* equal-weight benchmark's +20.2%, with only
51% of NAV deployed. That gap is cash drag from enforcing issuer ceilings against accumulated
positions every tick — not a signal-quality claim, so the report prints deployment beside it.

## 7. Trade-Off Analysis & Scalability

Measured: inside the container 1 thread ran in 143.6s versus 216.4s at 8 — CPU-bound under
the GIL, so concurrency costs more than it buys. I kept the parallel path because sorted
commit makes it safe, and default to 1.

At 10× the bottleneck is ledger hashing, scaling with records not accounts. Remediation:
batch per-tick digests under a Merkle root, move commits to a checkpointed append-only store,
and shard accounts by ruleset digest so gate evaluation spans processes.

## 8. AI Assistance Audit Log

Claude (via QwenWork) assisted architecture, code and tests; decisions and defense are mine.

**Flawed logic produced:** an idempotency check consulted a non-existent `out._seen`
attribute behind a helper that did nothing — plausible shape, zero effect. It would pass every
happy-path test and silently double-execute on crash-replay, the exact failure I3 prevents.
Diagnosis: my replay test reported 0 suppressions where it expected N. Fix: made the key set
an explicit parameter of the fold, so recovery rebuilds it from the ledger. AI writes
convincing *shapes*; only a test aimed at the failure mode separates shape from behaviour.
