"""Rebalancer agent - decides *whether* to trade, and how much.

Band-based rather than calendar-based. A position is only touched when its weight
has drifted outside ``[target - band, target + band]``. This is the mechanism that
keeps annualised turnover inside the mandate ceiling, and it is directly
benchmarkable against a naive daily-rebalance baseline (Section 6).

Emits the desired delta in basis points; conversion to share counts happens in the
execution agent so that lot sizing and cash limits live in exactly one place.
"""

from __future__ import annotations

from dataclasses import dataclass

from .base import Agent, AgentContext
from ..schemas.orders import OrderBatch


@dataclass(frozen=True)
class Drift:
    isin: str
    current_bps: int
    target_bps: int

    @property
    def delta_bps(self) -> int:
        return self.target_bps - self.current_bps


class RebalancerAgent(Agent):
    name = "rebalancer"

    def __init__(self, *, band_bps: int = 150, min_trade_bps: int = 50) -> None:
        self.band_bps = band_bps
        self.min_trade_bps = min_trade_bps

    def drifts(self, ctx: AgentContext, targets: dict[str, int]) -> list[Drift]:
        """Include held instruments that are *absent* from the target set.

        Iterating only over targets means a position that should be exited entirely
        never generates a drift, so an account can never sell its way back inside an
        issue-count or issuer limit. Target 0 is a real instruction, not the absence
        of one.
        """
        effective = dict(targets)
        for isin in ctx.state.positions:
            effective.setdefault(isin, 0)

        out: list[Drift] = []
        for isin, target in sorted(effective.items()):
            current = ctx.state.weight_bps(isin)
            drift = Drift(isin=isin, current_bps=current, target_bps=target)
            if abs(drift.delta_bps) >= self.band_bps:
                out.append(drift)
        return out

    def propose(self, ctx: AgentContext) -> OrderBatch:
        return OrderBatch(account_id=ctx.mandate.account_id, tick=ctx.tick, trigger="none")
