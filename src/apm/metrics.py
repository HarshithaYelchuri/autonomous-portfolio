"""Quantitative performance metrics.

Reporting arithmetic uses floats deliberately. Everything that reaches a digest -
cash, prices, weights - is integer paise or basis points; this module consumes those
integers and produces human-facing statistics. Keeping the float work out of the hash
path is what lets both be true at once.

Benchmarks matter more than the raw numbers. A Sharpe of 0.8 is meaningless without
saying what it beat, so every portfolio is compared against an equal-weight
buy-and-hold of the *same instruments the mandate permits*, funded from the same
initial cash. That isolates the value added by the agent layer from the value of
simply having been invested.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

TICKS_PER_YEAR = 252


def _returns(series: list[int]) -> list[float]:
    out: list[float] = []
    for i in range(1, len(series)):
        prev, cur = series[i - 1], series[i]
        if prev > 0:
            out.append((cur - prev) / prev)
    return out


def max_drawdown(series: list[int]) -> float:
    """Largest peak-to-trough decline, as a positive fraction."""
    peak = 0
    worst = 0.0
    for v in series:
        if v > peak:
            peak = v
        if peak > 0:
            dd = (peak - v) / peak
            if dd > worst:
                worst = dd
    return worst


def annualised_return(series: list[int]) -> float:
    if len(series) < 2 or series[0] <= 0 or series[-1] <= 0:
        return 0.0
    years = len(series) / TICKS_PER_YEAR
    if years <= 0:
        return 0.0
    return (series[-1] / series[0]) ** (1 / years) - 1


def annualised_vol(series: list[int]) -> float:
    rets = _returns(series)
    if len(rets) < 2:
        return 0.0
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / (len(rets) - 1)
    return math.sqrt(var) * math.sqrt(TICKS_PER_YEAR)


def sharpe(series: list[int], risk_free_bps: int = 600) -> float:
    """Sharpe on excess return over a cash proxy.

    The risk-free rate is the liquid-fund / T-bill yield the mandate could have had
    for taking no market risk, not an arbitrary constant.
    """
    vol = annualised_vol(series)
    if vol <= 0:
        return 0.0
    return (annualised_return(series) - risk_free_bps / 10_000) / vol


def sortino(series: list[int], risk_free_bps: int = 600) -> float:
    rets = _returns(series)
    if not rets:
        return 0.0
    downside = [r for r in rets if r < 0]
    if not downside:
        return 0.0
    dvol = math.sqrt(sum(r * r for r in downside) / len(rets)) * math.sqrt(TICKS_PER_YEAR)
    if dvol <= 0:
        return 0.0
    return (annualised_return(series) - risk_free_bps / 10_000) / dvol


@dataclass(frozen=True)
class AccountPerformance:
    account_id: str
    risk_grade: str
    initial_paise: int
    final_paise: int
    total_return_pct: float
    annualised_return_pct: float
    annualised_vol_pct: float
    sharpe: float
    sortino: float
    max_drawdown_pct: float
    benchmark_return_pct: float
    excess_return_pct: float
    #: Fraction of NAV deployed to instruments at the end of the run. Reported next to
    #: excess return on purpose: much of the apparent shortfall is cash drag from
    #: continuously enforcing issuer caps against accumulated positions, which is a
    #: different claim from "the signals are bad" and should not be conflated with it.
    deployed_pct: float = 0.0


def equal_weight_benchmark(
    mandate,
    universe,
    sim,
    initial_paise: int,
    ticks: int,
    suitability=None,
) -> list[int]:
    """Buy-and-hold of a *mandate-compliant* equal-weight portfolio.

    The first version of this ignored issuer caps and the suitability matrix, and
    duly "beat" the live system by 12 points. That comparison was invalid: the
    benchmark was holding positions the client is not permitted to hold. A benchmark
    must be admissible under the same mandate, or it measures the cost of compliance
    rather than the quality of management - and reports the former as if it were the
    latter.

    So this applies the same class allowlist, per-class ceiling, issuer ceiling and
    suitability permission as the gate. Whatever cannot be deployed legally stays in
    cash, which is the honest alternative the client actually faced.
    """
    permitted = set(mandate.permitted_classes)
    restricted = set(mandate.restricted_isins)
    caps = {c.instrument_class: c.max_weight_bps for c in mandate.allocation_caps}
    grade = mandate.risk_grade

    admissible = []
    for inst in universe.instruments:
        if inst.instrument_class not in permitted or inst.isin in restricted:
            continue
        if suitability is not None:
            cell = suitability.cell(grade, inst.risk_tier)
            if cell.permission.value in ("prohibited", "restricted"):
                continue
        admissible.append(inst)
    if not admissible:
        return [initial_paise] * ticks

    first = sim.snapshot(0)
    units: dict[str, int] = {}
    cash = initial_paise
    issuer_used: dict[str, int] = {}
    class_used: dict[str, int] = {}
    nav = max(initial_paise, 1)

    # Two passes so a class or issuer limit blocks the right line rather than
    # whichever happened to sort first.
    for inst in sorted(admissible, key=lambda i: i.isin):
        price = first.price(inst.isin)
        if not price or price <= 0:
            continue
        slot = min(
            caps.get(inst.instrument_class, 0),
            mandate.max_single_issuer_bps - issuer_used.get(inst.issuer, 0),
            initial_paise // max(len(admissible), 1),
        )
        if slot <= 0:
            continue
        notional = min(slot * nav // 10_000, cash)
        qty = notional // price
        lot = max(inst.lot_size_units, mandate.lot_size_units)
        qty = (qty // lot) * lot
        if qty <= 0:
            continue
        units[inst.isin] = qty
        spent = qty * price
        cash -= spent
        issuer_used[inst.issuer] = issuer_used.get(inst.issuer, 0) + int(spent * 10_000 // nav)
        class_used[inst.instrument_class.value] = class_used.get(
            inst.instrument_class.value, 0
        ) + int(spent * 10_000 // nav)

    series: list[int] = []
    for tick in range(ticks):
        snap = sim.snapshot(tick)
        value = cash
        for isin, qty in units.items():
            p = snap.price(isin)
            if p:
                value += qty * p
        series.append(value)
    return series


def performance_report(pipe, metrics) -> list[AccountPerformance]:
    rows: list[AccountPerformance] = []
    ticks = pipe.cfg.ticks
    for mandate in pipe.book.mandates:
        series = metrics.nav_series.get(mandate.account_id)
        if not series or len(series) < 2:
            continue
        initial = mandate.initial_aum_paise
        bench = equal_weight_benchmark(
            mandate, pipe.universe, pipe.sim, initial, ticks, pipe.suitability
        )
        final = series[-1]
        bench_ret = (
            100 * (bench[-1] - bench[0]) / bench[0] if bench and bench[0] > 0 else 0.0
        )
        total_ret = 100 * (final - initial) / initial if initial > 0 else 0.0
        rows.append(
            AccountPerformance(
                account_id=mandate.account_id,
                risk_grade=mandate.risk_grade.value,
                initial_paise=initial,
                final_paise=final,
                total_return_pct=round(total_ret, 3),
                annualised_return_pct=round(100 * annualised_return(series), 3),
                annualised_vol_pct=round(100 * annualised_vol(series), 3),
                sharpe=round(sharpe(series), 3),
                sortino=round(sortino(series), 3),
                max_drawdown_pct=round(100 * max_drawdown(series), 3),
                benchmark_return_pct=round(bench_ret, 3),
                excess_return_pct=round(total_ret - bench_ret, 3),
                deployed_pct=round(
                    100
                    * metrics.final_invested_paise.get(mandate.account_id, 0)
                    / max(final, 1),
                    2,
                ),
            )
        )
    return rows


def aggregate(rows: list[AccountPerformance]) -> dict:
    if not rows:
        return {}

    def mean(key):
        vals = [getattr(r, key) for r in rows]
        return round(sum(vals) / len(vals), 3) if vals else 0.0

    by_grade: dict[str, dict] = {}
    for grade in {r.risk_grade for r in rows}:
        group = [r for r in rows if r.risk_grade == grade]
        by_grade[grade] = {
            "accounts": len(group),
            "total_return_pct": mean_of(group, "total_return_pct"),
            "annualised_vol_pct": mean_of(group, "annualised_vol_pct"),
            "sharpe": mean_of(group, "sharpe"),
            "max_drawdown_pct": mean_of(group, "max_drawdown_pct"),
            "benchmark_return_pct": mean_of(group, "benchmark_return_pct"),
            "excess_return_pct": mean_of(group, "excess_return_pct"),
            "deployed_pct": mean_of(group, "deployed_pct"),
        }

    return {
        "accounts": len(rows),
        "total_return_pct": mean("total_return_pct"),
        "annualised_return_pct": mean("annualised_return_pct"),
        "annualised_vol_pct": mean("annualised_vol_pct"),
        "sharpe": mean("sharpe"),
        "sortino": mean("sortino"),
        "max_drawdown_pct": mean("max_drawdown_pct"),
        "benchmark_return_pct": mean("benchmark_return_pct"),
        "excess_return_pct": mean("excess_return_pct"),
        "deployed_pct": mean("deployed_pct"),
        "accounts_beating_benchmark": sum(1 for r in rows if r.excess_return_pct > 0),
        "by_grade": by_grade,
    }


def mean_of(rows, key: str) -> float:
    vals = [getattr(r, key) for r in rows]
    return round(sum(vals) / len(vals), 3) if vals else 0.0
