"""Append-only hash-chained ledger writer.

Two independent guarantees, both verified in ``tests/``:

Chain integrity (I7)
    Each record's ``record_hash`` covers ``prev_record_hash``. Editing, dropping
    or reordering any record invalidates every hash after it. ``verify_chain`` is
    a single linear pass and returns the exact index of the first break.

Idempotency (I3)
    ``record_execution`` refuses to write a second EXECUTION for an idempotency key
    it has already seen, and reports the suppression instead. Combined with the
    crash-replay test this is what prevents a double fill when the process dies
    between executing an order and recording it.

The writer keeps the chain in memory and flushes JSONL. There is deliberately no
update or delete method - the API shape is the guarantee.
"""

from __future__ import annotations

import json
from pathlib import Path

from .schemas.ledger import (
    AnyPayload,
    EventType,
    ExecutionPayload,
    GateDecisionPayload,
    LedgerRecord,
    LedgerTail,
)
from .schemas.rules import GateOutcome

_GATE_PAYLOAD = GateDecisionPayload
_EXEC_PAYLOAD = ExecutionPayload

GENESIS_HASH = "0" * 64


class ChainBroken(Exception):
    def __init__(self, index: int, expected: str, actual: str) -> None:
        super().__init__(
            f"ledger chain broken at index {index}: expected {expected[:12]}.. got {actual[:12]}.."
        )
        self.index = index
        self.expected = expected
        self.actual = actual


class LedgerWriter:
    """In-memory chain with JSONL flush.

    Not thread-safe by accident of design rather than by omission: the pipeline
    gives each account its own writer and merges deterministically at tick end, so
    no two threads ever contend on one chain. A shared mutable chain would be the
    exact bug the concurrency section is meant to demonstrate avoiding.
    """

    def __init__(self) -> None:
        self._records: list[LedgerRecord] = []
        self._seen_execution_keys: set[str] = set()
        self._seen_decision_keys: set[str] = set()

    # -- read side ---------------------------------------------------------

    @property
    def records(self) -> tuple[LedgerRecord, ...]:
        return tuple(self._records)

    def __len__(self) -> int:
        return len(self._records)

    @property
    def tail(self) -> LedgerTail:
        return LedgerTail(
            next_seq=len(self._records),
            last_record_hash=self._records[-1].record_hash if self._records else GENESIS_HASH,
        )

    @property
    def head_hash(self) -> str:
        return self.tail.last_record_hash

    def executions(self) -> tuple[LedgerRecord, ...]:
        return tuple(r for r in self._records if r.event is EventType.EXECUTION)

    def decisions(self) -> tuple[LedgerRecord, ...]:
        return tuple(r for r in self._records if r.event is EventType.GATE_DECISION)

    def has_execution(self, idempotency_key: str) -> bool:
        return idempotency_key in self._seen_execution_keys

    # -- write side --------------------------------------------------------

    def append(
        self,
        *,
        tick: int,
        event: EventType,
        payload: AnyPayload | None = None,
        account_id: str | None = None,
        outcome: GateOutcome | None = None,
        ruleset_digest: str | None = None,
        snapshot_digest: str | None = None,
        idempotency_key: str | None = None,
    ) -> LedgerRecord:
        tail = self.tail
        payload_digest = payload.digest() if payload is not None else ""

        provisional = LedgerRecord(
            seq=tail.next_seq,
            tick=tick,
            event=event,
            account_id=account_id,
            payload=payload,
            payload_digest=payload_digest,
            prev_record_hash=tail.last_record_hash,
            record_hash="",
            outcome=outcome,
            ruleset_digest=ruleset_digest,
            snapshot_digest=snapshot_digest,
            idempotency_key=idempotency_key,
        )
        committed = provisional.model_copy(update={"record_hash": provisional.compute_record_hash()})
        self._records.append(committed)
        if idempotency_key is not None and event is EventType.EXECUTION:
            self._seen_execution_keys.add(idempotency_key)
        return committed

    def try_record_execution(self, *, tick: int, account_id: str, payload, snapshot_digest: str):
        """Record an execution unless this idempotency key already ran.

        Returns ``(record, suppressed)``. Suppression is an *observable* event -
        it is written to the ledger rather than swallowed, so a replay is visible
        in the audit trail instead of being silently correct.
        """
        key = payload.idempotency_key
        if key in self._seen_execution_keys:
            rec = self.append(
                tick=tick,
                event=EventType.DUPLICATE_SUPPRESSED,
                account_id=account_id,
                payload=payload,
                snapshot_digest=snapshot_digest,
                idempotency_key=key,
            )
            return rec, True
        rec = self.append(
            tick=tick,
            event=EventType.EXECUTION,
            account_id=account_id,
            payload=payload,
            snapshot_digest=snapshot_digest,
            idempotency_key=key,
        )
        return rec, False

    # -- integrity ---------------------------------------------------------

    def verify_chain(self) -> int:
        """Recompute every hash. Returns record count, or raises ChainBroken.

        Because ``record_hash`` now covers ``payload_digest`` rather than the payload
        bytes, this is where the payload is re-derived and compared. Verification is
        the place to pay for depth: it runs once per run, not once per append.
        """
        prev = GENESIS_HASH
        for index, rec in enumerate(self._records):
            if rec.prev_record_hash != prev:
                raise ChainBroken(index, prev, rec.prev_record_hash)

            expected_payload = rec.payload.digest() if rec.payload is not None else ""
            if rec.payload_digest != expected_payload:
                raise ChainBroken(index, expected_payload, rec.payload_digest)

            if rec.record_hash != rec.compute_record_hash():
                raise ChainBroken(index, rec.compute_record_hash(), rec.record_hash)
            prev = rec.record_hash
        return len(self._records)

    def find_orphans(self) -> list[str]:
        """Executions whose account/tick has no gate decision binding them.

        This is the concrete form of "nothing bypassed the gate": every execution
        must be covered by an approval that names its order ref.
        """
        approved: set[tuple[str, int, str]] = set()
        for rec in self._records:
            if rec.event is EventType.GATE_DECISION and isinstance(rec.payload, _GATE_PAYLOAD):
                for ref in rec.payload.approved_order_refs:
                    approved.add((rec.account_id or "", rec.tick, ref))

        orphans: list[str] = []
        for rec in self._records:
            if rec.event is EventType.EXECUTION and isinstance(rec.payload, _EXEC_PAYLOAD):
                probe = (rec.account_id or "", rec.tick, rec.payload.order_id)
                if probe not in approved:
                    orphans.append(f"seq={rec.seq} order={rec.payload.order_id}")
        return orphans

    # -- persistence -------------------------------------------------------

    def find_breaching_executions(self) -> list[str]:
        """Executions bound to a gate decision that carried blocking violations.

        This is the independent check behind I1. ``approved_order_refs`` being
        non-empty already implies a clean decision, but deriving the answer from
        the written ledger rather than from the in-memory return value means a bug
        in how decisions are recorded cannot hide a real breach.
        """
        clean: dict[tuple[str, int, str], bool] = {}
        for rec in self._records:
            if rec.event is EventType.GATE_DECISION and isinstance(rec.payload, _GATE_PAYLOAD):
                tainted = rec.payload.blocking_count > 0
                for ref in rec.payload.approved_order_refs:
                    clean[(rec.account_id or "", rec.tick, ref)] = tainted

        bad: list[str] = []
        for rec in self._records:
            if rec.event is EventType.EXECUTION and isinstance(rec.payload, _EXEC_PAYLOAD):
                probe = (rec.account_id or "", rec.tick, rec.payload.order_id)
                if clean.get(probe, True):
                    bad.append(f"seq={rec.seq} order={rec.payload.order_id}")
        return bad

    def flush(self, path: Path) -> int:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8", newline="\n") as fh:
            for rec in self._records:
                fh.write(json.dumps(json.loads(rec.model_dump_json()), sort_keys=True))
                fh.write("\n")
        return len(self._records)

    @classmethod
    def load(cls, path: Path) -> "LedgerWriter":
        writer = cls()
        with path.open("r", encoding="utf-8") as fh:
            for line in fh:
                if not line.strip():
                    continue
                writer._records.append(LedgerRecord.model_validate_json(line))
                rec = writer._records[-1]
                if rec.event is EventType.EXECUTION and rec.idempotency_key:
                    writer._seen_execution_keys.add(rec.idempotency_key)
        return writer
