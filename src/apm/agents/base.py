"""Agent contract.

Every agent is a pure function of its inputs. The base class exists to make the
restriction structural rather than advisory: an agent receives a frozen context
and returns proposals. It has no reference to the ledger, the gate, or any
mutable runtime state, so it *cannot* record its own work or clear its own trade.

That is the "separation of intelligence from authority" the write-up rests on,
enforced by the type signatures rather than by code review.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

from ..schemas.mandate import ClientMandate, SuitabilityMatrix
from ..schemas.market import InstrumentUniverse, MarketSnapshot
from ..schemas.orders import AccountState, OrderBatch


@dataclass(frozen=True)
class AgentContext:
    """Read-only inputs an agent may consult.

    ``suitability`` is provided so agents can *aim* to be compliant. It is not
    delegation: the gate re-derives every judgement from the same data, so an agent
    that ignores its context changes performance, never legality.

    ``limits`` is the mandate folded through the active rule set. Agents size against
    this rather than against the raw mandate, which is what keeps proposals and
    enforcement agreeing by construction.
    """

    mandate: ClientMandate
    state: AccountState
    snapshot: MarketSnapshot
    universe: InstrumentUniverse
    tick: int
    suitability: SuitabilityMatrix | None = None
    limits: object | None = None
    #: isin -> (momentum, volatility), computed once per tick from the price path.
    factors: dict[str, tuple[float, float]] | None = None
    #: Signals produced upstream this tick, keyed by instrument.
    signals: dict[str, float] | None = None


class Agent(ABC):
    """Base class. ``name`` is recorded on every proposal for attribution."""

    name: str = "agent"

    @abstractmethod
    def propose(self, ctx: AgentContext) -> OrderBatch:
        """Return this agent's contribution for the tick. Never mutate anything."""
