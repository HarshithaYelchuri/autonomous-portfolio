"""I6 - fail closed.

The claim under test: if the gate itself breaks, the result is *no trades*, never
*all trades* and never an ambiguous "unknown".

This is the invariant most submissions get backwards. A `try/except` around a
policy check that logs and continues is an availability decision masquerading as a
resilience decision, and in a compliance system it is the worst possible default.
"""

from __future__ import annotations

import pytest

from apm.kernel import EVALUATORS, GateContext, evaluate
from apm.schemas.mandate import (
    AllocationCap,
    ClientMandate,
    InstrumentClass,
    InstrumentRiskTier,
    RiskGrade,
    SuitabilityCell,
    SuitabilityMatrix,
    SuitabilityPermission,
)
from apm.schemas.market import Instrument, InstrumentUniverse, MarketSnapshot
from apm.schemas.orders import AccountState, Order, OrderBatch, Side
from apm.schemas.rules import GateOutcome, Rule, RuleKind, RuleSeverity, RuleSet


def _mandate(**kw):
    base = dict(
        account_id="T-1",
        holder_name="Test",
        risk_grade=RiskGrade.AGGRESSIVE,
        onboarding_date="2024-01-01",
        horizon_months=24,
        permitted_classes=(InstrumentClass.LARGE_EQUITY,),
        allocation_caps=(
            AllocationCap(
                instrument_class=InstrumentClass.LARGE_EQUITY, max_weight_bps=10_000
            ),
        ),
        initial_aum_paise=10_000_000,
    )
    base.update(kw)
    return ClientMandate.model_validate(base)


def _ctx():
    inst = Instrument(
        isin="INE000A01036",
        name="X",
        instrument_class=InstrumentClass.LARGE_EQUITY,
        issuer="x_corp",
        risk_tier=InstrumentRiskTier.LOW,
    )
    universe = InstrumentUniverse(
        universe_id="t", as_of="2024-10-01", instruments=(inst,)
    )
    snapshot = MarketSnapshot(
        tick=0,
        trading_date="2024-10-01",
        prices_paise={inst.isin: 500_000},
        prev_close_paise={inst.isin: 500_000},
    )
    state = AccountState(account_id="T-1", tick=0, cash_paise=10_000_000)
    order = Order(
        order_id="o-1",
        account_id="T-1",
        isin=inst.isin,
        instrument_class=inst.instrument_class,
        issuer=inst.issuer,
        risk_tier=inst.risk_tier,
        side=Side.BUY,
        quantity_units=2,
        limit_price_paise=500_000,
        tick=0,
    )
    batch = OrderBatch(account_id="T-1", tick=0, orders=(order,))
    matrix = SuitabilityMatrix(
        cells={
            g: {
                t: SuitabilityCell(permission=SuitabilityPermission.ALLOWED)
                for t in InstrumentRiskTier
            }
            for g in RiskGrade
        }
    )
    return GateContext(
        mandate=_mandate(),
        suitability=matrix,
        universe=universe,
        batch=batch,
        snapshot=snapshot,
        state=state,
    )


def _ruleset(*rules):
    return RuleSet(ruleset_id="t", version="1", rules=rules)


_SIMPLE = Rule(
    rule_id="test.allowlist",
    kind=RuleKind.CLASS_ALLOWLIST,
    severity=RuleSeverity.CRITICAL,
    blocking=True,
    description="test rule",
)


def test_baseline_passes_before_we_start_breaking_things():
    result = evaluate(_ctx(), _ruleset(_SIMPLE))
    assert result.approved is True
    assert result.approved_order_refs == ("o-1",)


@pytest.mark.invariant
def test_evaluator_exception_produces_zero_approvals(monkeypatch):
    """A raising evaluator must yield an empty whitelist, not a partial one."""

    def _boom(ctx, pj, rule):
        raise RuntimeError("simulated evaluator defect")

    monkeypatch.setitem(EVALUATORS, RuleKind.CLASS_ALLOWLIST, _boom)
    result = evaluate(_ctx(), _ruleset(_SIMPLE))

    assert result.outcome is GateOutcome.FAIL_CLOSED
    assert result.approved_order_refs == (), "fail-closed must approve nothing"
    assert result.approved is False
    assert result.fault_reason == "RuntimeError"
    assert any(v.blocking for v in result.violations)


@pytest.mark.invariant
def test_unknown_rule_kind_fails_closed():
    """An enabled rule with no evaluator is a spec defect, not a free pass."""
    rule = Rule(
        rule_id="test.orphan-kind",
        kind=RuleKind.SUITABILITY_TIER,
        severity=RuleSeverity.CRITICAL,
        blocking=True,
        description="rule whose evaluator we are about to delete",
    )
    saved = EVALUATORS[RuleKind.SUITABILITY_TIER]
    try:
        del EVALUATORS[RuleKind.SUITABILITY_TIER]
        result = evaluate(_ctx(), _ruleset(rule))
        assert result.outcome is GateOutcome.FAIL_CLOSED
        assert result.approved_order_refs == ()
    finally:
        EVALUATORS[RuleKind.SUITABILITY_TIER] = saved


@pytest.mark.invariant
def test_malformed_rule_param_fails_closed():
    """A non-integer bps limit is a data error and must stop the batch."""
    rule = Rule(
        rule_id="test.bad-param",
        kind=RuleKind.MAX_WEIGHT_PER_ISSUER,
        severity=RuleSeverity.CRITICAL,
        blocking=True,
        description="limit is a string that cannot be parsed",
        params={"max_weight_bps": "ten percent please"},
    )
    result = evaluate(_ctx(), _ruleset(rule))
    assert result.outcome is GateOutcome.FAIL_CLOSED
    assert result.approved_order_refs == ()


@pytest.mark.invariant
def test_every_rule_kind_has_an_evaluator():
    """Guards against adding an enum member and forgetting the implementation."""
    from apm.kernel import coverage_gap

    assert coverage_gap() == (), f"unimplemented rule kinds: {coverage_gap()}"


@pytest.mark.invariant
def test_adding_a_rule_cannot_widen_permissions():
    """Monotonicity.

    The enforcement set can only shrink as rules are added. This is the property
    that makes "add a rule without a code change" safe to operate, and it is
    straightforward to assert because the approval set is an explicit whitelist.
    """
    ctx = _ctx()
    without = evaluate(ctx, _ruleset(_SIMPLE))

    stricter = _SIMPLE.model_copy(
        update={
            "rule_id": "test.cash-floor",
            "kind": RuleKind.MIN_CASH_FRACTION,
            "params": {"min_cash_bps": 9999},
        }
    )
    with_more = evaluate(ctx, _ruleset(_SIMPLE, stricter))

    assert set(with_more.approved_order_refs).issubset(set(without.approved_order_refs))
    assert with_more.approved_order_refs == ()
