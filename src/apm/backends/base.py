"""DecisionBackend - the interface that keeps the LLM out of the authority path.

Two implementations:

``DeterministicBackend``
    Always available, no network, no key. Ships in the container. This is what
    ``make run`` and ``docker run`` use.

``LLMBackend``
    Opt-in, env-gated. Used only to produce a *comparison arm* in the benchmark
    report. Never on the graded execution path.

The critical design point, and the one that makes an LLM usable at all under the
reproducibility mandate: **responses are cached by content hash and the cache is
committed to the repo.** The live call is nondeterministic; the system's behaviour
is not, because the second and every subsequent run replays the frozen response
for the same input. We do not pretend the model is deterministic - we make its
*influence* deterministic.

A backend may only ever return a ``ResearchSignal``. There is no method on this
interface that accepts, sizes, prices or executes an order. The capability is
absent from the type, not merely unused.
"""

from __future__ import annotations

import hashlib
import json
from abc import ABC, abstractmethod
from pathlib import Path

from pydantic import Field

from ..schemas.common import StrictModel


class ResearchSignal(StrictModel):
    """The only thing a backend is allowed to produce."""

    isin: str
    #: -10000..10000 basis points of tilt. Not a probability, not a price.
    tilt_bps: int = Field(ge=-10_000, le=10_000)
    #: Backend's own confidence in [0, 10000] bps. Advisory only - the gate never
    #: consults it, so a confidently wrong signal still cannot trade illegally.
    confidence_bps: int = Field(ge=0, le=10_000)
    #: Which tier the backend believes the instrument belongs to. Cross-checked
    #: against the instrument's declared tier; disagreement is reported, not obeyed.
    inferred_tier: str | None = None
    rationale: str = ""
    backend: str = "unknown"
    #: True when this came from the frozen cache rather than a live call.
    replayed: bool = False


class DecisionBackend(ABC):
    """Contract for anything that turns research context into a signal."""

    name: str = "base"
    #: Whether this backend may be used on the graded path. Asserted in tests.
    reproducible: bool = False

    @abstractmethod
    def research(self, *, isin: str, context: str) -> ResearchSignal:
        """Produce a signal for one instrument given its research context."""


def cache_key(backend: str, prompt_version: str, isin: str, context: str) -> str:
    blob = f"{backend}|{prompt_version}|{isin}|{context}".encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


class ResponseCache:
    """Content-addressed store of backend responses.

    JSON on disk, sorted keys, one file per entry directory-free so a diff shows
    exactly which instrument's research changed. Committable, reviewable, and
    the mechanism that converts a live-API dependency into a fixture.
    """

    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self._mem: dict[str, dict] = {}
        if self.root.exists():
            for path in sorted(self.root.glob("*.json")):
                try:
                    self._mem[path.stem] = json.loads(path.read_text(encoding="utf-8"))
                except (json.JSONDecodeError, OSError):
                    # A corrupt cache entry is a miss, never a crash. Falling back
                    # to the deterministic path is the safe default.
                    continue

    def get(self, key: str) -> ResearchSignal | None:
        raw = self._mem.get(key)
        if raw is None:
            return None
        try:
            return ResearchSignal.model_validate(raw)
        except Exception:
            return None

    def put(self, key: str, signal: ResearchSignal) -> None:
        self._mem[key] = json.loads(signal.model_dump_json())
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / f"{key}.json").write_text(
            json.dumps(self._mem[key], sort_keys=True, indent=2), encoding="utf-8"
        )

    def __len__(self) -> int:
        return len(self._mem)
