"""Canonical, hashable value objects.

Every domain object in the system derives from ``StrictModel``. This gives us
three properties that the invariant suite depends on:

1. ``extra="forbid"``  - an unknown field in a mandate or rule spec is a hard
   error at load time, never a silently ignored key. Fail loud, fail early.
2. ``frozen=True``     - the ledger and the compliance gate operate on
   immutable state. No agent can mutate a snapshot after the fact.
3. ``canonical()``     - a stable, key-sorted, ASCII byte encoding used to
   derive content hashes. Determinism (I5) and idempotency (I3) are both
   defined in terms of this function, so it must be boring and total.

Money is represented as integer paise and weights as integer basis points
throughout the hashing path. We never put a float in a hash input, which
removes an entire class of cross-platform reproducibility bugs.
"""

from __future__ import annotations

import hashlib
import json
from datetime import date
from decimal import Decimal
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict

# --------------------------------------------------------------------------
# Fixed-point units
# --------------------------------------------------------------------------

PAISE_PER_RUPEE = 100
BPS_PER_UNIT = 10_000


def rupees_to_paise(rupees: Decimal | int | str) -> int:
    """Convert a rupee amount to integer paise. Exact, no float involved."""
    return int((Decimal(str(rupees)) * PAISE_PER_RUPEE).to_integral_value())


def paise_to_rupees(paise: int) -> Decimal:
    return (Decimal(paise) / PAISE_PER_RUPEE).quantize(Decimal("0.01"))


def pct_to_bps(percent: Decimal | int | str) -> int:
    """4.5 (%) -> 450 basis points."""
    return int((Decimal(str(percent)) * 100).to_integral_value())


def bps_to_frac(bps: int) -> Decimal:
    return Decimal(bps) / BPS_PER_UNIT


# --------------------------------------------------------------------------
# Base model
# --------------------------------------------------------------------------


def _normalise(obj: Any) -> Any:
    """Recursively coerce a dumped value into something JSON can encode
    deterministically. Decimal -> fixed-scale string, date -> ISO, Enum -> value.
    """
    if isinstance(obj, dict):
        return {str(k): _normalise(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_normalise(v) for v in obj]
    if isinstance(obj, (set, frozenset)):
        # Sets have no defined iteration order, so hashing one directly would make
        # a digest depend on insertion history. Sort by the encoded form to make the
        # value a function of its contents only.
        return sorted((_normalise(v) for v in obj), key=lambda v: json.dumps(v, sort_keys=True))
    if isinstance(obj, Enum):
        return _normalise(obj.value)
    if isinstance(obj, Decimal):
        # Fixed scale keeps the encoding total and stable across platforms.
        return f"D{obj:.6f}"
    if isinstance(obj, date):
        return obj.isoformat()
    if isinstance(obj, bool):
        return obj
    if isinstance(obj, int):
        return obj
    if isinstance(obj, float):
        # Floats must not reach the hash path. Round hard so a trailing-bit
        # difference cannot silently change a content digest.
        return f"F{obj:.9f}"
    if obj is None or isinstance(obj, str):
        return obj
    raise TypeError(f"unencodable type in canonical form: {type(obj).__name__}")


class StrictModel(BaseModel):
    """Immutable, closed, canonically hashable value object.

    ``revalidate_instances`` is deliberately left at pydantic's default of
    ``never``. Setting it to ``always`` silently *coerces a subclass down to its
    annotated base type* on nested fields, which would drop the subclass's extra
    fields and change the digest. Since our hashes are the security argument for
    the ledger, that coercion is a correctness bug, not a performance dial.
    """

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        validate_default=True,
    )

    def canonical(self) -> bytes:
        """Key-sorted, compact, ASCII bytes - stable across platforms and runs.

        Implementation note: this used to be a hand-written recursive normalise over
        ``model_dump(mode="python")``. Profiling a 50x504 run showed it was the single
        hottest function in the system (1.4M recursive calls). The form below lets
        pydantic's Rust serialiser do the walk and keeps only the parts that need
        Python: forcing key order and compact separators.

        The one thing JSON ordering cannot fix is a set, whose iteration order is
        unspecified - so set-valued fields are normalised to sorted tuples at
        validation time (see ClientMandate.restricted_isins). Digest stability is a
        correctness property, not a performance one, so it is enforced where the data
        enters the model rather than where it is hashed.
        """
        return json.dumps(
            json.loads(self.model_dump_json()),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
        ).encode("ascii")

    def digest(self) -> str:
        return hashlib.sha256(self.canonical()).hexdigest()

    def short_digest(self) -> str:
        return self.digest()[:12]


def canonical_bytes(payload: Any) -> bytes:
    """Digest a plain dict/list without constructing a throwaway model.

    Used by ``Order.idempotency_key`` and ``RuleSet.digest``, both of which need a
    hash over a *subset* of fields.
    """
    return json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        default=_encode_other,
    ).encode("ascii")


def _encode_other(obj: Any) -> Any:
    if isinstance(obj, Enum):
        return obj.value
    if isinstance(obj, Decimal):
        return f"D{obj:.6f}"
    if isinstance(obj, date):
        return obj.isoformat()
    if isinstance(obj, (set, frozenset)):
        return sorted(json.dumps(v, sort_keys=True, default=_encode_other) for v in obj)
    raise TypeError(f"unencodable type in canonical form: {type(obj).__name__}")


def canonical_digest(payload: Any) -> str:
    return hashlib.sha256(canonical_bytes(payload)).hexdigest()


class Enum(str, Enum):
    """String enum that round-trips cleanly through JSON and YAML."""

    def __str__(self) -> str:  # pragma: no cover - cosmetic
        return self.value
