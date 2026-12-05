"""Append-only, hash-chained audit ledger schemas.

This is the answer to "how do you know nothing bypassed the gate". Two
mechanisms, both cheap, both testable:

1. **Hash chain.** Every record carries the digest of its predecessor. Rewriting,
   reordering or dropping a record breaks the chain at that point, so tampering
   and silent gaps are detectable by a single linear pass (I7).
2. **Decision binding.** A ``GATE_DECISION`` record stores the ruleset digest and
   the snapshot digest alongside the approved refs. A trade that appears in the
   ledger without a matching approval record is an orphan, and orphans are a
   test failure rather than a runtime surprise.

The ledger is append-only by API shape: there is no update and no delete. Records
are content-hashed independently of their position, so the same logical event
always produces the same ``record_digest`` regardless of when it is read back.
"""

from __future__ import annotations

from enum import Enum

from pydantic import Field

from .common import StrictModel, canonical_digest
from .rules import GateOutcome


class EventType(str, Enum):
    BOOK_LOAD = "book_load"
    TICK_START = "tick_start"
    GATE_DECISION = "gate_decision"
    EXECUTION = "execution"
    DUPLICATE_SUPPRESSED = "duplicate_suppressed"
    STATE_TRANSITION = "state_transition"
    TICK_END = "tick_end"
    RUN_SUMMARY = "run_summary"


class GateDecisionPayload(StrictModel):
    """One record per decision, carrying both what was proposed and what was cleared.

    Proposal and decision used to be separate records. Merging them is a 34% cut in
    ledger volume - the dominant cost in the run - and it is better audit design: the
    request and the verdict over it are written atomically, so there is no window in
    which a decision exists without the proposal it answered.
    """

    outcome: GateOutcome
    account_id: str
    tick: int = Field(ge=0)
    originating_agent: str = "execution"
    trigger: str = "none"
    #: Everything the agents asked for.
    proposed_order_ids: tuple[str, ...] = ()
    proposed_count: int = Field(default=0, ge=0)
    requested_notional_paise: int = 0
    risk_vetoed_count: int = Field(default=0, ge=0)
    #: What the kernel permitted.
    approved_order_refs: tuple[str, ...] = ()
    violation_count: int = Field(default=0, ge=0)
    violation_rule_ids: tuple[str, ...] = ()
    evaluated_rule_ids: tuple[str, ...] = ()
    blocking_count: int = Field(default=0, ge=0)
    fault_reason: str | None = None


class ExecutionPayload(StrictModel):
    order_id: str
    isin: str
    side: str
    quantity_units: int = Field(ge=0)
    fill_price_paise: int = Field(ge=0)
    notional_paise: int = Field(ge=0)
    idempotency_key: str
    cash_before_paise: int = Field(ge=0)
    cash_after_paise: int = Field(ge=0)


class StateTransitionPayload(StrictModel):
    """Post-tick account state, hashed so divergence is detectable."""

    account_id: str
    tick: int = Field(ge=0)
    cash_paise: int = Field(ge=0)
    nav_paise: int = Field(ge=0)
    position_count: int = Field(ge=0)
    #: Hash of the full AccountState. A mismatch on replay means nondeterminism.
    state_digest: str


class RunSummaryPayload(StrictModel):
    accounts: int = Field(ge=0)
    ticks: int = Field(ge=0)
    proposals: int = Field(ge=0)
    approvals: int = Field(ge=0)
    rejections: int = Field(ge=0)
    fail_closes: int = Field(ge=0)
    executions: int = Field(ge=0)
    duplicates_suppressed: int = Field(ge=0)
    #: Illegal batches the gate caught. A quality signal on the agents, not a
    #: compliance failure - nothing executed.
    violations_detected: int = Field(default=0, ge=0)
    #: Violating trades that reached the ledger. Must be zero.
    executed_breaches: int = Field(default=0, ge=0)
    #: Trades with no binding approval record. Must be zero.
    orphan_executions: int = Field(default=0, ge=0)
    seed: int = 0
    final_ledger_hash: str = ""


#: Explicit union. Annotating ``payload`` as the base ``StrictModel`` would let
#: pydantic coerce a subclass down to the base on nested validation, dropping the
#: subclass's fields and silently changing the record digest.
AnyPayload = (
GateDecisionPayload
    | ExecutionPayload
    | StateTransitionPayload
    | RunSummaryPayload
)


class LedgerRecord(StrictModel):
    """One immutable entry. The ledger is a tuple of these, nothing more."""

    seq: int = Field(ge=0)
    tick: int = Field(ge=0)
    event: EventType
    account_id: str | None = None

    payload: AnyPayload | None = None

    #: Content hash of ``payload`` alone, so two records with the same effect but
    #: different sequence numbers still compare equal on substance.
    payload_digest: str = ""

    #: Chain material.
    prev_record_hash: str = ""
    record_hash: str = ""

    #: Present on gate decisions.
    outcome: GateOutcome | None = None
    ruleset_digest: str | None = None
    snapshot_digest: str | None = None
    #: Present on executions. This is the key the idempotency guard checks (I3).
    idempotency_key: str | None = None

    def compute_record_hash(self) -> str:
        """Chain hash over this record's identity and its predecessor.

        Deliberately compact. An earlier version serialised the whole nested record
        three times per append (model_copy, model_dump_json, then a sorted re-dump),
        and that was the largest single cost in a 50x504 run.

        It still covers everything that matters, because ``payload_digest`` is itself a
        SHA-256 over the full payload:

        * mutate the payload       -> payload_digest stops matching (verify_chain)
        * mutate seq/tick/event/refs -> record_hash stops matching
        * reorder or drop a record -> prev_record_hash stops matching

        The trade is explicit: appending stays cheap, and the deeper payload
        re-verification happens once in ``verify_chain`` rather than 42,000 times in the
        hot loop.
        """
        return canonical_digest(
            {
                "seq": self.seq,
                "tick": self.tick,
                "event": self.event,
                "account_id": self.account_id,
                "payload_digest": self.payload_digest,
                "prev_record_hash": self.prev_record_hash,
                "outcome": self.outcome,
                "ruleset_digest": self.ruleset_digest,
                "snapshot_digest": self.snapshot_digest,
                "idempotency_key": self.idempotency_key,
            }
        )


class LedgerTail(StrictModel):
    """The immutable head pointer a writer must hold to append.

    Passing the tail explicitly rather than hiding it inside a mutable writer is
    what makes concurrent appends a design decision instead of an accident.
    """

    next_seq: int = Field(ge=0)
    last_record_hash: str = ""
