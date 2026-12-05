"""The compliance gate.

This module is the only place in the system that can turn a proposal into a
permission. It is deliberately small, has no I/O, and never raises.

The contract, stated precisely:

* Pure function of ``GateContext`` and ``RuleSet``. No clock, no network, no
  module state, no randomness.
* Returns ``GateResult``. ``approved_order_refs`` is a **whitelist**: absence means
  do not execute. There is no "rejected list" for a caller to forget to check.
* Any exception - a malformed rule parameter, an unknown rule kind, a bug in an
  evaluator - produces ``GateOutcome.FAIL_CLOSED`` with an empty approval set.
  Faulting is refusing, never deferring.
* Wholesale rejection. One blocking violation rejects the entire batch, including
  the orders that were individually fine. Partial application is where a batch
  becomes a different trade than the one that was reviewed.

The one thing this does NOT claim: that the declared rules are a *complete*
description of suitability. Rule completeness is a human control, reviewed as
data. What is machine-guaranteed is that no order can bypass the rules that do
exist, and that adding a rule cannot weaken enforcement.
"""

from __future__ import annotations

from dataclasses import replace

from ..schemas.rules import (
    GateOutcome,
    GateResult,
    RuleKind,
    RuleSeverity,
    RuleSet,
    Violation,
)
from .evaluators import EVALUATORS, GateContext
from .project import canonicalise_batch, precheck_violations, project


def _replace_batch(ctx: GateContext, batch):
    """GateContext is frozen, so rebinding the canonicalised batch is explicit."""
    return replace(ctx, batch=batch)


def evaluate(
    ctx: GateContext,
    ruleset: RuleSet,
    *,
    ruleset_digest: str | None = None,
) -> GateResult:
    """Evaluate one account's batch against the active rule set.

    ``ruleset_digest`` lets the caller supply a digest it has already computed. The
    ruleset is immutable for the life of a run, so re-deriving its SHA-256 on every
    call is pure waste - and it was not theoretical: recomputing it across 25,200
    evaluations was the single largest cost in the whole simulation.
    """
    batch = ctx.batch
    account_id = batch.account_id
    tick = batch.tick

    try:
        digest = ruleset_digest if ruleset_digest is not None else ruleset.digest()
        violations: list[Violation] = []

        # Metadata truthing must happen BEFORE any rule sees the batch, otherwise a
        # mislabelled order is evaluated against the class and tier it claimed.
        batch, mismatches = canonicalise_batch(batch, ctx.universe)
        ctx = _replace_batch(ctx, batch)

        for ref, field_name, declared, actual in sorted(mismatches):
            violations.append(
                Violation(
                    rule_id="PRECHECK_METADATA_MISMATCH",
                    kind=RuleKind.CLASS_ALLOWLIST,
                    severity=RuleSeverity.CRITICAL,
                    blocking=True,
                    account_id=account_id,
                    tick=tick,
                    detail=(
                        f"order {ref} declared {field_name}={declared} but reference data "
                        f"says {actual}; agents do not get to describe the instruments"
                    ),
                    order_ref=ref,
                )
            )

        violations.extend(
            precheck_violations(account_id, tick, batch, ctx.snapshot, ctx.universe)
        )

        pj = project(ctx.state, batch, ctx.snapshot)

        evaluated: list[str] = []
        for rule in sorted(ruleset.active(), key=lambda r: r.rule_id):
            evaluator = EVALUATORS.get(rule.kind)
            if evaluator is None:
                # An enabled rule we cannot evaluate is a spec defect, not a
                # pass. Raise so the outer handler converts it to fail-closed.
                raise LookupError(f"no evaluator registered for rule kind {rule.kind.value}")
            evaluated.append(rule.rule_id)
            violations.extend(evaluator(ctx, pj, rule))

        blocking = [v for v in violations if v.blocking]
        refs = tuple(sorted(o.order_id for o in batch.orders))

        if blocking:
            return GateResult(
                outcome=GateOutcome.REJECTED,
                account_id=account_id,
                tick=tick,
                approved_order_refs=(),
                violations=tuple(violations),
                evaluated_rule_ids=tuple(evaluated),
                ruleset_digest=digest,
            )

        return GateResult(
            outcome=GateOutcome.APPROVED,
            account_id=account_id,
            tick=tick,
            approved_order_refs=refs,
            violations=tuple(violations),
            evaluated_rule_ids=tuple(evaluated),
            ruleset_digest=digest,
        )

    except Exception as exc:  # noqa: BLE001 - fail closed is the whole point
        return GateResult(
            outcome=GateOutcome.FAIL_CLOSED,
            account_id=account_id,
            tick=tick,
            approved_order_refs=(),
            violations=(
                Violation(
                    rule_id="KERNEL_FAULT",
                    kind=RuleKind.CLASS_ALLOWLIST,
                    severity=RuleSeverity.CRITICAL,
                    blocking=True,
                    account_id=account_id,
                    tick=tick,
                    detail=f"gate faulted; refusing batch: {type(exc).__name__}: {exc}",
                ),
            ),
            evaluated_rule_ids=(),
            ruleset_digest="",
            fault_reason=type(exc).__name__,
        )


def coverage_gap() -> tuple[RuleKind, ...]:
    """Rule kinds with no evaluator. Asserted empty in the test suite."""
    return tuple(k for k in RuleKind if k not in EVALUATORS)
