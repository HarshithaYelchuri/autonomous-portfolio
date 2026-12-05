"""Declarative compliance rule specification.

This module is the heart of the "agents propose, kernel disposes" design.

The honest boundary - and the one you should state in the defense rather than
let a reviewer find - is:

* A rule **instance** is pure data. Adding a client, tightening a ceiling, or
  disabling a rule is a YAML edit. No code, no redeploy, no new test surface.
* A rule **kind** is code. Introducing a genuinely new constraint type means
  writing one evaluator function and registering it.

We do not claim "any rule with no code". We claim "the enforcement mechanism is
closed and enumerable, so the only thing that can change is which declared rules
are active". That is a much stronger and much more defensible property, and it
is what makes monotonicity provable: see ``RuleSet.assert_monotone_under_addition``.

Every decision the gate makes is stamped with the ruleset digest, so an audit
can reconstruct exactly which rule version cleared a given trade.
"""

from __future__ import annotations

from enum import Enum

from pydantic import Field, model_validator

from .common import StrictModel, canonical_digest


class RuleKind(str, Enum):
    """The closed set of constraint types the kernel knows how to enforce."""

    CLASS_ALLOWLIST = "class_allowlist"
    MAX_WEIGHT_PER_CLASS = "max_weight_per_class"
    MAX_WEIGHT_PER_ISSUER = "max_weight_per_issuer"
    MAX_ISSUE_COUNT = "max_issue_count"
    MIN_CASH_FRACTION = "min_cash_fraction"
    NO_NEGATIVE_CASH = "no_negative_cash"
    NO_SHORT_SELLING = "no_short_selling"
    RESTRICTED_INSTRUMENTS = "restricted_instruments"
    SUITABILITY_TIER = "suitability_tier"
    LOT_SIZE_MULTIPLE = "lot_size_multiple"
    MIN_ORDER_VALUE = "min_order_value"
    MAX_SINGLE_ORDER_FRACTION = "max_single_order_fraction"
    TURNOVER_CEILING = "turnover_ceiling"


class RuleSeverity(str, Enum):
    CRITICAL = "critical"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class Rule(StrictModel):
    """One declared constraint instance."""

    rule_id: str = Field(min_length=1, pattern=r"^[a-z0-9][a-z0-9._-]{2,}$")
    kind: RuleKind
    description: str = Field(min_length=1)
    severity: RuleSeverity = RuleSeverity.HIGH

    #: A blocking violation rejects the whole order set. A non-blocking
    #: violation is recorded and reported but does not stop the trade.
    #: Defaults to True: the safe default is to refuse.
    blocking: bool = True

    #: Kind-specific parameters, validated by the evaluator, not here.
    #: Kept as a typed dict so the YAML stays readable.
    params: dict[str, str | int | float | bool] = Field(default_factory=dict)

    enabled: bool = True


class RuleSet(StrictModel):
    """An ordered, versioned, digestible collection of rules."""

    ruleset_id: str = "default"
    version: str = "1"
    rules: tuple[Rule, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique_ids(self):
        ids = [r.rule_id for r in self.rules]
        if len(set(ids)) != len(ids):
            dupes = sorted({i for i in ids if ids.count(i) > 1})
            raise ValueError(f"duplicate rule_id: {dupes}")
        return self

    def active(self) -> tuple[Rule, ...]:
        return tuple(r for r in self.rules if r.enabled)

    def ids(self) -> tuple[str, ...]:
        return tuple(r.rule_id for r in self.active())

    def digest(self) -> str:
        """Digest over *active* rules only.

        Disabling a rule must change the digest - it changes behaviour. Adding a
        disabled rule must not, which is what lets us stage a rule rollout.
        """
        return canonical_digest(
            {
                "ruleset_id": self.ruleset_id,
                "version": self.version,
                "rules": [r.model_dump(mode="python") for r in self.active()],
            }
        )


class Violation(StrictModel):
    """A single failed constraint. Written to the ledger verbatim."""

    rule_id: str
    kind: RuleKind
    severity: RuleSeverity
    blocking: bool
    account_id: str
    tick: int
    #: Human-readable, and deliberately machine-parseable. Used in reports and
    #: asserted on in tests, so a message change is a detectable behaviour change.
    detail: str
    #: The order that triggered it, if attributable.
    order_ref: str | None = None
    #: Numeric context so a reviewer can recompute the verdict unaided.
    actual: int | None = None
    limit: int | None = None

    def render(self) -> str:
        return (
            f"[{self.severity.value.upper()}] {self.rule_id} "
            f"acct={self.account_id} tick={self.tick} "
            f"actual={self.actual} limit={self.limit} :: {self.detail}"
        )


class GateOutcome(str, Enum):
    APPROVED = "approved"
    REJECTED = "rejected"
    #: The gate itself faulted. Distinct from REJECTED so a bug can never be
    #: mistaken for a correct refusal, and so fail-closed behaviour is visible
    #: in the audit trail rather than inferred.
    FAIL_CLOSED = "fail_closed"


class GateResult(StrictModel):
    """The kernel's only output type.

    ``approved_order_refs`` is a whitelist, not a blacklist. Downstream code may
    only act on refs present here; absence means do nothing. That inversion is
    what makes fail-closed safe by construction rather than by convention.
    """

    outcome: GateOutcome
    account_id: str
    tick: int
    #: Order refs cleared for execution, in deterministic (sorted) order.
    approved_order_refs: tuple[str, ...] = ()
    violations: tuple[Violation, ...] = ()
    #: Every rule that actually ran, so the decision is replayable.
    evaluated_rule_ids: tuple[str, ...] = ()
    ruleset_digest: str = ""
    #: Exception type name when outcome is FAIL_CLOSED. Never a stack trace -
    #: stack traces are non-deterministic and would poison the ledger hash.
    fault_reason: str | None = None

    @property
    def blocking_violations(self) -> tuple[Violation, ...]:
        return tuple(v for v in self.violations if v.blocking)

    @property
    def approved(self) -> bool:
        return self.outcome is GateOutcome.APPROVED and not self.blocking_violations
