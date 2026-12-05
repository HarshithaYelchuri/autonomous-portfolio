"""Schema and canonicalisation tests.

These look trivial and are not. Every invariant downstream is expressed as a hash
comparison, so if canonicalisation is unstable, order-dependent, or lossy, then I3,
I5 and I7 are all silently broken while still appearing to pass.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from apm.schemas.common import (
    StrictModel,
    canonical_digest,
    pct_to_bps,
    paise_to_rupees,
    rupees_to_paise,
)
from apm.schemas.market import MarketSnapshot
from pydantic import ValidationError


class _Point(StrictModel):
    x: int
    y: int


def test_dict_key_order_does_not_change_digest():
    a = canonical_digest({"x": 1, "y": 2, "z": 3})
    b = canonical_digest({"z": 3, "y": 2, "x": 1})
    assert a == b, "canonical form must be key-sorted or hashes are scheduling-dependent"


def test_nested_structures_are_canonicalised():
    outer = {"b": {"n": [3, 2, 1]}, "a": "text"}
    reordered = {"a": "text", "b": {"n": [3, 2, 1]}}
    assert canonical_digest(outer) == canonical_digest(reordered)
    # Lists keep their order - that is meaningful data, not noise.
    assert canonical_digest({"n": [1, 2]}) != canonical_digest({"n": [2, 1]})


def test_extra_field_is_rejected_not_ignored():
    """A typo in a YAML limit must fail loudly.

    If `max_single_issuer_bps` were silently accepted as an unknown key, the model
    would fall back to its default and quietly permit concentration.
    """
    with pytest.raises(ValidationError):
        _Point.model_validate({"x": 1, "y": 2, "z": 3})


def test_models_are_immutable():
    p = _Point(x=1, y=2)
    with pytest.raises(ValidationError):
        p.x = 5


def test_float_precision_is_clamped_in_hash_input():
    """A trailing-bit difference must not be able to change a digest."""
    a = canonical_digest({"v": 0.1 + 0.2})
    b = canonical_digest({"v": 0.30000000000000004})
    assert a == b


def test_money_conversion_is_exact():
    assert rupees_to_paise("101.435") == 10144  # half-even at the boundary
    assert rupees_to_paise(1) == 100
    assert paise_to_rupees(10144) == Decimal("101.44")
    assert pct_to_bps("4.5") == 450
    assert pct_to_bps(2) == 200


def test_snapshot_digest_changes_with_any_price():
    base = MarketSnapshot(
        tick=1,
        trading_date="2024-10-02",
        prices_paise={"INE000A01036": 500000},
        prev_close_paise={"INE000A01036": 499000},
    )
    moved = base.model_copy(update={"prices_paise": {"INE000A01036": 500001}})
    assert base.snapshot_digest() != moved.snapshot_digest()


def test_unpriceable_instrument_is_not_treated_as_zero():
    snap = MarketSnapshot(tick=0, trading_date="2024-10-01", prices_paise={"A": 0})
    assert not snap.is_priceable("A"), "a zero price must be unpriceable, not free"
