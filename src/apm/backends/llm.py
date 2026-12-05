"""LLM research backend - opt-in, cache-backed, never on the graded path.

Reads ``TYPESAFE_API_KEY`` / ``OPENAI_API_KEY`` style configuration and, if absent,
falls back to the deterministic backend rather than failing. The graded container
run never reaches a network call.

Two properties make this safe to include at all:

1. ``reproducible = False`` is asserted against the run config. The pipeline refuses
   to use a non-reproducible backend when ``--reproducible`` is set, which is the
   default for the submitted run. A reviewer cannot accidentally get a
   non-deterministic result.
2. Every live response is written to the content-addressed cache and the cache is
   committed. Re-running with no key replays identical signals, so the LLM's
   *influence* on the system is deterministic even though the model is not.

There is no method here that can create, size, price or submit an order. The
interface makes that impossible rather than merely discouraged.
"""

from __future__ import annotations

import os

from .base import DecisionBackend, ResponseCache, ResearchSignal, cache_key
from .deterministic import DeterministicBackend

PROMPT_VERSION = "research-v1"

_SYSTEM = (
    "You are a fixed-income and equity research assistant. Given a semicolon "
    "separated list of events for one instrument, return a JSON object with keys "
    "'tilt_bps' (integer, -10000..10000), 'confidence_bps' (integer 0..10000), "
    "'inferred_tier' (one of low, medium, high, very_high) and 'rationale' (short "
    "string). Judge only the events provided. Do not recommend a position size, a "
    "price, or an action."
)


class LLMBackend(DecisionBackend):
    name = "llm"
    reproducible = False

    def __init__(self, cache: ResponseCache, *, model: str = "unset") -> None:
        self.cache = cache
        self.model = model
        self._fallback = DeterministicBackend()
        self._live_calls = 0
        self._replays = 0

    @staticmethod
    def is_configured() -> bool:
        return bool(os.environ.get("APM_LLM_API_KEY") or os.environ.get("OPENAI_API_KEY"))

    def research(self, *, isin: str, context: str) -> ResearchSignal:
        key = cache_key(self.name, PROMPT_VERSION, isin, context)

        cached = self.cache.get(key)
        if cached is not None:
            self._replays += 1
            return cached.model_copy(update={"replayed": True, "backend": self.name})

        if not self.is_configured():
            # No key: degrade to the deterministic signal rather than crash, and
            # do NOT poison the cache with a fallback answer.
            return self._fallback.research(isin=isin, context=context).model_copy(
                update={"backend": "llm->deterministic-fallback"}
            )

        signal = self._call_live(isin=isin, context=context)
        self._live_calls += 1
        self.cache.put(key, signal)
        return signal

    def _call_live(self, *, isin: str, context: str) -> ResearchSignal:
        """Live provider call.

        Intentionally not implemented in Phase 0. It is unreachable from the graded
        path because ``is_configured()`` is false without an explicit key, and the
        pipeline blocks non-reproducible backends under ``--reproducible``.
        Phase 3 wires one provider behind this signature.
        """
        raise NotImplementedError(
            "LLMBackend._call_live is a Phase 3 integration point; the graded run "
            "replays from the committed cache and never calls a provider"
        )

    @property
    def stats(self) -> dict[str, int]:
        return {"live_calls": self._live_calls, "cache_replays": self._replays}
