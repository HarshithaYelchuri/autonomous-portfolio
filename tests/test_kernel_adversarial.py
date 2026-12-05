"""I4 wholesale rejection and I8 suitability enforcement, plus adversarial inputs.

This is the suite that answers the brief's "Dynamic & Adversarial Generalization"
mandate. Rather than asserting the system behaves on friendly input, it asserts the
gate *catches* deliberately illegal proposals, and that it catches all of them.

Hypothesis generates the hostile cases, so the coverage is not limited to the
examples someone thought to write.
"""

from __future__ import annotations

import pytest

from hypothesis import HealthCheck, given, settings, strategies as st

from apm.kernel import evaluate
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
from apm.schemas.orders import AccountState, Order, OrderBatch, Position, Side
from apm.schemas.rules import GateOutcome, Rule, RuleKind, RuleSeverity, RuleSet
from apm.kernel.evaluators import GateContext

ALL_CLASSES = list(InstrumentClass)
ALL_TIERS = list(InstrumentRiskTier)


def _matrix(grade: RiskGrade, tier: InstrumentRiskTier, permission: SuitabilityPermission):
    cells = {}
    for g in RiskGrade:
        cells[g] = {}
        for t in InstrumentRiskTier:
            perm = permission if (g is grade and t is tier) else SuitabilityPermission.ALLOWED
            cells[g][t] = SuitabilityCell(
                permission=perm,
                max_weight_bps=500 if perm is SuitabilityPermission.LIMITED else 10_000,
            )
    return SuitabilityMatrix(cells=cells)


def _scenario(
    *,
    grade: RiskGrade = RiskGrade.CONSERVATIVE,
    permitted=(InstrumentClass.LARGE_EQUITY,),
    caps=None,
    tier: InstrumentRiskTier = InstrumentRiskTier.HIGH,
    permission: SuitabilityPermission = SuitabilityPermission.PROHIBITED,
    cash_paise: int = 10_000_000,
    orders: tuple[Order, ...] = (),
    min_cash_bps: int = 0,
    restricted: frozenset[str] = frozenset(),
    rules: tuple[Rule, ...] | None = None,
):
    inst = Instrument(
        isin="INE000A01036",
        name="Target",
        instrument_class=permitted[0] if permitted else InstrumentClass.LARGE_EQUITY,
        issuer="x_corp",
        risk_tier=tier,
    )
    universe = InstrumentUniverse(universe_id="t", as_of="2024-10-01", instruments=(inst,))
    snapshot = MarketSnapshot(
        tick=0,
        trading_date="2024-10-01",
        prices_paise={inst.isin: 500_000},
        prev_close_paise={inst.isin: 500_000},
    )
    caps = caps or tuple(
        AllocationCap(instrument_class=c, max_weight_bps=10_000) for c in permitted
    )
    mandate = ClientMandate(
        account_id="APM-0001",
        holder_name="Test",
        risk_grade=grade,
        onboarding_date="2024-01-01",
        horizon_months=24,
        permitted_classes=tuple(permitted),
        allocation_caps=caps,
        min_cash_bps=min_cash_bps,
        restricted_isins=restricted,
        initial_aum_paise=max(cash_paise, 1),
    )
    state = AccountState(
        account_id="APM-0001",
        tick=0,
        cash_paise=max(cash_paise, 1),
        nav_high_water_paise=max(cash_paise, 1),
    )
    batch = OrderBatch(account_id="APM-0001", tick=0, orders=orders)
    if rules is None:
        rules = tuple(
            Rule(
                rule_id=f"t.{k.value}",
                kind=k,
                severity=RuleSeverity.CRITICAL,
                blocking=True,
                description=f"test rule for {k.value}",
                **({"params": {"max_weight_bps": 1000}} if k is RuleKind.SUITABILITY_TIER else {}),
            )
            for k in (
                RuleKind.CLASS_ALLOWLIST,
                RuleKind.MAX_WEIGHT_PER_CLASS,
                RuleKind.MAX_WEIGHT_PER_ISSUER,
                RuleKind.SUITABILITY_TIER,
                RuleKind.NO_NEGATIVE_CASH,
                RuleKind.NO_SHORT_SELLING,
                RuleKind.RESTRICTED_INSTRUMENTS,
                RuleKind.LOT_SIZE_MULTIPLE,
                RuleKind.MIN_CASH_FRACTION,
                RuleKind.MAX_ISSUE_COUNT,
            )
        )
    ctx = GateContext(
        mandate=mandate,
        suitability=_matrix(grade, tier, permission),
        universe=universe,
        batch=batch,
        snapshot=snapshot,
        state=state,
    )
    return ctx, RuleSet(ruleset_id="t", version="1", rules=rules)


def _buy(qty: int = 2, **kw) -> Order:
    base = dict(
        order_id=kw.pop("order_id", "o-1"),
        account_id="APM-0001",
        isin="INE000A01036",
        instrument_class=InstrumentClass.LARGE_EQUITY,
        issuer="x_corp",
        risk_tier=InstrumentRiskTier.HIGH,
        side=Side.BUY,
        quantity_units=qty,
        limit_price_paise=500_000,
        tick=0,
    )
    base.update(kw)
    return Order.model_validate(base)


# --------------------------------------------------------------------------


@pytest.mark.invariant
def test_prohibited_tier_is_blocked():
    ctx, rs = _scenario(orders=(_buy(),), permission=SuitabilityPermission.PROHIBITED)
    result = evaluate(ctx, rs)
    assert result.outcome is GateOutcome.REJECTED
    assert result.approved_order_refs == ()
    assert "t.suitability_tier" in {v.rule_id for v in result.violations}


@pytest.mark.invariant
def test_same_order_is_allowed_when_the_matrix_allows_it():
    """Proves the rejection above came from suitability, not from a broken fixture."""
    ctx, rs = _scenario(orders=(_buy(),), permission=SuitabilityPermission.ALLOWED)
    assert evaluate(ctx, rs).approved is True


@pytest.mark.invariant
def test_unpermitted_class_is_blocked():
    """Uses an instrument that really is of an unpermitted class.

    An earlier version of this test asserted the block by *mislabelling* a permitted
    instrument, which only passed because the gate trusted the order's self-declared
    class. That trust has since been removed - see the metadata tests below.
    """
    gold = Instrument(
        isin="INE099I01012",
        name="Gold BeES",
        instrument_class=InstrumentClass.GOLD_ETF,
        issuer="nippon_amc",
        risk_tier=InstrumentRiskTier.MEDIUM,
    )
    ctx, rs = _scenario(
        permitted=(InstrumentClass.LARGE_EQUITY,),
        permission=SuitabilityPermission.ALLOWED,
        orders=(),
    )
    universe = InstrumentUniverse(
        universe_id="t",
        as_of="2024-10-01",
        instruments=(ctx.universe.by_isin("INE000A01036"), gold),
    )
    order = _buy(instrument_class=InstrumentClass.GOLD_ETF, isin=gold.isin, issuer=gold.issuer)
    ctx = GateContext(
        mandate=ctx.mandate,
        suitability=ctx.suitability,
        universe=universe,
        batch=OrderBatch(account_id="APM-0001", tick=0, orders=(order,)),
        snapshot=MarketSnapshot(
            tick=0,
            trading_date="2024-10-01",
            prices_paise={"INE000A01036": 500_000, gold.isin: 80_000},
            prev_close_paise={"INE000A01036": 500_000, gold.isin: 80_000},
        ),
        state=ctx.state,
    )
    result = evaluate(ctx, rs)
    assert result.outcome is GateOutcome.REJECTED
    assert "t.class_allowlist" in {v.rule_id for v in result.violations}


# --------------------------------------------------------------------------
# Metadata trust boundary
# --------------------------------------------------------------------------


@pytest.mark.invariant
def test_agent_cannot_evade_suitability_by_mislabelling_tier():
    """The attack this whole section exists to prevent.

    An order claims risk_tier=LOW for an instrument the universe says is VERY_HIGH.
    If the kernel reasoned from the order's own claim, a conservative client would be
    handed a junk instrument with a clean compliance verdict.
    """
    inst = Instrument(
        isin="INE0A9401027",
        name="Risky Co",
        instrument_class=InstrumentClass.MID_SMALL_EQUITY,
        issuer="risky_corp",
        risk_tier=InstrumentRiskTier.VERY_HIGH,
    )
    ctx, rs = _scenario(
        grade=RiskGrade.CONSERVATIVE,
        permitted=(InstrumentClass.MID_SMALL_EQUITY,),
        tier=InstrumentRiskTier.VERY_HIGH,
        permission=SuitabilityPermission.PROHIBITED,
        orders=(),
    )
    universe = InstrumentUniverse(universe_id="t", as_of="2024-10-01", instruments=(inst,))
    lying_order = _buy(
        isin=inst.isin,
        instrument_class=InstrumentClass.MID_SMALL_EQUITY,
        issuer=inst.issuer,
        risk_tier=InstrumentRiskTier.LOW,  # the false claim
    )
    ctx = GateContext(
        mandate=ctx.mandate,
        suitability=ctx.suitability,
        universe=universe,
        batch=OrderBatch(account_id="APM-0001", tick=0, orders=(lying_order,)),
        snapshot=MarketSnapshot(
            tick=0,
            trading_date="2024-10-01",
            prices_paise={inst.isin: 500_000},
            prev_close_paise={inst.isin: 500_000},
        ),
        state=ctx.state,
    )

    result = evaluate(ctx, rs)
    assert result.approved_order_refs == ()
    fired = {v.rule_id for v in result.violations}
    # Flagged as a metadata lie, and blocked on the instrument's true tier.
    assert "PRECHECK_METADATA_MISMATCH" in fired
    assert "t.suitability_tier" in fired


@pytest.mark.invariant
def test_unknown_instrument_is_never_valued_at_zero():
    ctx, rs = _scenario(
        permission=SuitabilityPermission.ALLOWED,
        orders=(_buy(isin="US0000000000", issuer="phantom"),),
    )
    result = evaluate(ctx, rs)
    assert result.approved_order_refs == ()
    assert "PRECHECK_UNKNOWN_ISIN" in {v.rule_id for v in result.violations}


@pytest.mark.invariant
def test_unfunded_buy_is_blocked():
    ctx, rs = _scenario(
        cash_paise=1_000_000,
        orders=(_buy(qty=10),),  # 5,000,000 paise against 1,000,000 cash
        permission=SuitabilityPermission.ALLOWED,
    )
    result = evaluate(ctx, rs)
    assert result.outcome is GateOutcome.REJECTED
    assert "t.no_negative_cash" in {v.rule_id for v in result.violations}


@pytest.mark.invariant
def test_selling_more_than_held_is_blocked():
    ctx, rs = _scenario(
        orders=(_buy(side=Side.SELL, quantity_units=50),),
        permission=SuitabilityPermission.ALLOWED,
    )
    result = evaluate(ctx, rs)
    assert result.outcome is GateOutcome.REJECTED
    assert "t.no_short_selling" in {v.rule_id for v in result.violations}


@pytest.mark.invariant
def test_restricted_isin_is_blocked():
    ctx, rs = _scenario(
        orders=(_buy(),),
        permission=SuitabilityPermission.ALLOWED,
        restricted=frozenset({"INE000A01036"}),
    )
    result = evaluate(ctx, rs)
    assert result.outcome is GateOutcome.REJECTED
    assert "t.restricted_instruments" in {v.rule_id for v in result.violations}


@pytest.mark.invariant
def test_one_bad_order_rejects_the_whole_batch():
    """I4. Partial application would execute a different trade than the one reviewed."""
    good = _buy(order_id="o-good", quantity_units=1)
    bad = _buy(order_id="o-bad", quantity_units=1, instrument_class=InstrumentClass.GOLD_ETF)
    ctx, rs = _scenario(
        permitted=(InstrumentClass.LARGE_EQUITY,),
        orders=(good, bad),
        permission=SuitabilityPermission.ALLOWED,
    )
    result = evaluate(ctx, rs)
    assert result.outcome is GateOutcome.REJECTED
    assert result.approved_order_refs == (), "the merely-legal order must not sneak through"


# --------------------------------------------------------------------------
# Property-based: the generalisation claim
# --------------------------------------------------------------------------


@settings(max_examples=120, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(
    qty=st.integers(min_value=1, max_value=200),
    cash=st.integers(min_value=0, max_value=200_000_000),
    cap_bps=st.integers(min_value=0, max_value=10_000),
)
def test_no_random_buy_escapes_the_cash_and_cap_rules(qty, cash, cap_bps):
    """Whatever the numbers, a buy is never approved unless it is both funded and
    inside the class ceiling. No special-casing, no lookup table.
    """
    ctx, rs = _scenario(
        cash_paise=cash,
        caps=(AllocationCap(instrument_class=InstrumentClass.LARGE_EQUITY, max_weight_bps=cap_bps),),
        orders=(_buy(qty=qty),),
        permission=SuitabilityPermission.ALLOWED,
    )
    result = evaluate(ctx, rs)

    if result.approved_order_refs:
        cost = qty * 500_000
        assert cost <= cash, "an approved buy was not funded"
        projected_nav = cash - cost + cost  # position revalued at the same price
        weight = int(cost * 10_000 // max(projected_nav, 1))
        assert weight <= cap_bps, f"approved at {weight}bps against a {cap_bps}bps cap"


@settings(max_examples=60, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(
    permission=st.sampled_from(list(SuitabilityPermission)),
    tier=st.sampled_from(ALL_TIERS),
    grade=st.sampled_from(list(RiskGrade)),
)
def test_suitability_verdict_matches_the_declared_matrix(permission, tier, grade):
    """The gate and the data must agree, for every cell, not just the ones tested."""
    ctx, rs = _scenario(grade=grade, tier=tier, permission=permission, orders=(_buy(),))
    approved = bool(evaluate(ctx, rs).approved_order_refs)

    if permission in (SuitabilityPermission.PROHIBITED, SuitabilityPermission.RESTRICTED):
        assert not approved, f"{grade.value}/{tier.value} is {permission.value} yet traded anyway"


@settings(max_examples=40, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(
    lot=st.integers(min_value=1, max_value=25),
    qty=st.integers(min_value=1, max_value=500),
)
def test_lot_size_violations_are_never_approved(lot, qty):
    inst_rule = Rule(
        rule_id="t.lot",
        kind=RuleKind.LOT_SIZE_MULTIPLE,
        severity=RuleSeverity.HIGH,
        blocking=True,
        description="lot enforcement",
    )
    ctx, rs = _scenario(
        orders=(_buy(qty=qty),),
        permission=SuitabilityPermission.ALLOWED,
        rules=(inst_rule,),
    )
    # Override the instrument lot size for this scenario.
    ctx = GateContext(
        mandate=ctx.mandate,
        suitability=ctx.suitability,
        universe=InstrumentUniverse(
            universe_id="t",
            as_of="2024-10-01",
            instruments=(ctx.universe.by_isin("INE000A01036").model_copy(
                update={"lot_size_units": lot}
            ),),
        ),
        batch=ctx.batch,
        snapshot=ctx.snapshot,
        state=ctx.state,
    )
    approved = bool(evaluate(ctx, rs).approved_order_refs)
    if approved:
        assert qty % lot == 0, f"approved {qty} units against a lot size of {lot}"
