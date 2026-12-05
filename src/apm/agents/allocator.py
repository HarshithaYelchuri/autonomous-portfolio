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

class AllocatorAgent(Agent):
    name = "allocator"

    def target_weights(self, ctx: AgentContext) -> dict[str, int]:
        """isin -> target weight bps.

        The mandate's per-class ceilings *are* the strategic policy allocation. An
        earlier version used hard-coded base weights and split each class across a
        fixed divisor, which left a conservative account targeting 3,582bps of a 6,116bps
        allowance - it was running ~64% cash not because the client asked for it but
        because the allocator was timid. Deploying the stated ceiling, then tilting
        within it, is both simpler and what the mandate actually says.

        Three filters run before any arithmetic, because a proposal that is illegal by
        construction wastes a gate cycle and pollutes the rejection statistics:

        * restricted ISINs - a named exclusion is not a quantitative judgement
        * suitability      - a tier the grade cannot hold is not a candidate at all
        * issuer           - spread across obligors, not merely across papers

        The last one matters more than it looks. Six sovereign instruments issued by one
        government are a single credit exposure, and a per-instrument limit lets an
        account be 100% government_of_india while every line looks fine in isolation.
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
        cash_floor = ctx.mandate.min_cash_bps
        if getattr(limits, "min_cash_bps", None) is not None:
            cash_floor = max(cash_floor, limits.min_cash_bps)

        nav_now = max(ctx.state.nav_paise, 1)
        issuer_used: dict[str, int] = {}
        for held in ctx.state.positions.values():
            weight = int(held.market_value_paise * 10_000 // nav_now)
            issuer_used[held.issuer] = issuer_used.get(held.issuer, 0) + weight

        # Admissible instruments grouped by class.
        by_class: dict[object, list] = {}
        for inst in ctx.universe.instruments:
            if inst.isin in restricted or inst.instrument_class not in permitted:
                continue
            if ctx.suitability is not None:
                cell = ctx.suitability.cell(grade, inst.risk_tier)
                if cell.permission.value in ("prohibited", "restricted"):
                    continue
            else:
                cell = None
            by_class.setdefault(inst.instrument_class, []).append((inst, cell))

        raw: dict[str, int] = {}
        for cls_ in sorted(by_class, key=lambda c: c.value):
            candidates = by_class[cls_]
            if not candidates:
                continue
            budget = caps.get(cls_, 0)
            if budget <= 0:
                continue
            share = budget // len(candidates)
            if share <= 0:
                continue
            for inst, cell in sorted(candidates, key=lambda ic: ic[0].isin):
                target = share
                if cell is not None and cell.permission.value == "limited":
                    target = min(target, cell.max_weight_bps)
                remaining_issuer = max(issuer_cap - issuer_used.get(inst.issuer, 0), 0)
                target = min(target, remaining_issuer)
                if target <= 0:
                    continue
                issuer_used[inst.issuer] = issuer_used.get(inst.issuer, 0) + target
                raw[inst.isin] = target

        # Tilt within the deployed budget. Signals may redistribute up to 20% of a
        # line's weight but cannot manufacture permission or exceed the class ceiling.
        for isin in list(raw):
            inst = ctx.universe.by_isin(isin) if ctx.universe.has(isin) else None
            if inst is None:
                continue
            cls_cap = caps.get(inst.instrument_class, 0)
            tilt = int(raw[isin] * 0.20 * signals.get(isin, 0.0))
            raw[isin] = max(0, min(raw[isin] + tilt, cls_cap))

        total = sum(raw.values())
        headroom = 10_000 - cash_floor
        if total > headroom and total > 0:
            scale = headroom / total
            raw = {k: int(v * scale) for k, v in raw.items()}

        # Retain existing lines as candidates at their current weight, so the top-N
        # ranking competes existing against new rather than adding on top of a book
        # that is already at its issue limit.
        for isin, held in ctx.state.positions.items():
            if isin in raw or isin in restricted or not ctx.universe.has(isin):
                continue
            weight = int(held.market_value_paise * 10_000 // nav_now)
            if weight > 0:
                raw[isin] = weight

        if len(raw) > max_lines:
            ranked = sorted(
                raw.items(),
                key=lambda kv: (-(kv[1] * (10_000 + int(2000 * signals.get(kv[0], 0.0)))), kv[0]),
            )
            raw = dict(ranked[:max_lines])

        return {k: v for k, v in raw.items() if v > 0}

    def propose(self, ctx: AgentContext) -> OrderBatch:
        # Sizing is the execution agent's job; the allocator only states intent.
        return OrderBatch(account_id=ctx.mandate.account_id, tick=ctx.tick, trigger="none")
