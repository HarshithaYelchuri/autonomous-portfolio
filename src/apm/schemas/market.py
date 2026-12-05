"""Market data schemas.

A ``MarketSnapshot`` is the only view of the outside world the pipeline ever
sees. It is immutable and content-hashed, which gives us two things:

* The gate can be called with a snapshot and nothing else - no clock, no global,
  no network. That is what makes it a pure function and therefore testable.
* ``snapshot_digest`` appears in every ledger record, so a decision can be
  re-derived months later from the audit trail alone.

Prices are integer paise. A bond quoted at 101.4350 for a 100 face value is
stored as 10143.50 paise -> 10144 rounded half-up at construction, with the
rounding rule fixed in one place rather than scattered across the codebase.
"""

from __future__ import annotations

from datetime import date

from pydantic import Field

from .common import StrictModel
from .mandate import InstrumentClass, InstrumentRiskTier


class Instrument(StrictModel):
    isin: str = Field(min_length=1, pattern=r"^[A-Z]{2}[A-Z0-9]{10}$")
    name: str
    instrument_class: InstrumentClass
    #: Issuer drives concentration limits. For a corporate bond this is the
    #: obligor, not the paying agent.
    issuer: str
    risk_tier: InstrumentRiskTier
    #: Face value in paise, relevant for the fixed-income instruments.
    face_value_paise: int = Field(default=100_000, gt=0)
    #: Coupon in basis points of face, annual. 0 for equities.
    coupon_bps: int = Field(default=0, ge=0)
    maturity_years: float | None = None
    lot_size_units: int = Field(default=1, ge=1)
    #: T+ settlement cycles. Modelled so the execution agent has a real
    #: constraint to respect rather than an imaginary one.
    settlement_days: int = Field(default=1, ge=0)


class InstrumentUniverse(StrictModel):
    universe_id: str = "india-default"
    as_of: date
    instruments: tuple[Instrument, ...] = Field(min_length=1)

    def by_isin(self, isin: str) -> Instrument:
        for i in self.instruments:
            if i.isin == isin:
                return i
        raise KeyError(isin)

    def has(self, isin: str) -> bool:
        return any(i.isin == isin for i in self.instruments)

    @property
    def isins(self) -> tuple[str, ...]:
        return tuple(i.isin for i in self.instruments)


class MarketSnapshot(StrictModel):
    """Immutable prices for one tick. The gate's only external input."""

    tick: int = Field(ge=0)
    trading_date: date
    #: isin -> last price, paise. Instruments absent from this map are treated
    #: as unpriceable, and any order touching them is rejected rather than
    #: valued at zero - a stale zero would let a concentration limit be evaded.
    prices_paise: dict[str, int] = Field(default_factory=dict)
    #: isin -> previous close, paise. Needed for the returns the analyst uses.
    prev_close_paise: dict[str, int] = Field(default_factory=dict)
    #: A synthetic market-wide stress factor, present so the stress harness can
    #: drive regimes without inventing a second simulator.
    regime: str = "normal"

    def price(self, isin: str) -> int | None:
        return self.prices_paise.get(isin)

    def is_priceable(self, isin: str) -> bool:
        p = self.prices_paise.get(isin)
        return p is not None and p > 0

    def snapshot_digest(self) -> str:
        return self.digest()
