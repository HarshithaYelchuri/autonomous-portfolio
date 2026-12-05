"""Orders, positions and account state.

These are the objects the gate reasons about. Two properties are load-bearing:

* ``Order.idempotency_key`` is derived from content, not from a counter. Replaying
  an identical proposal produces the identical key, which is what lets a crash
  between "executed" and "recorded" be recovered without double-execution (I3).
* ``PortfolioState`` is immutable. Applying orders returns a new state. There is
  no in-place mutation anywhere in the system, so a concurrent reader can never
  observe a half-applied account.
"""

from __future__ import annotations

from enum import Enum

from pydantic import Field, model_validator

from .common import BPS_PER_UNIT, StrictModel, canonical_digest
from .mandate import InstrumentClass, InstrumentRiskTier


class Side(str, Enum):
    BUY = "buy"
    SELL = "sell"


class OrderStatus(str, Enum):
    PROPOSED = "proposed"
    APPROVED = "approved"
    REJECTED = "rejected"
    EXECUTED = "executed"
    #: Recorded but never applied, because a duplicate idempotency key was seen.
    SUPPRESSED_DUPLICATE = "suppressed_duplicate"


class Order(StrictModel):
    """A single instruction to trade a fixed quantity at a limit price."""

    order_id: str = Field(min_length=1)
    account_id: str = Field(min_length=1)
    isin: str = Field(min_length=1)
    instrument_class: InstrumentClass
    issuer: str = Field(min_length=1)
    risk_tier: InstrumentRiskTier
    side: Side
    #: Whole units. Never fractional - lot-size enforcement depends on it.
    quantity_units: int = Field(gt=0)
    #: Limit price in paise. The gate needs a price to value the trade without
    #  consulting the market snapshot a second time.
    limit_price_paise: int = Field(gt=0)

    #: Which agent produced it, and why. Recorded on every ledger write so an
    #: unsuitable trade can be traced to a component, not just to a rule.
    originating_agent: str = "unknown"
    rationale: str = ""
    #: Hash of the inputs that produced this order. Makes the proposal itself
    #: replayable, independent of the order id.
    proposal_digest: str = ""
    tick: int = Field(ge=0)

    @property
    def notional_paise(self) -> int:
        return self.quantity_units * self.limit_price_paise

    @property
    def signed_quantity(self) -> int:
        return self.quantity_units if self.side is Side.BUY else -self.quantity_units

    @property
    def signed_notional(self) -> int:
        return self.notional_paise if self.side is Side.BUY else -self.notional_paise

    def idempotency_key(self) -> str:
        """Content-derived key. Deliberately excludes ``originating_agent`` and
        ``rationale``: two agents proposing the economically identical order in
        the same tick must collapse to one execution, not two.
        """
        return canonical_digest(
            {
                "account_id": self.account_id,
                "isin": self.isin,
                "side": self.side,
                "quantity_units": self.quantity_units,
                "limit_price_paise": self.limit_price_paise,
                "tick": self.tick,
            }
        )


class Position(StrictModel):
    instrument_class: InstrumentClass
    issuer: str
    quantity_units: int = Field(ge=0)
    #: Average acquisition cost, paise per unit. Integer division remainder is
    #: carried in ``cost_residual_paise`` so cost basis never silently drifts.
    avg_cost_paise: int = Field(ge=0)
    last_price_paise: int = Field(ge=0)

    @property
    def market_value_paise(self) -> int:
        return self.quantity_units * self.last_price_paise


class AccountState(StrictModel):
    """Complete, immutable state of one account at one tick."""

    account_id: str
    tick: int = Field(ge=0)
    cash_paise: int = Field(ge=0)
    #: isin -> position. Empty dict is a valid all-cash account.
    positions: dict[str, Position] = Field(default_factory=dict)
    #: Cumulative traded notional, used by the turnover rule.
    cumulative_traded_notional_paise: int = Field(default=0, ge=0)
    #: Rolling window bookkeeping for annualised turnover.
    turnover_window_start_tick: int = 0
    turnover_window_notional_paise: int = Field(default=0, ge=0)
    #: High-water mark for drawdown governance, paise.
    nav_high_water_paise: int = Field(default=0, ge=0)

    @property
    def invested_value_paise(self) -> int:
        return sum(p.market_value_paise for p in self.positions.values())

    @property
    def nav_paise(self) -> int:
        return self.cash_paise + self.invested_value_paise

    def weight_bps(self, isin: str) -> int:
        nav = self.nav_paise
        if nav <= 0:
            return 0
        pos = self.positions.get(isin)
        if pos is None:
            return 0
        return int(pos.market_value_paise * BPS_PER_UNIT // nav)

    def class_weight_bps(self, cls_: InstrumentClass) -> int:
        nav = self.nav_paise
        if nav <= 0:
            return 0
        value = sum(
            p.market_value_paise for p in self.positions.values() if p.instrument_class is cls_
        )
        return int(value * BPS_PER_UNIT // nav)

    def issuer_weight_bps(self, issuer: str) -> int:
        nav = self.nav_paise
        if nav <= 0:
            return 0
        value = sum(
            p.market_value_paise for p in self.positions.values() if p.issuer == issuer
        )
        return int(value * BPS_PER_UNIT // nav)

    def cash_weight_bps(self) -> int:
        nav = self.nav_paise
        if nav <= 0:
            return BPS_PER_UNIT
        return int(self.cash_paise * BPS_PER_UNIT // nav)


class OrderBatch(StrictModel):
    """One account's proposals at one tick. The unit the gate evaluates."""

    account_id: str
    tick: int = Field(ge=0)
    orders: tuple[Order, ...] = ()
    #: Why this batch exists - rebalance trigger, signal change, cash sweep.
    trigger: str = "none"

    @model_validator(mode="after")
    def _account_matches(self):
        for o in self.orders:
            if o.account_id != self.account_id:
                raise ValueError(
                    f"order {o.order_id} belongs to {o.account_id}, "
                    f"batch belongs to {self.account_id}"
                )
        return self

    @property
    def refs(self) -> tuple[str, ...]:
        return tuple(o.order_id for o in self.orders)
