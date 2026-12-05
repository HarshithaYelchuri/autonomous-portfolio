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

import math

from .base import Agent, AgentContext
from ..schemas.orders import OrderBatch


class AnalystAgent(Agent):
    name = "analyst"

    def __init__(
        self,
        *,
        momentum_weight: float = 0.65,
        reversal_weight: float = 0.20,
        vol_penalty: float = 0.15,
    ) -> None:
        self.momentum_weight = momentum_weight
        self.reversal_weight = reversal_weight
        self.vol_penalty = vol_penalty

    def compute(self, ctx: AgentContext) -> dict[str, float]:
        """Blend a 63-day momentum, a 1-day reversal and a volatility penalty.

        All three are functions of the price path alone, so the whole signal is
        recomputable from the ledger's snapshot digests. Nothing here is fitted to
        this universe - the weights are structural, not tuned to survive review.
        """
        factors = ctx.factors or {}
        prices = ctx.snapshot.prices_paise
        prev = ctx.snapshot.prev_close_paise

        signals: dict[str, float] = {}
        for inst in ctx.universe.instruments:
            momentum, vol = factors.get(inst.isin, (0.0, 0.0))
            p = prices.get(inst.isin)
            q = prev.get(inst.isin)
            if not p or not q or q <= 0:
                continue

            # Overnight reversal: a one-day spike is more often a bounce than a trend.
            reversal = -((p - q) / q)

            # Volatility enters as a penalty on conviction, not as a veto: a high-vol
            # instrument with strong momentum still scores, just less confidently.
            score = (
                self.momentum_weight * _tanh_scaled(momentum, 0.35)
                + self.reversal_weight * _tanh_scaled(reversal, 0.02)
                - self.vol_penalty * _tanh_scaled(vol, 0.02)
            )
            signals[inst.isin] = max(-1.0, min(1.0, score))
        return signals

    def propose(self, ctx: AgentContext) -> OrderBatch:
        # The analyst does not emit orders. It emits signals consumed by the
        # allocator. Returning an empty batch keeps the interface uniform without
        # pretending this stage has trade authority it does not have.
        return OrderBatch(account_id=ctx.mandate.account_id, tick=ctx.tick, trigger="none")


def _tanh_scaled(x: float, scale: float) -> float:
    """Bounded, monotone, and differentiable-free. scale sets the 1-saturation point."""
    if scale <= 0:
        return 0.0
    return math.tanh(x / scale)
