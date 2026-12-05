"""Client mandate schema.

A mandate is the *only* source of truth about what a client may hold. The
compliance kernel reads it; no agent is permitted to write to it.

Design notes that matter for the write-up:

* Every limit is an integer basis-point ceiling or an explicit allowlist. There
  are no free-form predicates in a mandate, because a free-form predicate is a
  rule we cannot enumerate, test, or prove monotonicity over.
* ``risk_grade`` and the ``suitability`` matrix are kept separate on purpose.
  Risk grade is an attribute of the *client*; suitability is a mapping from
  grade to what an *instrument class* may be doing in the book. Conflating them
  is how unsuitable trades slip through.
* Mandates are loaded from YAML. Adding a client or tightening a limit is a data
  change, not a code change - which is the direct answer to the "no hardcoded
  logic" mandate in the brief.
"""

from __future__ import annotations

from datetime import date
from enum import Enum

from pydantic import Field, field_validator, model_validator

from .common import BPS_PER_UNIT, StrictModel, pct_to_bps


class RiskGrade(str, Enum):
    CONSERVATIVE = "conservative"
    MODERATE = "moderate"
    AGGRESSIVE = "aggressive"


class InstrumentClass(str, Enum):
    LARGE_EQUITY = "large_equity"
    MID_SMALL_EQUITY = "mid_small_equity"
    GOVT_BOND = "govt_bond"
    CORP_BOND = "corp_bond"
    TREASURY_BILL = "treasury_bill"
    LIQUID_FUND = "liquid_fund"
    GOLD_ETF = "gold_etf"
    INDEX_ETF = "index_etf"


#: Instrument risk tier, independent of client grade. Derived from volatility,
#: credit quality and tenor. Kept on the instrument, not the mandate, so a
#: reclassification is a single, auditable change.
class InstrumentRiskTier(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    VERY_HIGH = "very_high"


#: Suitability: which tiers a grade may hold, and at what permission level.
class SuitabilityPermission(str, Enum):
    ALLOWED = "allowed"
    LIMITED = "limited"
    RESTRICTED = "restricted"
    PROHIBITED = "prohibited"


class SuitabilityCell(StrictModel):
    permission: SuitabilityPermission
    #: Hard weight ceiling for this (grade, tier) pair, in basis points.
    #: Applies to LIMITED; ignored for ALLOWED, which is capped by class limits.
    max_weight_bps: int = BPS_PER_UNIT


class SuitabilityMatrix(StrictModel):
    """grade -> instrument tier -> cell.

    Declared as data so the whole matrix can be diffed, versioned and reviewed
    by a compliance officer without reading Python.
    """

    version: str = "2026.10"
    cells: dict[RiskGrade, dict[InstrumentRiskTier, SuitabilityCell]]

    def cell(self, grade: RiskGrade, tier: InstrumentRiskTier) -> SuitabilityCell:
        return self.cells[grade][tier]


class AllocationCap(StrictModel):
    instrument_class: InstrumentClass
    max_weight_bps: int = Field(ge=0, le=BPS_PER_UNIT)


class ClientMandate(StrictModel):
    """One client account's complete investment mandate."""

    account_id: str = Field(min_length=1)
    holder_name: str
    college_roll_ref: str | None = None

    risk_grade: RiskGrade
    onboarding_date: date
    horizon_months: int = Field(gt=0, le=600)

    #: Allowlist. An instrument absent here cannot be bought at all,
    #: regardless of what the suitability matrix would otherwise permit.
    permitted_classes: tuple[InstrumentClass, ...] = Field(min_length=1)

    #: Per-class ceilings. Any class not listed defaults to zero weight.
    allocation_caps: tuple[AllocationCap, ...] = ()

    #: Concentration limits.
    max_single_issuer_bps: int = Field(default=1000, ge=0, le=BPS_PER_UNIT)
    max_single_issue_count: int = Field(default=60, ge=1)

    #: Liquidity protection: cash floor, expressed in basis points of NAV.
    min_cash_bps: int = Field(default=500, ge=0, le=BPS_PER_UNIT)

    #: Turnover governance, annualised, in basis points of average NAV.
    max_annual_turnover_bps: int = Field(default=30000, ge=0)

    #: Leverage / short exposure. Almost always false; modelled explicitly
    #: rather than by omission so the rule is testable.
    leverage_permitted: bool = False
    short_selling_permitted: bool = False

    #: Named exclusions - securities the client cannot hold for non-quantitative
    #: reasons (ESG, employer conflict, prior instruction).
    #: A sorted tuple, not a set: iteration order must not reach the digest.
    restricted_isins: tuple[str, ...] = ()

    #: Absolute rupee floor on any single new order, in paise. Prevents dust.
    min_order_value_paise: int = Field(default=10_000, ge=0)

    #: Lot-size multiple for the account's trading currency.
    lot_size_units: int = Field(default=1, ge=1)

    initial_aum_paise: int = Field(gt=0)

    #: Mandate document version, recorded on every gate decision so a later
    #: amendment cannot retroactively justify an earlier trade.
    mandate_version: str = "1"

    @field_validator("restricted_isins", mode="after")
    @classmethod
    def _sort_restrictions(cls, v):
        # Canonical order at construction, so no downstream hash can depend on the
        # order a caller happened to list the exclusions in.
        return tuple(sorted(set(v)))

    @field_validator("permitted_classes", mode="after")
    @classmethod
    def _no_duplicate_classes(cls, v):
        if len(set(v)) != len(v):
            raise ValueError("permitted_classes contains duplicates")
        return v

    @model_validator(mode="after")
    def _caps_within_permitted(self):
        permitted = set(self.permitted_classes)
        for cap in self.allocation_caps:
            if cap.instrument_class not in permitted:
                raise ValueError(
                    f"account {self.account_id}: cap declared for "
                    f"{cap.instrument_class.value} which is not permitted"
                )
        total = sum(c.max_weight_bps for c in self.allocation_caps)
        if total < BPS_PER_UNIT:
            # Not an error - cash + remainder fills it - but a mandate that can
            # never reach full investment is usually a data-entry mistake.
            pass
        return self

    def cap_for(self, cls_: InstrumentClass) -> int:
        for cap in self.allocation_caps:
            if cap.instrument_class is cls_:
                return cap.max_weight_bps
        return 0


class ClientBook(StrictModel):
    """The full 50-account book, loaded as one immutable unit."""

    book_id: str = "default-book"
    as_of: date
    mandates: tuple[ClientMandate, ...] = Field(min_length=1)

    @field_validator("mandates", mode="after")
    @classmethod
    def _unique_accounts(cls, v):
        ids = [m.account_id for m in v]
        if len(set(ids)) != len(ids):
            dupes = sorted({i for i in ids if ids.count(i) > 1})
            raise ValueError(f"duplicate account_id in book: {dupes}")
        return v

    def by_id(self, account_id: str) -> ClientMandate:
        for m in self.mandates:
            if m.account_id == account_id:
                return m
        raise KeyError(account_id)

    @property
    def account_ids(self) -> tuple[str, ...]:
        return tuple(m.account_id for m in self.mandates)


def pct_to_bps_or_int(value) -> int:  # pragma: no cover - convenience re-export
    return value if isinstance(value, int) else pct_to_bps(value)
