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
from ..kernel.evaluators import CONSTRUCTION_RESET_TICK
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
        #
        # Turnover budget: annual ceiling spread over the year. Without it the
        # rebalancer proposes 250bps of drift every day, the turnover rule rejects
        # ~8,000 batches over the run, and the account is permanently stuck at
        # whatever it held on day one - compliant, and useless. Budgeting here makes
        # the gate a backstop rather than the place where every batch dies.
        #
        # Initial deployment is exempt. The kernel already resets the turnover window at
        # CONSTRUCTION_RESET_TICK because buying a portfolio for the first time is not
        # "churn"; throttling it per tick meant accounts took weeks to get invested and
        # lost ~12% to an equal-weight buy-and-hold. Enforcing the exemption in the
        # agent as well as the gate keeps the two layers telling the same story.
        constructing = ctx.tick < CONSTRUCTION_RESET_TICK
        turnover_budget = (
            int(nav * (getattr(limits, "max_tick_turnover_bps", 0) or 0) // 10_000)
            if not constructing
            else nav
        )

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
                if turnover_budget > 0:
                    qty = min(qty, turnover_budget // price)
                qty = (qty // lot) * lot
                if qty <= 0:
                    continue
                cost = qty * price
                if cost > cash_budget:
                    continue
                if cost < min_value:
                    continue
                cash_budget -= cost
                turnover_budget -= cost
                side = Side.BUY
            else:
                held = ctx.state.positions.get(drift.isin)
                if held is None:
                    continue
                if exiting:
                    # A full exit bypasses both the dust floor and the turnover
                    # budget. "Never place an order below X" and "do not churn" cannot
                    # be allowed to mean "never be able to leave a position", which is
                    # how an account gets trapped above its issue-count limit.
                    qty = held.quantity_units
                else:
                    qty = min((-delta_notional) // price, held.quantity_units)
                    if turnover_budget > 0:
                        qty = min(qty, turnover_budget // price)
                    qty = (qty // lot) * lot
                    if qty <= 0:
                        continue
                    if qty * price < min_value:
                        continue
                side = Side.SELL
                turnover_budget -= qty * price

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
