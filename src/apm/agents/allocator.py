"""Allocator agent - target weights from mandate plus signals.

The allocator is the clearest illustration of why the agents are not LLMs. It
solves a constrained problem whose *constraints are the client's mandate*: a
conservative account and an aggressive account receive different targets from the
same signals, and neither can be pushed past its own ceiling here, because the
ceiling is the input rather than a suggestion.

Weight arithmetic is in basis points throughout so the target the allocator
computes is bit-identical to the target the gate later checks.
"""

from __future__ import annotations

from .base import Agent, AgentContext
from ..schemas.mandate import InstrumentClass
from ..schemas.orders import OrderBatch

#: Strategic anchor per class, bps. Overridden per-account by mandate caps.
_STRATEGIC: dict[InstrumentClass, int] = {
    InstrumentClass.LARGE_EQUITY: 2500,
    InstrumentClass.MID_SMALL_EQUITY: 1000,
    InstrumentClass.INDEX_ETF: 1500,
    InstrumentClass.GOLD_ETF: 1000,
    InstrumentClass.GOVT_BOND: 2000,
    InstrumentClass.CORP_BOND: 1000,
    InstrumentClass.TREASURY_BILL: 500,
    InstrumentClass.LIQUID_FUND: 500,
}


class AllocatorAgent(Agent):
    name = "allocator"

    def target_weights(self, ctx: AgentContext) -> dict[str, int]:
        """isin -> target weight bps, already clipped to the mandate.

        Three filters run before any arithmetic, because a proposal that is illegal
        by construction wastes a gate cycle and pollutes the rejection statistics:

        * restricted ISINs - a named exclusion is not a quantitative judgement
        * suitability      - a tier the grade cannot hold is not a candidate at all
        * issuer concentration - spread across obligors, not just across papers

        The last one matters more than it looks. Six sovereign instruments issued by
        the same government are one credit exposure, and a per-instrument cap lets an
        account be 100% government_of_india while every individual line looks fine.
        """
        signals = ctx.signals or {}
        caps = {c.instrument_class: c.max_weight_bps for c in ctx.mandate.allocation_caps}
        permitted = set(ctx.mandate.permitted_classes)
        restricted = set(ctx.mandate.restricted_isins)
        grade = ctx.mandate.risk_grade
        # Size against the effective envelope, or the gate will reject everything.
        limits = ctx.limits
        issuer_cap = getattr(limits, "issuer_cap_bps", None) or ctx.mandate.max_single_issuer_bps
        max_lines = getattr(limits, "max_issues", None) or ctx.mandate.max_single_issue_count
        cash_floor = (
            getattr(limits, "min_cash_bps", None)
            if getattr(limits, "min_cash_bps", None) is not None
            else ctx.mandate.min_cash_bps
        )

        raw: dict[str, int] = {}
        issuer_used: dict[str, int] = {}

        # Seed issuer exposure from what is *already* held. Recomputing the budget
        # from scratch each tick is what lets an account creep 200bps higher into the
        # same obligor every single day without ever tripping a per-tick limit.
        nav_now = max(ctx.state.nav_paise, 1)
        for held in ctx.state.positions.values():
            weight = int(held.market_value_paise * 10_000 // nav_now)
            issuer_used[held.issuer] = issuer_used.get(held.issuer, 0) + weight

        for inst in ctx.universe.instruments:
            if inst.isin in restricted:
                continue
            if inst.instrument_class not in permitted:
                continue

            if ctx.suitability is not None:
                cell = ctx.suitability.cell(grade, inst.risk_tier)
                if cell.permission.value in ("prohibited", "restricted"):
                    continue
            else:
                cell = None

            base = _STRATEGIC.get(inst.instrument_class, 500)
            tilt = int(base * signals.get(inst.isin, 0.0) * 0.20)
            cap = caps.get(inst.instrument_class, 0)
            # Spread a class allowance across its instruments rather than letting
            # one instrument absorb the whole class budget.
            per_issue_cap = max(cap // 6, 100)
            target = max(0, min(base + tilt, cap, per_issue_cap))

            if cell is not None and cell.permission.value == "limited":
                target = min(target, cell.max_weight_bps)

            remaining_issuer = max(issuer_cap - issuer_used.get(inst.issuer, 0), 0)
            target = min(target, remaining_issuer)
            if target <= 0:
                continue

            issuer_used[inst.issuer] = issuer_used.get(inst.issuer, 0) + target
            raw[inst.isin] = target

        # Retain existing lines as candidates at their current weight. Without this the
        # top-N ranking only competes *new* ideas, so an account at its issue limit
        # keeps adding lines on top of what it holds and the gate rejects every batch.
        for isin, held in ctx.state.positions.items():
            if isin in raw or isin in restricted:
                continue
            if not ctx.universe.has(isin):
                continue
            weight = int(held.market_value_paise * 10_000 // nav_now)
            if weight > 0:
                raw[isin] = weight

        total = sum(raw.values())
        headroom = 10_000 - cash_floor
        if total > headroom and total > 0:
            scale = headroom / total
            raw = {k: int(v * scale) for k, v in raw.items()}

        # Honour the account's operational issue limit by keeping the strongest
        # candidates. Without this the allocator targets the entire universe, and a
        # client who asked for at most 10 holdings gets a 28-line portfolio that the
        # gate can only ever reject.
        limit = max_lines
        if len(raw) > limit:
            ranked = sorted(
                raw.items(),
                key=lambda kv: (-(kv[1] * (1_0000 + int(2000 * signals.get(kv[0], 0.0)))), kv[0]),
            )
            raw = dict(ranked[:limit])

        return raw

    def propose(self, ctx: AgentContext) -> OrderBatch:
        # Sizing is the execution agent's job; the allocator only states intent.
        return OrderBatch(account_id=ctx.mandate.account_id, tick=ctx.tick, trigger="none")
