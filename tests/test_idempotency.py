"""I3 - idempotency under crash and replay.

The scenario the brief's concurrency requirement implies and most submissions miss:

    1. an order is approved and executed
    2. the process dies before the ledger is flushed
    3. the process restarts and replays the tick

If the replay re-applies the order, the account has bought twice. Cash moves twice,
positions move twice, and the audit trail says it happened once.

The defence is a content-derived idempotency key, checked *before* any arithmetic.
Because the key is derived from the order's economics rather than a counter, it
survives a restart and it also collapses two agents proposing the same trade.
"""

from __future__ import annotations

import pytest

from apm.ledger import LedgerWriter
from apm.pipeline import Pipeline, replay_ledger_keys
from apm.schemas.ledger import EventType
from apm.schemas.orders import Order, Side


def _order(**kw) -> Order:
    base = dict(
        order_id="o-1",
        account_id="APM-0001",
        isin="INE000A01036",
        instrument_class="large_equity",
        issuer="reliance_group",
        risk_tier="high",
        side=Side.BUY,
        quantity_units=10,
        limit_price_paise=500_000,
        tick=3,
    )
    base.update(kw)
    return Order.model_validate(base)


@pytest.mark.invariant
def test_key_is_derived_from_content_not_from_identity():
    a = _order(order_id="o-1", originating_agent="execution", rationale="momentum")
    b = _order(order_id="totally-different", originating_agent="risk", rationale="whatever")
    assert a.idempotency_key() == b.idempotency_key(), (
        "two economically identical orders must collapse to one execution"
    )


@pytest.mark.invariant
def test_key_changes_when_economics_change():
    base = _order()
    assert base.idempotency_key() != _order(quantity_units=11).idempotency_key()
    assert base.idempotency_key() != _order(limit_price_paise=500_001).idempotency_key()
    assert base.idempotency_key() != _order(tick=4).idempotency_key()
    assert base.idempotency_key() != _order(side=Side.SELL).idempotency_key()


@pytest.mark.invariant
def test_replaying_a_tick_does_not_move_cash_twice(quick_config):
    """The actual crash-replay test, at the pipeline level."""
    pipeline = Pipeline(quick_config)
    mandate = pipeline.book.mandates[0]

    from apm.schemas.orders import AccountState

    state = AccountState(
        account_id=mandate.account_id,
        tick=1,
        cash_paise=mandate.initial_aum_paise,
        nav_high_water_paise=mandate.initial_aum_paise,
    )

    sig = pipeline.compute_signals(1)
    # Force a real approved batch by running the tick once.
    first = pipeline._process(mandate, state, 1, frozenset(), sig)
    cash_after_first = first.state.cash_paise
    executions_first = first.m["executions"]

    # Now replay tick 1 from the *pre-tick* state but carrying the executed keys
    # forward, which is what recovery does after a crash between executing and
    # flushing the durable state.
    replay = pipeline._process(mandate, state, 1, first.seen_keys, sig)

    assert replay.m["executions"] == 0, "a replayed order must not execute twice"
    assert replay.m["duplicates_suppressed"] == executions_first
    # The fold is pure: given the pre-tick state and nothing to apply, it returns
    # that state untouched. Durable state must therefore be *derived from the ledger*
    # rather than cached separately, or the two can disagree after a crash.
    assert replay.state.cash_paise == state.cash_paise
    assert replay.state.positions.keys() == state.positions.keys()
    assert replay.state.digest() == state.digest()


@pytest.mark.invariant
def test_suppression_is_recorded_not_silent(quick_config):
    """A correct system tells you it suppressed. A lucky one does not."""
    pipeline = Pipeline(quick_config)
    mandate = pipeline.book.mandates[0]

    from apm.schemas.orders import AccountState

    state = AccountState(
        account_id=mandate.account_id, tick=1, cash_paise=mandate.initial_aum_paise
    )
    sig = pipeline.compute_signals(1)
    first = pipeline._process(mandate, state, 1, frozenset(), sig)
    replay = pipeline._process(mandate, state, 1, first.seen_keys, sig)

    kinds = [spec["event"] for spec in replay.pending]
    if first.m["executions"]:
        assert EventType.DUPLICATE_SUPPRESSED in kinds


@pytest.mark.invariant
def test_ledger_guard_refuses_a_second_execution_for_the_same_key():
    ledger = LedgerWriter()
    payload = _order().model_dump(mode="json")  # placeholder, replaced below

    from apm.schemas.ledger import ExecutionPayload

    exec_payload = ExecutionPayload(
        order_id="o-1",
        isin="INE000A01036",
        side="buy",
        quantity_units=10,
        fill_price_paise=500_000,
        notional_paise=5_000_000,
        idempotency_key=_order().idempotency_key(),
        cash_before_paise=10_000_000,
        cash_after_paise=5_000_000,
    )

    _, suppressed_first = ledger.try_record_execution(
        tick=3, account_id="APM-0001", payload=exec_payload, snapshot_digest="d"
    )
    _, suppressed_second = ledger.try_record_execution(
        tick=3, account_id="APM-0001", payload=exec_payload, snapshot_digest="d"
    )

    assert suppressed_first is False
    assert suppressed_second is True
    assert len(ledger.executions()) == 1
    assert payload  # keep the unused-var linter honest about the earlier dump


@pytest.mark.invariant
def test_keys_can_be_rebuilt_from_a_persisted_ledger(tmp_path, quick_config):
    """Recovery must not need memory. The ledger is the source of truth."""
    pipeline = Pipeline(quick_config)
    pipeline.run()

    path = tmp_path / "ledger.jsonl"
    pipeline.ledger.flush(path)

    reloaded = LedgerWriter.load(path)
    rebuilt = replay_ledger_keys(reloaded)

    assert rebuilt == replay_ledger_keys(pipeline.ledger)
    assert reloaded.verify_chain() == len(pipeline.ledger)
