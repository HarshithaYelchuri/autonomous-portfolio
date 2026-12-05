"""Deterministic PRNG, implemented here rather than borrowed.

Why not ``random.Random`` or ``numpy.random.default_rng``?

Both are reproducible *in practice*, but neither guarantees bit-identical output
across versions. ``random.Random.gauss`` has changed behaviour historically, and
a NumPy generator's stream is an implementation detail that its own docs
discourage relying on for long-term reproducibility. Our entire determinism
invariant (I5) rests on the market path being identical years later, so we pin
the generator ourselves.

This is SplitMix64 seeding Xoshiro256**, with Box-Muller for normals. It is a
simulation input, not a security primitive - do not use it for keys.
"""

from __future__ import annotations

import math

_MASK64 = (1 << 64) - 1
_GOLDEN = 0x9E3779B97F4A7C15


def _rotl(x: int, k: int) -> int:
    return ((x << k) | (x >> (64 - k))) & _MASK64


class Xoshiro256StarStar:
    """256-bit state, period 2**256 - 1. Statistically strong, ~20 lines."""

    def __init__(self, seed: int) -> None:
        sm = SplitMix64(seed & _MASK64)
        self._s = [sm.next() for _ in range(4)]

    def next_u64(self) -> int:
        s = self._s
        result = _rotl((s[1] * 5) & _MASK64, 7) * 9 & _MASK64
        t = (s[1] << 17) & _MASK64

        s[2] ^= s[0]
        s[3] ^= s[1]
        s[1] ^= s[2]
        s[0] ^= s[3]
        s[2] ^= t
        s[3] = _rotl(s[3], 45)
        return result

    def random(self) -> float:
        """Uniform in [0, 1) using the top 53 bits - exact double mantissa."""
        return (self.next_u64() >> 11) / float(1 << 53)

    def uniform(self, lo: float, hi: float) -> float:
        return lo + (hi - lo) * self.random()

    def randint(self, lo: int, hi: int) -> int:
        """Inclusive on both ends."""
        if hi < lo:
            raise ValueError("hi < lo")
        span = hi - lo + 1
        return lo + int(self.random() * span)

    def choice(self, seq):
        return seq[int(self.random() * len(seq))]

    def gaussian(self, mu: float = 0.0, sigma: float = 1.0) -> float:
        """Box-Muller, with the cached spare kept on the instance.

        The spare is part of the generator's state, so a caller that consumes
        gaussians in a fixed order gets a fixed stream. Order is the only source
        of nondeterminism here, and the pipeline drives it from a single loop.
        """
        if self._spare is not None:
            spare, self._spare = self._spare, None
            return mu + sigma * spare

        while True:
            u = self.random() * 2.0 - 1.0
            v = self.random() * 2.0 - 1.0
            s = u * u + v * v
            if 0.0 < s < 1.0:
                break

        f = math.sqrt(-2.0 * math.log(s) / s)
        self._spare = v * f
        return mu + sigma * (u * f)

    _spare: float | None = None

    def fork(self, salt: int) -> "Xoshiro256StarStar":
        """Independent stream derived from this one.

        Used to give each account its own noise sequence without coupling one
        account's consumption pattern to another's - which matters when accounts
        are processed concurrently and call order is not fixed.
        """
        return Xoshiro256StarStar((salt * _GOLDEN + self.next_u64()) & _MASK64)


class SplitMix64:
    """Standard counter-seeded generator, used only to expand one seed into four."""

    def __init__(self, seed: int) -> None:
        self._z = seed & _MASK64

    def next(self) -> int:
        self._z = (self._z + _GOLDEN) & _MASK64
        z = self._z
        z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & _MASK64
        z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & _MASK64
        return (z ^ (z >> 31)) & _MASK64


def derive_seed(*parts: int | str) -> int:
    """Combine named components into one seed.

    Lets a run be reproduced from ``derive_seed(base, tick, account_index)``
    without threading a mutable RNG through the call graph.
    """
    h = 0
    for p in parts:
        blob = str(p).encode("utf-8") if isinstance(p, str) else str(p).encode("ascii")
        acc = 0
        for byte in blob:
            acc = (acc * 131 + byte) & _MASK64
        h = ((h ^ acc) * _GOLDEN) & _MASK64
    return h
