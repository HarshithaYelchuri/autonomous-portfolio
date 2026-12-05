"""Shared fixtures.

Every test that needs a run uses a *short* tick count by default. The full 50x504
configuration is exercised in exactly two places - the benchmark and one
slow-marked invariant test - so the suite stays fast enough to run on every change.
"""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from apm.config import load_book, load_ruleset, load_suitability, load_universe  # noqa: E402
from apm.pipeline import RunConfig  # noqa: E402

DATA = ROOT / "data"


@pytest.fixture(scope="session")
def data_dir() -> Path:
    return DATA


@pytest.fixture(scope="session")
def ruleset():
    return load_ruleset(DATA / "rules" / "default.yaml")


@pytest.fixture(scope="session")
def book():
    return load_book(DATA / "mandates" / "clients.yaml")


@pytest.fixture(scope="session")
def universe():
    return load_universe(DATA / "universe" / "instruments.yaml")


@pytest.fixture(scope="session")
def suitability():
    return load_suitability(DATA / "rules" / "suitability.yaml")


@pytest.fixture
def quick_config() -> RunConfig:
    """Small enough to run in a fraction of a second, real enough to be meaningful."""
    return RunConfig(
        seed=4242,
        ticks=12,
        start_date=date(2024, 10, 1),
        data_dir=DATA,
        max_accounts=8,
        concurrency=1,
        reproducible=True,
    )


@pytest.fixture
def parallel_config() -> RunConfig:
    """Same work, different scheduling. Determinism must survive the difference."""
    return RunConfig(
        seed=4242,
        ticks=12,
        start_date=date(2024, 10, 1),
        data_dir=DATA,
        max_accounts=8,
        concurrency=7,
        reproducible=True,
    )
