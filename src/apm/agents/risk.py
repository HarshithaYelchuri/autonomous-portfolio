"""Risk agent - independent veto, separate from the compliance gate.

Two controls, not one, and that distinction is the point. The gate answers "is this
allowed by the mandate"; the risk agent answers "should this happen given how the
book is behaving". A mandate can be perfectly satisfied by a trade that is still
reckless - buying a permitted instrument that has just moved 20% in a day, for
example.

Its veto is advisory to the *agents* and binding on the *pipeline*, but it is
never a substitute for the gate: the gate re-checks everything regardless. Removing
the risk agent must never loosen a compliance guarantee, and that is testable.
"""

from __future__ import annotations

from dataclasses import dataclass

from .base import Agent, AgentContext
from ..schemas.orders import OrderBatch


@dataclass(frozen=True)
class RiskVerdict:
    vetoed_order_ids: tuple[str, ...]
    reason: str | None = None

    @property
    def clean(self) -> bool:
        return not self.vetoed_order_ids


class RiskAgent(Agent):
    name = "risk"

    def __init__(
        self,
        *,
        max_daily_move_bps: int = 1200,
        max_drawdown_bps: int = 2500,
    ) -> None:
        self.max_daily_move_bps = max_daily_move_bps
        self.max_drawdown_bps = max_drawdown_bps

    def assess(self, ctx: AgentContext, batch: OrderBatch) -> RiskVerdict:
        vetoed: list[str] = []
        reason: str | None = None

        nav = ctx.state.nav_paise
        hwm = ctx.state.nav_high_water_paise
        if hwm > 0 and nav > 0:
            drawdown_bps = int((hwm - nav) * 10_000 // hwm)
            if drawdown_bps > self.max_drawdown_bps:
                vetoed = [o.order_id for o in batch.orders if o.side.value == "buy"]
                reason = f"drawdown {drawdown_bps}bps exceeds {self.max_drawdown_bps}bps"

        for order in batch.orders:
            if order.isin in vetoed:
                continue
            prev = ctx.snapshot.prev_close_paise.get(order.isin)
            last = ctx.snapshot.price(order.isin)
            if not prev or not last or prev <= 0:
                continue
            move_bps = int(abs(last - prev) * 10_000 // prev)
            if move_bps > self.max_daily_move_bps:
                vetoed.append(order.order_id)
                reason = reason or f"{order.isin} moved {move_bps}bps, above risk ceiling"

        return RiskVerdict(
            vetoed_order_ids=tuple(sorted(set(vetoed))),
            reason=reason,
        )

    def propose(self, ctx: AgentContext) -> OrderBatch:
        return OrderBatch(account_id=ctx.mandate.account_id, tick=ctx.tick, trigger="none")
