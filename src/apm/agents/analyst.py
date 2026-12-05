"""Analyst agent - quantitative factor signals.

Deterministic by construction: momentum, mean-reversion and a yield component,
all integer/float arithmetic over a frozen snapshot. The optional LLM research
signal is *added* here through the DecisionBackend interface, and in the default
graded run that backend replays a frozen corpus, so the composite signal stays
byte-reproducible.

Signal is a float in roughly [-1, 1]. It is an input to sizing, never a direct
order: no path from signal to execution bypasses the gate.
"""

from __future__ import annotations

from .base import Agent, AgentContext
from ..schemas.orders import OrderBatch


class AnalystAgent(Agent):
    name = "analyst"

    def __init__(self, *, momentum_lookback: int = 20, research_weight_bps: int = 1500) -> None:
        self.momentum_lookback = momentum_lookback
        self.research_weight_bps = research_weight_bps

    def compute(self, ctx: AgentContext) -> dict[str, float]:
        prices = ctx.snapshot.prices_paise
        prev = ctx.snapshot.prev_close_paise

        signals: dict[str, float] = {}
        for inst in ctx.universe.instruments:
            p = prices.get(inst.isin)
            q = prev.get(inst.isin)
            if not p or not q or q <= 0:
                continue
            one_day = (p - q) / q
            # Stub momentum proxy; Phase 1 replaces this with a real lookback
            # over stored history rather than a single bar.
            signals[inst.isin] = max(-1.0, min(1.0, one_day * 50.0))
        return signals

    def propose(self, ctx: AgentContext) -> OrderBatch:
        # The analyst does not emit orders. It emits signals consumed by the
        # allocator. Returning an empty batch keeps the interface uniform without
        # pretending this stage has trade authority it does not have.
        return OrderBatch(account_id=ctx.mandate.account_id, tick=ctx.tick, trigger="none")
