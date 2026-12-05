"""I7 chain integrity and I9 orphan-execution detection.

The ledger is the only evidence that the gate was actually consulted. Two failure
modes matter:

* someone edits, reorders or drops a record after the fact
* a trade reaches the ledger without a matching approval naming it

The first is caught by the hash chain, the second by ``find_orphans``. Both are
cheap enough to run on every build.
"""

from __future__ import annotations

import json

import pytest

from apm.ledger import ChainBroken, GENESIS_HASH, LedgerWriter
from apm.pipeline import Pipeline
from apm.schemas.ledger import EventType, ExecutionPayload, GateDecisionPayload
from apm.schemas.rules import GateOutcome


@pytest.mark.invariant
def test_fresh_chain_verifies(quick_config):
    pipeline = Pipeline(quick_config)
    pipeline.run()
    count = pipeline.ledger.verify_chain()
    assert count == len(pipeline.ledger)
    assert count > 0


@pytest.mark.invariant
def test_tampering_with_a_record_breaks_the_chain(quick_config):
    pipeline = Pipeline(quick_config)
    pipeline.run()
    original = list(pipeline.ledger.records)

    # Edit one field of a record in the middle, keeping its stored hash intact.
    index = len(original) // 2
    victim = original[index]
    tampered = victim.model_copy(update={"tick": victim.tick + 1})
    pipeline.ledger._records[index] = tampered

    with pytest.raises(ChainBroken) as excinfo:
        pipeline.ledger.verify_chain()
    assert excinfo.value.index == index


@pytest.mark.invariant
def test_dropping_a_record_breaks_the_chain(quick_config):
    pipeline = Pipeline(quick_config)
    pipeline.run()
    del pipeline.ledger._records[len(pipeline.ledger) // 3]

    with pytest.raises(ChainBroken):
        pipeline.ledger.verify_chain()


@pytest.mark.invariant
def test_reordering_breaks_the_chain(quick_config):
    pipeline = Pipeline(quick_config)
    pipeline.run()
    recs = pipeline.ledger._records
    recs[2], recs[3] = recs[3], recs[2]

    with pytest.raises(ChainBroken):
        pipeline.ledger.verify_chain()


@pytest.mark.invariant
def test_chain_links_to_genesis():
    ledger = LedgerWriter()
    assert ledger.head_hash == GENESIS_HASH
    first = ledger.append(tick=0, event=EventType.TICK_START)
    assert first.prev_record_hash == GENESIS_HASH
    assert ledger.verify_chain() == 1


@pytest.mark.invariant
def test_no_execution_lacks_an_approval(quick_config):
    """The concrete form of "nothing bypassed the gate"."""
    pipeline = Pipeline(quick_config)
    pipeline.run()
    assert pipeline.ledger.find_orphans() == []


@pytest.mark.invariant
def test_orphan_detection_actually_fires():
    """A detector that never fires proves nothing. Construct a bypass and catch it."""
    ledger = LedgerWriter()

    payload = ExecutionPayload(
        order_id="rogue-1",
        isin="INE000A01036",
        side="buy",
        quantity_units=1,
        fill_price_paise=100,
        notional_paise=100,
        idempotency_key="rogue-key",
        cash_before_paise=1000,
        cash_after_paise=900,
    )
    # An execution written with no preceding gate decision that names it.
    ledger.append(
        tick=0,
        event=EventType.EXECUTION,
        account_id="APM-0001",
        payload=payload,
        idempotency_key="rogue-key",
    )

    orphans = ledger.find_orphans()
    assert len(orphans) == 1
    assert "rogue-1" in orphans[0]

    # And the legitimate path is clean.
    ledger.append(
        tick=0,
        event=EventType.GATE_DECISION,
        account_id="APM-0001",
        outcome=GateOutcome.APPROVED,
        payload=GateDecisionPayload(
            outcome=GateOutcome.APPROVED,
            account_id="APM-0001",
            tick=0,
            proposed_order_ids=("rogue-1",),
            approved_order_refs=("rogue-1",),
            evaluated_rule_ids=("r",),
        ),
    )
    assert ledger.find_orphans() == []


@pytest.mark.invariant
def test_ledger_round_trips_through_disk(tmp_path, quick_config):
    pipeline = Pipeline(quick_config)
    metrics = pipeline.run()

    path = tmp_path / "ledger.jsonl"
    written = pipeline.ledger.flush(path)
    assert written == len(pipeline.ledger)

    reloaded = LedgerWriter.load(path)
    assert reloaded.head_hash == metrics.final_ledger_hash
    assert reloaded.verify_chain() == written


def test_ledger_lines_are_sorted_json(quick_config, tmp_path):
    """Byte-stable output so a diff of two runs is meaningful."""
    pipeline = Pipeline(quick_config)
    pipeline.run()
    path = tmp_path / "ledger.jsonl"
    pipeline.ledger.flush(path)

    for line in path.read_text(encoding="utf-8").splitlines():
        parsed = json.loads(line)
        assert line == json.dumps(parsed, sort_keys=True)
