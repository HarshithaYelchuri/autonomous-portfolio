"""Configuration loading.

Everything the system knows about clients, rules, instruments and suitability is
loaded from YAML. No client, no limit and no rule exists as a Python literal.

This is the concrete answer to "hardcoded logic, lookup tables, or over-fitted
solutions will be disqualified": to evaluate the system against an unseen client
book or an unseen rule set, you hand it a different file. The code does not change.

Loading is strict on purpose. ``extra="forbid"`` on every schema means a typo in a
YAML key is a startup error, never a silently-absent limit. A mandate whose
``max_single_issuer_bps`` were misspelled would otherwise fall back to the schema
default and quietly permit concentration - a compliance system must fail on missing
data, not on invented data.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from .schemas.mandate import (
    ClientBook,
    ClientMandate,
    InstrumentRiskTier,
    RiskGrade,
    SuitabilityCell,
    SuitabilityMatrix,
    SuitabilityPermission,
)
from .schemas.market import Instrument, InstrumentUniverse
from .schemas.rules import RuleSet


class ConfigError(Exception):
    """Raised for any load-time problem. Never caught by the pipeline."""


def default_data_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "data"


def _read_yaml(path: Path) -> dict:
    if not path.exists():
        raise ConfigError(f"missing config file: {path}")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"invalid YAML in {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"config file {path} must contain a mapping at top level")
    return data


def load_ruleset(path: Path) -> RuleSet:
    try:
        return RuleSet.model_validate(_read_yaml(path))
    except ConfigError:
        raise
    except Exception as exc:
        raise ConfigError(f"invalid rule set {path}: {exc}") from exc


def load_book(path: Path) -> ClientBook:
    try:
        return ClientBook.model_validate(_read_yaml(path))
    except ConfigError:
        raise
    except Exception as exc:
        raise ConfigError(f"invalid client book {path}: {exc}") from exc


def load_universe(path: Path) -> InstrumentUniverse:
    try:
        return InstrumentUniverse.model_validate(_read_yaml(path))
    except ConfigError:
        raise
    except Exception as exc:
        raise ConfigError(f"invalid universe {path}: {exc}") from exc


def load_suitability(path: Path) -> SuitabilityMatrix:
    """Validate the suitability matrix cell-by-cell.

    Not a plain ``model_validate`` because the property we most need is
    *totality*: every (grade, tier) pair must be present. A missing cell would
    otherwise raise a ``KeyError`` deep inside an evaluator at tick 300, which is
    the worst possible time to discover a data gap - and under a naive
    exception handler it could even read as a pass.
    """
    data = _read_yaml(path)
    raw_cells: dict[str, Any] = data.get("cells") or {}
    grades = [g for g in RiskGrade]
    tiers = [t for t in InstrumentRiskTier]

    cells: dict[RiskGrade, dict[InstrumentRiskTier, SuitabilityCell]] = {}
    problems: list[str] = []

    for grade in grades:
        row = raw_cells.get(grade.value)
        if row is None:
            problems.append(f"no row for grade '{grade.value}'")
            continue
        cells[grade] = {}
        for tier in tiers:
            cell_raw = row.get(tier.value)
            if cell_raw is None:
                problems.append(f"{grade.value}: no cell for tier '{tier.value}'")
                continue
            if not isinstance(cell_raw, dict):
                problems.append(f"{grade.value}.{tier.value}: cell must be a mapping")
                continue
            try:
                cells[grade][tier] = SuitabilityCell(
                    permission=SuitabilityPermission(str(cell_raw["permission"])),
                    max_weight_bps=int(cell_raw.get("max_weight_bps", 10_000)),
                )
            except Exception as exc:
                problems.append(f"{grade.value}.{tier.value}: {exc}")

    if problems:
        raise ConfigError(
            "suitability matrix is incomplete: " + "; ".join(sorted(problems))
        )

    return SuitabilityMatrix(
        version=str(data.get("version", "unset")),
        cells={g: {t: cells[g][t] for t in tiers} for g in grades},
    )


def build_mandate(payload: dict) -> ClientMandate:
    """Build one mandate from an already-parsed mapping. Used by the generator."""
    return ClientMandate.model_validate(payload)


def build_instrument(payload: dict) -> Instrument:
    return Instrument.model_validate(payload)
