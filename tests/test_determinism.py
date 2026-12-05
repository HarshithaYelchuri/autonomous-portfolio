"""I5 - determinism.

The strongest available form of this test is not "two runs give the same NAV". NAV
can coincide while the decision path diverged. These tests compare the SHA-256 of
the entire hash-chained ledger, and they compare a serial run against a concurrent
run of the same work - which is the case that actually breaks in real systems.
"""

from __future__ import annotations

import pytest

from apm.pipeline import Pipeline


@pytest.mark.invariant
def test_identical_config_yields_identical_ledger_hash(quick_config):
    first = Pipeline(quick_config).run()
    second = Pipeline(quick_config).run()
    assert first.final_ledger_hash == second.final_ledger_hash
    assert first.final_ledger_hash != "", "an empty hash means nothing was recorded"


@pytest.mark.invariant
def test_serial_and_concurrent_runs_agree(quick_config, parallel_config):
    """Scheduling must not be observable in the output.

    concurrency=1 vs concurrency=7 exercises different thread interleavings. If any
    shared mutable state leaked into the ledger, the hashes would diverge here.
    """
    serial = Pipeline(quick_config).run()
    concurrent = Pipeline(parallel_config).run()

    assert serial.final_ledger_hash == concurrent.final_ledger_hash
    assert serial.violations_detected == concurrent.violations_detected
    assert serial.executions == concurrent.executions
    assert serial.final_nav_paise == concurrent.final_nav_paise


@pytest.mark.invariant
def test_final_navs_match_across_scheduling(quick_config, parallel_config):
    a = Pipeline(quick_config).run()
    b = Pipeline(parallel_config).run()
    assert sorted(a.final_nav_paise.items()) == sorted(b.final_nav_paise.items())


@pytest.mark.invariant
def test_changing_seed_changes_the_path(quick_config):
    base = Pipeline(quick_config).run()
    other = Pipeline(quick_config.__class__(**{**base_cfg_dict(quick_config), "seed": 9999})).run()
    assert base.final_ledger_hash != other.final_ledger_hash, (
        "identical ledgers under different seeds means the seed is not actually "
        "driving the market, i.e. the simulator is a lookup table"
    )


def base_cfg_dict(cfg) -> dict:
    return {
        "seed": cfg.seed,
        "ticks": cfg.ticks,
        "start_date": cfg.start_date,
        "data_dir": cfg.data_dir,
        "max_accounts": cfg.max_accounts,
        "concurrency": cfg.concurrency,
        "reproducible": cfg.reproducible,
        "research_enabled": cfg.research_enabled,
        "band_bps": cfg.band_bps,
        "output_dir": cfg.output_dir,
    }


@pytest.mark.invariant
def test_reproducible_flag_refuses_a_non_reproducible_backend(quick_config):
    """The graded path cannot accidentally become non-deterministic.

    This is a guard rail, not a preference: an operator who wires in the LLM arm
    without also relaxing the flag gets a hard failure at construction time.
    """
    from apm.backends import DeterministicBackend
    from apm.backends.base import DecisionBackend, ResearchSignal

    class _Flaky(DecisionBackend):
        name = "flaky"
        reproducible = False

        def research(self, *, isin: str, context: str) -> ResearchSignal:
            return ResearchSignal(isin=isin, tilt_bps=0, confidence_bps=0, backend=self.name)

    with pytest.raises(ValueError, match="not reproducible"):
        Pipeline(quick_config, backend=_Flaky())

    # ...and the deterministic backend is accepted.
    Pipeline(quick_config, backend=DeterministicBackend())
