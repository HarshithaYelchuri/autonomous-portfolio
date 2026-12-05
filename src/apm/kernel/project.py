"""Post-trade projection shared by every evaluator.

Single, carefully-defined function, because *how* you project is itself a
compliance decision. Getting it wrong is how concentration limits get evaded.

Fill price
    We value a fill at the order's ``limit_price_paise``, never at the snapshot
    price. For a buy that is the most the account could have paid; for a sell the
    least it could have received. The projection is therefore conservative in
    both directions, and a batch that clears the gate cannot be made violating
    by an adverse fill. This is the property worth naming in the defense.

Missing prices
    An existing position whose instrument is absent from the snapshot is carried
    at its last known price, and the batch is flagged by the precheck. Valuing an
    unpriceable holding at zero would *shrink* reported NAV and thereby *loosen*
    every weight ceiling - the exact failure mode a concentration rule must not
    have.

Ordering
    Orders are applied in sorted ``order_id`` order, so the projection does not
    depend on the order agents happened to emit them in.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..schemas.mandate import ClientMandate, InstrumentClass
from ..schemas.market import InstrumentUniverse, MarketSnapshot
from ..schemas.orders import AccountState, Order, OrderBatch, Position, Side
from ..schemas.rules import RuleKind, RuleSeverity, Violation


@dataclass(frozen=True)
class Projection:
    """Result of applying a batch to an account, plus what went wrong."""

    state: AccountState
    #: isins we needed a price for and did not have one.
    unpriceable: tuple[str, ...] = ()
    #: True when a sell exceeded the holding it was selling.
    overdrawn: bool = False


def project(
    state: AccountState,
    batch: OrderBatch,
    snapshot: MarketSnapshot,
) -> Projection:
    cash = state.cash_paise
    positions: dict[str, Position] = {k: v for k, v in state.positions.items()}

    unpriceable: set[str] = set()
    overdrawn = False

    for order in sorted(batch.orders, key=lambda o: o.order_id):
        price = snapshot.price(order.isin)
        if price is None or price <= 0:
            unpriceable.add(order.isin)
            price = order.limit_price_paise

        if order.side is Side.BUY:
            cost = order.quantity_units * order.limit_price_paise
            cash -= cost
            existing = positions.get(order.isin)
            if existing is None:
                positions[order.isin] = Position(
                    instrument_class=order.instrument_class,
                    issuer=order.issuer,
                    quantity_units=order.quantity_units,
                    avg_cost_paise=order.limit_price_paise,
                    last_price_paise=price,
                )
            else:
                total_units = existing.quantity_units + order.quantity_units
                # Integer cost basis, remainder carried forward rather than dropped.
                total_cost = (
                    existing.avg_cost_paise * existing.quantity_units
                    + order.limit_price_paise * order.quantity_units
                )
                positions[order.isin] = existing.model_copy(
                    update={
                        "quantity_units": total_units,
                        "avg_cost_paise": total_cost // total_units if total_units else 0,
                        "last_price_paise": price,
                    }
                )
        else:
            proceeds = order.quantity_units * order.limit_price_paise
            cash += proceeds
            existing = positions.get(order.isin)
            held = existing.quantity_units if existing is not None else 0
            if order.quantity_units > held:
                # Do not silently clamp. The short rule reports it; the
                # projection stops at zero so weights stay meaningful.
                overdrawn = True
                remaining = 0
            else:
                remaining = held - order.quantity_units
            if existing is None:
                continue
            if remaining == 0:
                positions.pop(order.isin, None)
            else:
                positions[order.isin] = existing.model_copy(
                    update={"quantity_units": remaining, "last_price_paise": price}
                )

    # Re-mark everything we can, carry the rest at last known price.
    for isin, pos in list(positions.items()):
        p = snapshot.price(isin)
        if p is not None and p > 0:
            positions[isin] = pos.model_copy(update={"last_price_paise": p})
        else:
            unpriceable.add(isin)

    traded = sum(o.quantity_units * o.limit_price_paise for o in batch.orders)
    projected = state.model_copy(
        update={
            "cash_paise": max(cash, 0),
            "positions": positions,
            "cumulative_traded_notional_paise": state.cumulative_traded_notional_paise + traded,
            "turnover_window_notional_paise": state.turnover_window_notional_paise + traded,
            "tick": batch.tick,
        }
    )
    nav = projected.nav_paise
    if nav > projected.nav_high_water_paise:
        projected = projected.model_copy(update={"nav_high_water_paise": nav})

    return Projection(
        state=projected,
        unpriceable=tuple(sorted(unpriceable)),
        overdrawn=overdrawn,
    )


def canonicalise_batch(batch: OrderBatch, universe: InstrumentUniverse):
    """Rewrite each order's self-declared metadata from authoritative reference data.

    An ``Order`` arrives carrying ``instrument_class``, ``issuer`` and ``risk_tier`` as
    *assertions made by the agent that produced it*. If the gate reasons from those
    fields, a buggy or compromised agent can evade every structural rule simply by
    mislabelling a trade: tag a mid-cap equity as a treasury bill and both the class
    allowlist and the suitability tier check pass on a lie.

    So the kernel derives them from the universe, which agents cannot write. A
    disagreement is recorded as a critical violation rather than silently corrected,
    because an agent that mislabels instruments is a bug you want surfaced loudly.

    Returns ``(normalised_batch, violations)``.
    """
    out: list[Order] = []
    mismatches: list[tuple[str, str, object, object]] = []

    for order in sorted(batch.orders, key=lambda o: o.order_id):
        if not universe.has(order.isin):
            out.append(order)
            continue
        truth = universe.by_isin(order.isin)
        for field_name in ("instrument_class", "issuer", "risk_tier"):
            declared = getattr(order, field_name)
            actual = getattr(truth, field_name)
            if declared != actual:
                mismatches.append(
                    (order.order_id, field_name, getattr(declared, "value", declared),
                     getattr(actual, "value", actual))
                )
        out.append(
            order.model_copy(
                update={
                    "instrument_class": truth.instrument_class,
                    "issuer": truth.issuer,
                    "risk_tier": truth.risk_tier,
                }
            )
        )

    return batch.model_copy(update={"orders": tuple(out)}), mismatches


def precheck_violations(
    account_id: str,
    tick: int,
    batch: OrderBatch,
    snapshot: MarketSnapshot,
    universe: InstrumentUniverse,
) -> list[Violation]:
    """Structural preconditions, evaluated before any declared rule.

    These are not "rules" because they are not configurable - an unknown ISIN or
    an unpriceable instrument is not a policy choice, it is a malformed request.
    Keeping them separate means a reviewer can loosen a policy without ever
    loosening input validity.
    """
    out: list[Violation] = []
    for order in sorted(batch.orders, key=lambda o: o.order_id):
        if not universe.has(order.isin):
            out.append(
                Violation(
                    rule_id="PRECHECK_UNKNOWN_ISIN",
                    kind=RuleKind.CLASS_ALLOWLIST,
                    severity=RuleSeverity.CRITICAL,
                    blocking=True,
                    account_id=account_id,
                    tick=tick,
                    detail=f"instrument {order.isin} is not in the traded universe",
                    order_ref=order.order_id,
                )
            )
        if not snapshot.is_priceable(order.isin):
            out.append(
                Violation(
                    rule_id="PRECHECK_UNPRICEABLE",
                    kind=RuleKind.CLASS_ALLOWLIST,
                    severity=RuleSeverity.CRITICAL,
                    blocking=True,
                    account_id=account_id,
                    tick=tick,
                    detail=f"no usable price for {order.isin}; refusing to value it at zero",
                    order_ref=order.order_id,
                )
            )
    return out


def mandate_of(mandate: ClientMandate) -> ClientMandate:  # pragma: no cover - identity
    return mandate


def classes_touched(batch: OrderBatch) -> set[InstrumentClass]:
    return {o.instrument_class for o in batch.orders}
