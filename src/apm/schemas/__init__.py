"""Domain schemas. Everything downstream imports from here, never from a
submodule directly, so the public surface stays reviewable in one file.
"""

from __future__ import annotations

from .common import (
    BPS_PER_UNIT,
    PAISE_PER_RUPEE,
    StrictModel,
    bps_to_frac,
    canonical_bytes,
    canonical_digest,
    pct_to_bps,
    paise_to_rupees,
    rupees_to_paise,
)
from .ledger import (
    AnyPayload,
    EventType,
    ExecutionPayload,
    GateDecisionPayload,
    LedgerRecord,
    LedgerTail,
    RunSummaryPayload,
    StateTransitionPayload,
)
from .mandate import (
    AllocationCap,
    ClientBook,
    ClientMandate,
    InstrumentClass,
    InstrumentRiskTier,
    RiskGrade,
    SuitabilityCell,
    SuitabilityMatrix,
    SuitabilityPermission,
)
from .market import Instrument, InstrumentUniverse, MarketSnapshot
from .orders import (
    AccountState,
    Order,
    OrderBatch,
    OrderStatus,
    Position,
    Side,
)
from .rules import (
    GateOutcome,
    GateResult,
    Rule,
    RuleKind,
    RuleSeverity,
    RuleSet,
    Violation,
)

__all__ = [
    "AllocationCap",
    "AnyPayload",
    "AccountState",
    "BPS_PER_UNIT",
    "ClientBook",
    "ClientMandate",
    "EventType",
    "ExecutionPayload",
    "GateDecisionPayload",
    "GateOutcome",
    "GateResult",
    "Instrument",
    "InstrumentClass",
    "InstrumentRiskTier",
    "InstrumentUniverse",
    "LedgerRecord",
    "LedgerTail",
    "MarketSnapshot",
    "Order",
    "OrderBatch",
    "OrderStatus",
    "PAISE_PER_RUPEE",
    "Position",
    "RiskGrade",
    "Rule",
    "RuleKind",
    "RuleSeverity",
    "RuleSet",
    "RunSummaryPayload",
    "Side",
    "StateTransitionPayload",
    "StrictModel",
    "SuitabilityCell",
    "SuitabilityMatrix",
    "SuitabilityPermission",
    "Violation",
    "bps_to_frac",
    "canonical_bytes",
    "canonical_digest",
    "pct_to_bps",
    "paise_to_rupees",
    "rupees_to_paise",
]
