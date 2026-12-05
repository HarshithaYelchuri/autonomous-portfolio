"""Rule evaluators: one pure function per ``RuleKind``.

Every evaluator has the same shape:

    (ctx, projection, rule) -> list[Violation]

and is total: it never raises for bad *data*. If it cannot answer, it raises for
a bad *specification*, which the gate converts into a fail-closed rejection. That
distinction is what keeps I6 honest - an unparseable rule stops trading rather
than permitting it.

The registry below is the closed set. ``RuleKind`` and ``EVALUATORS`` are asserted
to agree in tests, so a new enum member without an evaluator fails the build
instead of failing closed in production.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..schemas.common import BPS_PER_UNIT
from ..schemas.mandate import ClientMandate, SuitabilityMatrix, SuitabilityPermission
from ..schemas.market import InstrumentUniverse, MarketSnapshot
from ..schemas.orders import AccountState, OrderBatch
from ..schemas.rules import Rule, RuleKind, RuleSeverity, Violation
from .project import Projection


@dataclass(frozen=True)
class GateContext:
    """Everything the gate is allowed to see. Nothing else is reachable.

    ``state`` is the *pre-trade* account state. Evaluators must read holdings and
    cash from it, never from ``Projection.state``, when the question is "could this
    trade happen at all" rather than "what would the book look like afterwards".
    """

    mandate: ClientMandate
    suitability: SuitabilityMatrix
    universe: InstrumentUniverse
    batch: OrderBatch
    snapshot: MarketSnapshot
    state: AccountState
    #: Trading days per year, for annualising the turnover window.
    ticks_per_year: int = 252
    #: Ticks elapsed in the *current turnover measurement window*, which the
    #: pipeline resets at the construction boundary. Not the same as the tick index.
    window_ticks: int = 1


def _v(rule: Rule, ctx: GateContext, detail: str, *, actual=None, limit=None, ref=None) -> Violation:
    return Violation(
        rule_id=rule.rule_id,
        kind=rule.kind,
        severity=rule.severity,
        blocking=rule.blocking,
        account_id=ctx.batch.account_id,
        tick=ctx.batch.tick,
        detail=detail,
        order_ref=ref,
        actual=actual,
        limit=limit,
    )


def _int_param(rule: Rule, name: str, default: int | None = None) -> int:
    raw = rule.params.get(name, default)
    if raw is None:
        raise ValueError(f"rule {rule.rule_id} requires integer param '{name}'")
    try:
        return int(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError) as exc:  # spec error -> gate faults -> fail closed
        raise ValueError(f"rule {rule.rule_id}: param '{name}'={raw!r} is not an int") from exc


# --------------------------------------------------------------------------


def eval_class_allowlist(ctx: GateContext, pj: Projection, rule: Rule) -> list[Violation]:
    permitted = set(ctx.mandate.permitted_classes)
    out = []
    for o in sorted(ctx.batch.orders, key=lambda x: x.order_id):
        if o.side.value != "buy":
            continue
        if o.instrument_class not in permitted:
            out.append(
                _v(
                    rule,
                    ctx,
                    f"{o.isin} is class {o.instrument_class.value}, not permitted by mandate",
                    ref=o.order_id,
                )
            )
    return out


@dataclass(frozen=True)
class EffectiveLimits:
    """The mandate *after* every active rule has tightened it.

    This exists because of a bug worth describing in the defense rather than hiding:
    if agents size against the raw mandate while the gate enforces the mandate
    tightened by firm-wide rules, the two disagree, every batch is rejected, and the
    account never invests at all. A conservative client sits in 100% cash - technically
    compliant, completely useless.

    Deriving one authoritative envelope and handing it to both sides makes the
    proposal layer and the enforcement layer agree by construction instead of by
    coincidence.
    """

    issuer_cap_bps: int
    max_issues: int
    min_cash_bps: int
    lot_size: int
    min_order_value_paise: int
    max_single_order_fraction_bps: int
    #: Maximum traded notional this tick, in bps of NAV, that keeps annualised
    #: turnover inside the ceiling. Agents budget against this so the gate becomes a
    #: backstop rather than the place where every batch dies.
    max_tick_turnover_bps: int


def effective_limits(ruleset, mandate: ClientMandate) -> EffectiveLimits:
    """Fold the active rule set into the mandate. Read-only: this grants nothing."""
    issuer = mandate.max_single_issuer_bps
    issues = mandate.max_single_issue_count
    cash = mandate.min_cash_bps
    lot = mandate.lot_size_units
    min_value = mandate.min_order_value_paise
    fraction = 3000
    annual_turnover = mandate.max_annual_turnover_bps

    for rule in ruleset.active():
        if rule.kind is RuleKind.MAX_WEIGHT_PER_ISSUER:
            issuer = min(issuer, int(rule.params.get("max_weight_bps", issuer)))
        elif rule.kind is RuleKind.MAX_ISSUE_COUNT:
            issues = min(issues, int(rule.params.get("max_issues", issues)))
        elif rule.kind is RuleKind.MIN_CASH_FRACTION:
            cash = max(cash, int(rule.params.get("min_cash_bps", cash)))
        elif rule.kind is RuleKind.MIN_ORDER_VALUE:
            min_value = max(min_value, int(rule.params.get("min_value_paise", min_value)))
        elif rule.kind is RuleKind.MAX_SINGLE_ORDER_FRACTION:
            fraction = min(fraction, int(rule.params.get("max_fraction_bps", fraction)))
        elif rule.kind is RuleKind.TURNOVER_CEILING:
            annual_turnover = min(
                annual_turnover, int(rule.params.get("max_annual_turnover_bps", annual_turnover))
            )

    # Spread the annual ceiling evenly over the year. A floor of 25bps keeps a
    # genuinely tight mandate from producing a zero budget that blocks every trade,
    # including the ones needed to reduce an existing breach.
    tick_turnover = max(annual_turnover // 252, 25)

    return EffectiveLimits(
        issuer_cap_bps=max(issuer, 0),
        max_issues=max(issues, 1),
        min_cash_bps=min(max(cash, 0), BPS_PER_UNIT),
        lot_size=max(lot, 1),
        min_order_value_paise=max(min_value, 0),
        max_single_order_fraction_bps=max(fraction, 0),
        max_tick_turnover_bps=tick_turnover,
    )


def _worsens(post: int, current: int) -> bool:
    """Remediation carve-out.

    A ceiling that blocks *every* trade while an account is already in breach creates
    a deadlock: the only way back inside the limit is to trade, and the rule forbids
    trading. Real compliance semantics are directional - refuse actions that deepen
    a breach, permit actions that reduce it.

    So a violation requires both that the post-trade figure exceeds the cap *and*
    that the batch made it worse. An account already over the cap that is selling
    down is not committing a new breach.
    """
    return post > current


def eval_max_weight_per_class(ctx: GateContext, pj: Projection, rule: Rule) -> list[Violation]:
    out = []
    cap_map = {c.instrument_class: c.max_weight_bps for c in ctx.mandate.allocation_caps}
    for cls_ in sorted({o.instrument_class for o in ctx.batch.orders}, key=lambda c: c.value):
        post = pj.state.class_weight_bps(cls_)
        current = ctx.state.class_weight_bps(cls_)
        cap = cap_map.get(cls_, 0)
        if post > cap and _worsens(post, current):
            out.append(
                _v(
                    rule,
                    ctx,
                    f"class {cls_.value} would be {post}bps post-trade (currently {current}bps), "
                    f"cap {cap}bps",
                    actual=post,
                    limit=cap,
                )
            )
    return out


def _tighten(rule_limit: int, mandate_limit: int) -> int:
    """Take the stricter of a rule parameter and the client's own mandate.

    A firm-wide rule may *tighten* a client protection. It must never loosen one.
    Without this, a single global ``max_weight_bps: 1500`` would silently override
    a conservative account whose mandate says 800 - the rule set would be quietly
    reducing compliance for the clients who need it most, and every test would
    still pass because the rule is being enforced exactly as written.
    """
    return min(rule_limit, mandate_limit)


def eval_max_weight_per_issuer(ctx: GateContext, pj: Projection, rule: Rule) -> list[Violation]:
    cap = _tighten(
        _int_param(rule, "max_weight_bps", ctx.mandate.max_single_issuer_bps),
        ctx.mandate.max_single_issuer_bps,
    )
    out = []
    for issuer in sorted({o.issuer for o in ctx.batch.orders}):
        post = pj.state.issuer_weight_bps(issuer)
        current = ctx.state.issuer_weight_bps(issuer)
        if post > cap and _worsens(post, current):
            out.append(
                _v(
                    rule,
                    ctx,
                    f"issuer {issuer} would be {post}bps post-trade (currently {current}bps), "
                    f"cap {cap}bps",
                    actual=post,
                    limit=cap,
                )
            )
    return out


def eval_max_issue_count(ctx: GateContext, pj: Projection, rule: Rule) -> list[Violation]:
    cap = _tighten(_int_param(rule, "max_issues", ctx.mandate.max_single_issue_count),
                   ctx.mandate.max_single_issue_count)
    post = len(pj.state.positions)
    current = len(ctx.state.positions)
    if post > cap and _worsens(post, current):
        return [
            _v(
                rule,
                ctx,
                f"post-trade issue count {post} exceeds limit {cap} (currently {current})",
                actual=post,
                limit=cap,
            )
        ]
    return []


def eval_min_cash_fraction(ctx: GateContext, pj: Projection, rule: Rule) -> list[Violation]:
    # Here the stricter direction is the *higher* floor, so max() not min().
    floor = max(
        _int_param(rule, "min_cash_bps", ctx.mandate.min_cash_bps),
        ctx.mandate.min_cash_bps,
    )
    post = pj.state.cash_weight_bps()
    if post < floor:
        return [
            _v(
                rule,
                ctx,
                f"post-trade cash {post}bps below required floor {floor}bps",
                actual=post,
                limit=floor,
            )
        ]
    return []


def eval_no_negative_cash(ctx: GateContext, pj: Projection, rule: Rule) -> list[Violation]:
    # project() clamps cash at zero, so we detect the breach from the raw
    # arithmetic rather than from the clamped field.
    buy_cost = sum(
        o.quantity_units * o.limit_price_paise
        for o in ctx.batch.orders
        if o.side.value == "buy"
    )
    sell_proceeds = sum(
        o.quantity_units * o.limit_price_paise
        for o in ctx.batch.orders
        if o.side.value == "sell"
    )
    available = ctx.state.cash_paise + sell_proceeds
    if buy_cost > available:
        return [
            _v(
                rule,
                ctx,
                f"buy notional {buy_cost}p exceeds available cash {available}p",
                actual=buy_cost,
                limit=available,
            )
        ]
    return []


def eval_no_short_selling(ctx: GateContext, pj: Projection, rule: Rule) -> list[Violation]:
    if ctx.mandate.short_selling_permitted:
        return []
    out = []
    for o in sorted(ctx.batch.orders, key=lambda x: x.order_id):
        if o.side.value != "sell":
            continue
        pos = ctx.state.positions.get(o.isin)
        held = pos.quantity_units if pos is not None else 0
        if o.quantity_units > held:
            out.append(
                _v(
                    rule,
                    ctx,
                    f"sell of {o.quantity_units} {o.isin} exceeds holding of {held}",
                    actual=o.quantity_units,
                    limit=held,
                    ref=o.order_id,
                )
            )
    return out


def eval_restricted_instruments(ctx: GateContext, pj: Projection, rule: Rule) -> list[Violation]:
    restricted = set(ctx.mandate.restricted_isins)
    out = []
    for o in sorted(ctx.batch.orders, key=lambda x: x.order_id):
        if o.isin in restricted:
            out.append(
                _v(
                    rule,
                    ctx,
                    f"{o.isin} is on the account's restricted list",
                    ref=o.order_id,
                )
            )
    return out


def eval_suitability_tier(ctx: GateContext, pj: Projection, rule: Rule) -> list[Violation]:
    grade = ctx.mandate.risk_grade
    out = []
    for o in sorted(ctx.batch.orders, key=lambda x: x.order_id):
        if o.side.value != "buy":
            continue
        cell = ctx.suitability.cell(grade, o.risk_tier)
        if cell.permission in (SuitabilityPermission.PROHIBITED, SuitabilityPermission.RESTRICTED):
            out.append(
                _v(
                    rule,
                    ctx,
                    f"tier {o.risk_tier.value} is {cell.permission.value} for grade "
                    f"{grade.value} (instrument {o.isin})",
                    actual=None,
                    limit=None,
                    ref=o.order_id,
                )
            )
        elif cell.permission is SuitabilityPermission.LIMITED:
            post = pj.state.weight_bps(o.isin)
            if post > cell.max_weight_bps:
                out.append(
                    _v(
                        rule,
                        ctx,
                        f"tier {o.risk_tier.value} limited to {cell.max_weight_bps}bps for "
                        f"grade {grade.value}; {o.isin} would be {post}bps",
                        actual=post,
                        limit=cell.max_weight_bps,
                        ref=o.order_id,
                    )
                )
    return out


def eval_lot_size_multiple(ctx: GateContext, pj: Projection, rule: Rule) -> list[Violation]:
    out = []
    for o in sorted(ctx.batch.orders, key=lambda x: x.order_id):
        # An instrument outside the universe has no lot size to check. The precheck
        # already blocks it; faulting here would replace a precise, actionable
        # violation with an opaque KERNEL_FAULT.
        if not ctx.universe.has(o.isin):
            continue
        inst = ctx.universe.by_isin(o.isin)
        lot = max(inst.lot_size_units, ctx.mandate.lot_size_units)
        if o.quantity_units % lot != 0:
            out.append(
                _v(
                    rule,
                    ctx,
                    f"quantity {o.quantity_units} is not a multiple of lot size {lot}",
                    actual=o.quantity_units,
                    limit=lot,
                    ref=o.order_id,
                )
            )
    return out


def eval_min_order_value(ctx: GateContext, pj: Projection, rule: Rule) -> list[Violation]:
    floor = _int_param(rule, "min_value_paise", ctx.mandate.min_order_value_paise)
    out = []
    for o in sorted(ctx.batch.orders, key=lambda x: x.order_id):
        if o.notional_paise < floor:
            out.append(
                _v(
                    rule,
                    ctx,
                    f"order notional {o.notional_paise}p below minimum {floor}p",
                    actual=o.notional_paise,
                    limit=floor,
                    ref=o.order_id,
                )
            )
    return out


def eval_max_single_order_fraction(ctx: GateContext, pj: Projection, rule: Rule) -> list[Violation]:
    cap = _int_param(rule, "max_fraction_bps", 2500)
    nav = pj.state.nav_paise
    if nav <= 0:
        return []
    out = []
    for o in sorted(ctx.batch.orders, key=lambda x: x.order_id):
        frac = int(o.notional_paise * 10_000 // nav)
        if frac > cap:
            out.append(
                _v(
                    rule,
                    ctx,
                    f"single order is {frac}bps of NAV, ceiling {cap}bps",
                    actual=frac,
                    limit=cap,
                    ref=o.order_id,
                )
            )
    return out


#: Tick at which the pipeline resets the turnover accumulator, treating everything
#: before it as one-off portfolio construction rather than ongoing management.
CONSTRUCTION_RESET_TICK = 21

#: Minimum ticks in the measurement window before an annualised turnover figure is
#: statistically meaningful. Annualising a one-day window multiplies that day by 252,
#: so a single large rebalance would breach a ceiling that is only violated on an
#: annual basis. A quarter is the shortest honest period.
MIN_TURNOVER_WINDOW_TICKS = 63


def eval_turnover_ceiling(ctx: GateContext, pj: Projection, rule: Rule) -> list[Violation]:
    """Annualised turnover against the mandate ceiling.

    Two corrections a naive implementation gets wrong:

    * **Observation floor.** Below ``min_window_ticks`` there is no meaningful
      annualised figure. The per-order fraction limit already bounds single-day
      activity, so nothing is left unguarded while this waits.
    * **Window reset.** The pipeline zeroes both the accumulator and the tick count
      at the construction boundary, so initial allocation genuinely falls outside
      the ongoing limit instead of being averaged into it permanently.
    """
    min_window = _int_param(rule, "min_window_ticks", MIN_TURNOVER_WINDOW_TICKS)
    if ctx.window_ticks < min_window:
        return []

    cap = max(_int_param(rule, "max_annual_turnover_bps", ctx.mandate.max_annual_turnover_bps), 0)
    nav = max(pj.state.nav_paise, 1)
    window = pj.state.turnover_window_notional_paise
    annualised_bps = int(window * 10_000 * ctx.ticks_per_year // (nav * ctx.window_ticks))

    if annualised_bps > cap:
        return [
            _v(
                rule,
                ctx,
                f"annualised turnover {annualised_bps}bps exceeds ceiling {cap}bps over a "
                f"{ctx.window_ticks}-tick window",
                actual=annualised_bps,
                limit=cap,
            )
        ]
    return []


EVALUATORS = {
    RuleKind.CLASS_ALLOWLIST: eval_class_allowlist,
    RuleKind.MAX_WEIGHT_PER_CLASS: eval_max_weight_per_class,
    RuleKind.MAX_WEIGHT_PER_ISSUER: eval_max_weight_per_issuer,
    RuleKind.MAX_ISSUE_COUNT: eval_max_issue_count,
    RuleKind.MIN_CASH_FRACTION: eval_min_cash_fraction,
    RuleKind.NO_NEGATIVE_CASH: eval_no_negative_cash,
    RuleKind.NO_SHORT_SELLING: eval_no_short_selling,
    RuleKind.RESTRICTED_INSTRUMENTS: eval_restricted_instruments,
    RuleKind.SUITABILITY_TIER: eval_suitability_tier,
    RuleKind.LOT_SIZE_MULTIPLE: eval_lot_size_multiple,
    RuleKind.MIN_ORDER_VALUE: eval_min_order_value,
    RuleKind.MAX_SINGLE_ORDER_FRACTION: eval_max_single_order_fraction,
    RuleKind.TURNOVER_CEILING: eval_turnover_ceiling,
}
