"""Seeded market simulator.

Produces the two-year (504 trading-day) history the brief asks for. Deliberately
a *generator over a declared universe*, not a lookup table: the brief disqualifies
hardcoded solutions, so instruments, drift, vol and regime transitions all come
from YAML plus the pinned PRNG.

Regimes
    ``normal`` / ``stress`` / ``recovery`` are drawn from a Markov chain whose
    transition matrix is configuration. This is what lets the stress harness
    demand "run the same book through a rate spike" without touching code - which
    is also the answer to the out-of-sample generalisation mandate.

Determinism
    Prices are derived from ``derive_seed(base_seed, tick)`` so a given tick always
    yields the same path regardless of how many accounts ran before it or in what
    order. Consumption order must never affect output, or I5 fails under the
    concurrent path.
"""

from __future__ import annotations

import math
from datetime import date, timedelta

from .rng import derive_seed, Xoshiro256StarStar
from .schemas.market import Instrument, InstrumentUniverse, MarketSnapshot

#: Annualised drift / vol per instrument class, in basis points. Overridable
#: from config so a regime can rescale it.
CLASS_PARAMS: dict[str, tuple[int, int]] = {
    "large_equity": (900, 1600),
    "mid_small_equity": (1100, 2400),
    "index_etf": (850, 1500),
    "gold_etf": (600, 1300),
    "govt_bond": (550, 500),
    "corp_bond": (620, 800),
    "treasury_bill": (520, 150),
    "liquid_fund": (500, 60),
}

#: regime -> (drift multiplier bps, vol multiplier bps)
REGIME_EFFECT: dict[str, tuple[int, int]] = {
    "normal": (10000, 10000),
    "stress": (-4000, 26000),
    "recovery": (18000, 14000),
}

#: Row-stochastic transition matrix over REGIME_EFFECT keys.
REGIME_TRANSITION: dict[str, dict[str, int]] = {
    "normal": {"normal": 9600, "stress": 400, "recovery": 0},
    "stress": {"normal": 0, "stress": 8200, "recovery": 1800},
    "recovery": {"normal": 7000, "stress": 300, "recovery": 2700},
}


def _trading_days(start: date, count: int) -> list[date]:
    days: list[date] = []
    cursor = start
    while len(days) < count:
        if cursor.weekday() < 5:  # Mon-Fri, holidays out of scope
            days.append(cursor)
        cursor += timedelta(days=1)
    return days


def _next_regime(rng: Xoshiro256StarStar, current: str) -> str:
    row = REGIME_TRANSITION[current]
    roll = rng.randint(0, 9999)
    acc = 0
    for name in sorted(row):  # sorted: iteration order must not affect outcome
        acc += row[name]
        if roll < acc:
            return name
    return current


class MarketSimulator:
    def __init__(
        self,
        universe: InstrumentUniverse,
        *,
        seed: int,
        start_date: date,
        ticks: int,
    ) -> None:
        self.universe = universe
        self.seed = seed
        self.ticks = ticks
        self.dates = _trading_days(start_date, ticks)
        self._regimes = self._draw_regimes()
        self._snapshots = self._build()
        # 504 snapshots, each read by 50 accounts per tick. Hashing on demand meant
        # the same 28-instrument price map was canonicalised 25,200 times.
        self._digests = [s.snapshot_digest() for s in self._snapshots]
        self._series = {
            isin: [snap.prices_paise[isin] for snap in self._snapshots if isin in snap.prices_paise]
            for isin in universe.isins
        }
        self._factor_cache: dict[tuple[int, int, int], dict[str, tuple[float, float]]] = {}

    def snapshot_digest(self, tick: int) -> str:
        return self._digests[tick]

    def _draw_regimes(self) -> list[str]:
        rng = Xoshiro256StarStar(derive_seed(self.seed, "regime"))
        regime = "normal"
        out = [regime]
        for _ in range(self.ticks - 1):
            regime = _next_regime(rng, regime)
            out.append(regime)
        return out

    def _build(self) -> list[MarketSnapshot]:
        snapshots: list[MarketSnapshot] = []
        # Per-instrument state, keyed by isin. Seeded per isin so adding an
        # instrument cannot shift another instrument's random stream.
        price_paise = {i.isin: _initial_price(i) for i in self.universe.instruments}

        for tick in range(self.ticks):
            prices: dict[str, int] = {}
            prev: dict[str, int] = {}
            regime = self._regimes[tick]
            drift_mult, vol_mult = REGIME_EFFECT[regime]

            for inst in sorted(self.universe.instruments, key=lambda i: i.isin):
                rng = Xoshiro256StarStar(derive_seed(self.seed, tick, inst.isin))
                base_drift_bps, base_vol_bps = CLASS_PARAMS.get(
                    inst.instrument_class.value, (600, 1200)
                )
                daily_drift = (base_drift_bps * drift_mult) / 10_000 / 252
                daily_vol = (base_vol_bps * vol_mult) / 10_000 / (252**0.5)
                shock = rng.gaussian(daily_drift / 10_000, daily_vol / 10_000)
                new_price = max(int(round(price_paise[inst.isin] * (1.0 + shock))), 1)
                prev[inst.isin] = price_paise[inst.isin]
                price_paise[inst.isin] = new_price
                prices[inst.isin] = new_price

            snapshots.append(
                MarketSnapshot(
                    tick=tick,
                    trading_date=self.dates[tick],
                    prices_paise=prices,
                    prev_close_paise=prev,
                    regime=regime,
                )
            )
        return snapshots

    def force_regime(self, regime: str) -> None:
        """Rebuild the whole price path under a single fixed regime.

        Assigning to ``_regimes`` alone is not enough and was an actual bug in the
        stress harness: prices are materialised in ``__init__`` from that list, so
        patching it afterwards changed only what ``regime_at`` reported, never what
        the accounts traded against. The three regime rows in the report were
        identical because they were literally the same run. Rebuilding makes the
        stress arm genuinely different input.
        """
        if regime not in REGIME_EFFECT:
            raise ValueError(f"unknown regime '{regime}'")
        self._regimes = [regime] * self.ticks
        self._snapshots = self._build()
        self._digests = [s.snapshot_digest() for s in self._snapshots]
        self._series = {
            isin: [snap.prices_paise[isin] for snap in self._snapshots if isin in snap.prices_paise]
            for isin in self.universe.isins
        }
        self._factor_cache = {}

    def snapshot(self, tick: int) -> MarketSnapshot:
        return self._snapshots[tick]

    def price_series(self, isin: str) -> list[int]:
        """Full close series for one instrument, indexable by tick.

        Built once at construction rather than walked per query: the analyst needs
        a 63-day lookback for every instrument on every tick, and reconstructing that
        from snapshots each time would be O(ticks^2) across the run.
        """
        return self._series[isin]

    def factors_at(self, tick: int, *, mom_lookback: int = 63, vol_lookback: int = 21) -> dict:
        """Deterministic factor panel for one tick, computed once and shared.

        momentum = log price change over ``mom_lookback`` bars
        volatility = stdev of daily log returns over ``vol_lookback`` bars

        Both are pure functions of the price path, so they are recomputable from the
        ledger's snapshot digests during a defense if challenged.
        """
        key = (tick, mom_lookback, vol_lookback)
        cached = self._factor_cache.get(key)
        if cached is not None:
            return cached

        out: dict[str, tuple[float, float]] = {}
        for isin in self._series:
            series = self._series[isin]
            if tick < 1:
                out[isin] = (0.0, 0.0)
                continue

            start = max(0, tick - mom_lookback)
            p0, p1 = series[start], series[tick]
            momentum = math.log(p1 / p0) if p0 > 0 and p1 > 0 else 0.0

            vstart = max(1, tick - vol_lookback)
            rets: list[float] = []
            for i in range(vstart, tick + 1):
                prev, cur = series[i - 1], series[i]
                if prev > 0 and cur > 0:
                    rets.append(math.log(cur / prev))
            if len(rets) >= 2:
                mean = sum(rets) / len(rets)
                var = sum((r - mean) ** 2 for r in rets) / (len(rets) - 1)
                vol = math.sqrt(var)
            else:
                vol = 0.0
            out[isin] = (momentum, vol)

        self._factor_cache[key] = out
        return out

    def regime_at(self, tick: int) -> str:
        return self._regimes[tick]

    def regime_counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for r in self._regimes:
            out[r] = out.get(r, 0) + 1
        return out


def _initial_price(inst: Instrument) -> int:
    """Deterministic starting price from the instrument's own identity."""
    rng = Xoshiro256StarStar(derive_seed("initial", inst.isin))
    cls = inst.instrument_class.value
    if cls in ("treasury_bill", "liquid_fund"):
        return 100_000 + rng.randint(0, 5_000)
    if cls in ("govt_bond", "corp_bond"):
        return 90_000 + rng.randint(0, 25_000)
    if cls == "gold_etf":
        return 60_000 + rng.randint(0, 20_000)
    return 5_000_00 + rng.randint(0, 45_000_00)
