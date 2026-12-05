"""Execution agent - turns intended drift into concrete orders.

The only agent that produces ``Order`` objects, which makes it the single place to
audit for sizing errors. Three constraints are applied here rather than relying on
the gate to catch them, because a proposal that is *already* compliant is evidence
the design is coherent, whereas a proposal that needs rejecting every tick is noise:

* lot-size rounding, always downward - never round up into an overbuy
* cash budgeting across the whole batch, so two simultaneous buys cannot each
  assume they have the same rupee
* minimum notional, so dust orders never reach the gate at all
"""

from __future__ import annotations

from .base import Agent, AgentContext
from ..schemas.orders import Order, OrderBatch, Side


class ExecutionAgent(Agent):
    name = "execution"

    def build(
        self,
        ctx: AgentContext,
        drifts,
        targets: dict[str, int],
    ) -> OrderBatch:
        orders: list[Order] = []
        nav = max(ctx.state.nav_paise, 1)
        cash_budget = ctx.state.cash_paise
        limits = ctx.limits
        min_value = getattr(limits, "min_order_value_paise", ctx.mandate.min_order_value_paise)
        # Hoisted out of the loop: snapshot_digest() canonicalises the whole price
        # map, and calling it per order made it the hottest function in the run.
        snap_digest12 = ctx.snapshot.snapshot_digest()[:12]

        # Sells first: they fund the buys. Emitting them in arbitrary order means an
        # account that is fully invested can never rebalance, because the cash to buy
        # the replacement only exists after the exit has been proceeds-credited.
        for drift in sorted(drifts, key=lambda d: (d.target_bps != 0, d.isin)):
            inst = ctx.universe.by_isin(drift.isin)
            price = ctx.snapshot.price(drift.isin)
            if not price or price <= 0:
                continue

            delta_notional = int(nav * drift.delta_bps // 10_000)
            lot = max(inst.lot_size_units, ctx.mandate.lot_size_units)
            exiting = drift.target_bps == 0

            if delta_notional > 0:
                qty = min(delta_notional // price, cash_budget // price)
                qty = (qty // lot) * lot
                if qty <= 0:
                    continue
                cost = qty * price
                if cost > cash_budget:
                    continue
                if cost < min_value:
                    continue
                cash_budget -= cost
                side = Side.BUY
            else:
                held = ctx.state.positions.get(drift.isin)
                if held is None:
                    continue
                if exiting:
                    # A full exit bypasses the dust floor. "Never place an order
                    # below X" cannot be allowed to mean "never be able to leave a
                    # position", which is how an account gets trapped over its
                    # issue-count limit by holdings too small to trim.
                    qty = held.quantity_units
                else:
                    qty = min((-delta_notional) // price, held.quantity_units)
                    qty = (qty // lot) * lot
                    if qty <= 0:
                        continue
                    if qty * price < min_value:
                        continue
                side = Side.SELL

            orders.append(
                Order(
                    order_id=f"{ctx.mandate.account_id}-{ctx.tick}-{drift.isin}",
                    account_id=ctx.mandate.account_id,
                    isin=drift.isin,
                    instrument_class=inst.instrument_class,
                    issuer=inst.issuer,
                    risk_tier=inst.risk_tier,
                    side=side,
                    quantity_units=qty,
                    limit_price_paise=price,
                    originating_agent=self.name,
                    rationale=f"drift {drift.delta_bps}bps toward {drift.target_bps}bps",
                    proposal_digest=snap_digest12,
                    tick=ctx.tick,
                )
            )

        return OrderBatch(
            account_id=ctx.mandate.account_id,
            tick=ctx.tick,
            orders=tuple(orders),
            trigger="band_rebalance" if orders else "none",
        )

    def propose(self, ctx: AgentContext) -> OrderBatch:
        return OrderBatch(account_id=ctx.mandate.account_id, tick=ctx.tick, trigger="none")
