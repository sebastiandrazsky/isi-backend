"""Resolve conflicts between ISI's internal values and external authorities.

A Tier 1 authority (primary data custodian) replaces the internal value,
Tier 2 restricts output to the more conservative value, and Tier 3 is
flagged without override. Output is never stronger than the external
authority allows. If BIS reports a different financial concentration
than ISI computes, the BIS figure wins: BIS has primary data access and
ISI's figure is derivative.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from backend.epistemic_hierarchy import (
    EpistemicClaim,
    EpistemicLevel,
    claim_to_dict,
    epistemic_authority,
    outranks,
)
from backend.external_authority_registry import (
    AuthorityTier,
    AUTHORITY_TIER_ORDER,
    get_authority_by_id,
)


class OverrideOutcome:
    """Classification of override resolution.

    ACCEPTED:   External authority overrides internal computation.
                The external value replaces the internal value.
    RESTRICTED: External authority restricts internal computation.
                Output is downgraded to the more conservative value.
    FLAGGED:    External authority flags a discrepancy but does not
                override. Output carries a warning annotation.
    BLOCKED:    Irreconcilable contradiction; no defensible output
                can be produced.
    NO_CONFLICT: External authority and internal computation agree.
    """
    ACCEPTED = "ACCEPTED"
    RESTRICTED = "RESTRICTED"
    FLAGGED = "FLAGGED"
    BLOCKED = "BLOCKED"
    NO_CONFLICT = "NO_CONFLICT"


VALID_OVERRIDE_OUTCOMES = frozenset({
    OverrideOutcome.ACCEPTED,
    OverrideOutcome.RESTRICTED,
    OverrideOutcome.FLAGGED,
    OverrideOutcome.BLOCKED,
    OverrideOutcome.NO_CONFLICT,
})


class OverrideStrength:
    """Strength classification of an override's epistemic pressure.

    NONE:     No override pressure; authorities agree.
    WEAK:     Minor discrepancy, low-tier authority, advisory only.
    MODERATE: Meaningful discrepancy, requires caveat/context.
    STRONG:   Significant contradiction, high-tier authority,
              output must be restricted or downgraded.
    DECISIVE: Irreconcilable contradiction from primary authority,
              output must be blocked or fundamentally altered.

    A Tier 3 flag is never DECISIVE; only a BLOCKED outcome is.
    """
    NONE = "NONE"
    WEAK = "WEAK"
    MODERATE = "MODERATE"
    STRONG = "STRONG"
    DECISIVE = "DECISIVE"


VALID_OVERRIDE_STRENGTHS = frozenset({
    OverrideStrength.NONE,
    OverrideStrength.WEAK,
    OverrideStrength.MODERATE,
    OverrideStrength.STRONG,
    OverrideStrength.DECISIVE,
})

# Higher value = more pressure.
OVERRIDE_STRENGTH_ORDER: dict[str, int] = {
    OverrideStrength.NONE: 0,
    OverrideStrength.WEAK: 1,
    OverrideStrength.MODERATE: 2,
    OverrideStrength.STRONG: 3,
    OverrideStrength.DECISIVE: 4,
}


@dataclass(frozen=True)
class OverridePressure:
    """Combined pressure of all external overrides on a country's output.

    Attributes:
        max_strength: The strongest individual override strength.
        n_overrides: Total number of overrides evaluated.
        n_strong_or_decisive: Overrides at STRONG or DECISIVE level.
        confidence_cap: Maximum confidence allowed given override pressure.
        can_rank: Whether ranking is permitted under this pressure.
        can_compare: Whether comparison is permitted.
        requires_caveats: Whether mandatory caveats are needed.
        pressure_reasons: Why this pressure level was assigned.
    """
    max_strength: str
    n_overrides: int
    n_strong_or_decisive: int
    confidence_cap: float
    can_rank: bool
    can_compare: bool
    requires_caveats: bool
    pressure_reasons: tuple[str, ...]

    def __post_init__(self) -> None:
        if self.max_strength not in VALID_OVERRIDE_STRENGTHS:
            raise ValueError(
                f"Invalid override strength: {self.max_strength}. "
                f"Must be one of {sorted(VALID_OVERRIDE_STRENGTHS)}"
            )


def override_pressure_to_dict(pressure: OverridePressure) -> dict[str, Any]:
    return {
        "max_strength": pressure.max_strength,
        "n_overrides": pressure.n_overrides,
        "n_strong_or_decisive": pressure.n_strong_or_decisive,
        "confidence_cap": pressure.confidence_cap,
        "can_rank": pressure.can_rank,
        "can_compare": pressure.can_compare,
        "requires_caveats": pressure.requires_caveats,
        "pressure_reasons": list(pressure.pressure_reasons),
    }


def classify_override_strength(
    result: OverrideResult,
) -> str:
    """Classify the strength of a single override result.

    Rules:
        - NO_CONFLICT → NONE
        - BLOCKED → DECISIVE
        - ACCEPTED: Tier 1 → STRONG, otherwise MODERATE
        - RESTRICTED: Tier 1 or 2 → STRONG, otherwise MODERATE
        - FLAGGED: Tier 3 → WEAK, otherwise MODERATE
    """
    if result.outcome == OverrideOutcome.NO_CONFLICT:
        return OverrideStrength.NONE

    if result.outcome == OverrideOutcome.BLOCKED:
        return OverrideStrength.DECISIVE

    if result.outcome == OverrideOutcome.ACCEPTED:
        if result.authority_tier == AuthorityTier.TIER_1_PRIMARY:
            return OverrideStrength.STRONG
        return OverrideStrength.MODERATE

    if result.outcome == OverrideOutcome.RESTRICTED:
        if result.authority_tier in (
            AuthorityTier.TIER_1_PRIMARY,
            AuthorityTier.TIER_2_AUTHORITATIVE,
        ):
            return OverrideStrength.STRONG
        return OverrideStrength.MODERATE

    # FLAGGED
    if result.authority_tier == AuthorityTier.TIER_3_SUPPORTING:
        return OverrideStrength.WEAK
    if result.authority_tier == AuthorityTier.TIER_2_AUTHORITATIVE:
        return OverrideStrength.MODERATE
    return OverrideStrength.MODERATE


def compute_override_pressure(
    results: list[OverrideResult],
) -> OverridePressure:
    """Compute aggregate override pressure from all override results.

    Rules:
        - Max strength = highest individual strength.
        - Confidence cap: DECISIVE→0.0, STRONG→0.6, MODERATE→0.8, WEAK→0.9
        - More than one STRONG or DECISIVE override caps confidence at 0.5.
        - Any DECISIVE → ranking and comparison disabled.
    """
    if not results:
        return OverridePressure(
            max_strength=OverrideStrength.NONE,
            n_overrides=0,
            n_strong_or_decisive=0,
            confidence_cap=1.0,
            can_rank=True,
            can_compare=True,
            requires_caveats=False,
            pressure_reasons=(),
        )

    strengths = [classify_override_strength(r) for r in results]
    strength_indices = [OVERRIDE_STRENGTH_ORDER[s] for s in strengths]
    max_idx = max(strength_indices)

    max_strength = OverrideStrength.NONE
    for s, idx in zip(strengths, strength_indices):
        if idx == max_idx:
            max_strength = s
            break

    n_strong_or_decisive = sum(
        1 for s in strengths
        if s in (OverrideStrength.STRONG, OverrideStrength.DECISIVE)
    )

    cap_map = {
        OverrideStrength.NONE: 1.0,
        OverrideStrength.WEAK: 0.9,
        OverrideStrength.MODERATE: 0.8,
        OverrideStrength.STRONG: 0.6,
        OverrideStrength.DECISIVE: 0.0,
    }
    confidence_cap = cap_map.get(max_strength, 1.0)

    can_rank = max_strength != OverrideStrength.DECISIVE
    can_compare = max_strength != OverrideStrength.DECISIVE

    reasons: list[str] = []
    if n_strong_or_decisive > 1:
        strong_authorities = [
            r.authority_id for r, s in zip(results, strengths)
            if s in (OverrideStrength.STRONG, OverrideStrength.DECISIVE)
        ]
        reasons.append(
            f"Multiple strong/decisive overrides from {strong_authorities}. "
            f"Cannot upgrade — mixed authority pressure."
        )
        confidence_cap = min(confidence_cap, 0.5)

    requires_caveats = max_strength in (
        OverrideStrength.MODERATE,
        OverrideStrength.STRONG,
        OverrideStrength.DECISIVE,
    )

    if max_strength == OverrideStrength.DECISIVE:
        reasons.append("DECISIVE override — output must be blocked or restricted.")
    elif max_strength == OverrideStrength.STRONG:
        reasons.append("STRONG override — output confidence capped at 0.6.")

    return OverridePressure(
        max_strength=max_strength,
        n_overrides=len(results),
        n_strong_or_decisive=n_strong_or_decisive,
        confidence_cap=confidence_cap,
        can_rank=can_rank,
        can_compare=can_compare,
        requires_caveats=requires_caveats,
        pressure_reasons=tuple(reasons),
    )


@dataclass(frozen=True)
class OverrideResult:
    """Result of an epistemic override evaluation.

    Attributes:
        outcome: Classification of the override resolution.
        field: The field that was evaluated.
        internal_value: What ISI computed internally.
        external_value: What the external authority claims.
        resolved_value: The value that should be used in output.
        authority_id: Which external authority triggered this.
        authority_tier: Tier of the triggering authority.
        override_reason: Human-readable explanation.
        warnings: List of warnings to include in output.
    """
    outcome: str
    field: str
    internal_value: Any
    external_value: Any
    resolved_value: Any
    authority_id: str
    authority_tier: str
    override_reason: str
    warnings: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.outcome not in VALID_OVERRIDE_OUTCOMES:
            raise ValueError(
                f"Invalid override outcome: {self.outcome}. "
                f"Must be one of {sorted(VALID_OVERRIDE_OUTCOMES)}"
            )


def override_result_to_dict(result: OverrideResult) -> dict[str, Any]:
    return {
        "outcome": result.outcome,
        "field": result.field,
        "internal_value": result.internal_value,
        "external_value": result.external_value,
        "resolved_value": result.resolved_value,
        "authority_id": result.authority_id,
        "authority_tier": result.authority_tier,
        "override_reason": result.override_reason,
        "warnings": list(result.warnings),
    }


def evaluate_epistemic_override(
    field: str,
    internal_value: Any,
    external_value: Any,
    authority_id: str,
    internal_level: str = EpistemicLevel.INTERNAL_COMPUTATION,
) -> OverrideResult:
    """Evaluate whether an external authority should override an internal value.

    Args:
        field: The field being evaluated (e.g., "axis_1_score").
        internal_value: What ISI computed.
        external_value: What the external authority reports.
        authority_id: ID of the external authority.
        internal_level: Epistemic level of the internal value (currently unused).

    Returns:
        OverrideResult with the resolution.
    """
    authority = get_authority_by_id(authority_id)

    if authority is None:
        return OverrideResult(
            outcome=OverrideOutcome.FLAGGED,
            field=field,
            internal_value=internal_value,
            external_value=external_value,
            resolved_value=internal_value,
            authority_id=authority_id,
            authority_tier="UNKNOWN",
            override_reason=(
                f"Unknown authority '{authority_id}'. Cannot evaluate "
                f"override. Internal value retained with warning."
            ),
            warnings=(
                f"Unknown external authority '{authority_id}' cited. "
                f"Value cannot be validated.",
            ),
        )

    authority_tier = authority["tier"]

    if _values_agree(internal_value, external_value):
        return OverrideResult(
            outcome=OverrideOutcome.NO_CONFLICT,
            field=field,
            internal_value=internal_value,
            external_value=external_value,
            resolved_value=internal_value,
            authority_id=authority_id,
            authority_tier=authority_tier,
            override_reason=(
                f"Internal computation agrees with {authority['name']}. "
                f"No override needed."
            ),
        )

    # Tier 1 is the primary data custodian, so its value replaces the internal one.
    if authority_tier == AuthorityTier.TIER_1_PRIMARY:
        return OverrideResult(
            outcome=OverrideOutcome.ACCEPTED,
            field=field,
            internal_value=internal_value,
            external_value=external_value,
            resolved_value=external_value,
            authority_id=authority_id,
            authority_tier=authority_tier,
            override_reason=(
                f"{authority['name']} ({authority_tier}) is the primary "
                f"data custodian. Override is MANDATORY. "
                f"Internal value {internal_value} replaced by "
                f"external value {external_value}."
            ),
            warnings=(
                f"Value overridden by {authority['name']} "
                f"(Tier 1 — primary data custodian). "
                f"ISI computed {internal_value}, authority reports "
                f"{external_value}.",
            ),
        )

    # Tier 2 (authoritative secondary) restricts output to the more
    # conservative of the two values.
    if authority_tier == AuthorityTier.TIER_2_AUTHORITATIVE:
        conservative_value = _more_conservative(
            field, internal_value, external_value,
        )
        return OverrideResult(
            outcome=OverrideOutcome.RESTRICTED,
            field=field,
            internal_value=internal_value,
            external_value=external_value,
            resolved_value=conservative_value,
            authority_id=authority_id,
            authority_tier=authority_tier,
            override_reason=(
                f"{authority['name']} ({authority_tier}) reports "
                f"different value. Output restricted to more "
                f"conservative interpretation: {conservative_value}."
            ),
            warnings=(
                f"Value restricted by {authority['name']} "
                f"(Tier 2 — authoritative secondary). "
                f"ISI computed {internal_value}, authority reports "
                f"{external_value}. Using conservative value.",
            ),
        )

    # Tier 3 (supporting reference) is flagged but never overrides.
    return OverrideResult(
        outcome=OverrideOutcome.FLAGGED,
        field=field,
        internal_value=internal_value,
        external_value=external_value,
        resolved_value=internal_value,
        authority_id=authority_id,
        authority_tier=authority_tier,
        override_reason=(
            f"{authority['name']} ({authority_tier}) reports "
            f"different value. Flagged but not overridden."
        ),
        warnings=(
            f"Discrepancy noted with {authority['name']} "
            f"(Tier 3 — supporting reference). "
            f"ISI computed {internal_value}, reference reports "
            f"{external_value}.",
        ),
    )


def evaluate_batch_overrides(
    overrides: list[dict[str, Any]],
) -> list[OverrideResult]:
    """Evaluate a list of override claims.

    Each entry needs field, internal_value, external_value and
    authority_id; internal_level is optional.
    """
    results = []
    for entry in overrides:
        result = evaluate_epistemic_override(
            field=entry["field"],
            internal_value=entry["internal_value"],
            external_value=entry["external_value"],
            authority_id=entry["authority_id"],
            internal_level=entry.get(
                "internal_level", EpistemicLevel.INTERNAL_COMPUTATION,
            ),
        )
        results.append(result)
    return results


def compute_override_summary(
    results: list[OverrideResult],
) -> dict[str, Any]:
    """Count override outcomes and collect warnings and serialized results."""
    outcome_counts: dict[str, int] = {}
    warnings: list[str] = []
    has_blocking = False

    for result in results:
        outcome_counts[result.outcome] = (
            outcome_counts.get(result.outcome, 0) + 1
        )
        warnings.extend(result.warnings)
        if result.outcome == OverrideOutcome.BLOCKED:
            has_blocking = True

    return {
        "n_overrides": len(results),
        "outcome_counts": outcome_counts,
        "n_accepted": outcome_counts.get(OverrideOutcome.ACCEPTED, 0),
        "n_restricted": outcome_counts.get(OverrideOutcome.RESTRICTED, 0),
        "n_flagged": outcome_counts.get(OverrideOutcome.FLAGGED, 0),
        "n_blocked": outcome_counts.get(OverrideOutcome.BLOCKED, 0),
        "n_no_conflict": outcome_counts.get(OverrideOutcome.NO_CONFLICT, 0),
        "has_blocking": has_blocking,
        "warnings": warnings,
        "n_warnings": len(warnings),
        "overrides": [override_result_to_dict(r) for r in results],
        "honesty_note": (
            f"Epistemic override engine evaluated {len(results)} claims. "
            f"{outcome_counts.get(OverrideOutcome.ACCEPTED, 0)} overrides accepted, "
            f"{outcome_counts.get(OverrideOutcome.RESTRICTED, 0)} restricted, "
            f"{outcome_counts.get(OverrideOutcome.FLAGGED, 0)} flagged. "
            f"{'OUTPUT BLOCKED — irreconcilable contradiction.' if has_blocking else 'No blocking conflicts.'}"
        ),
    }


def _values_agree(
    internal: Any,
    external: Any,
    tolerance: float = 0.05,
) -> bool:
    """Check if two values agree within tolerance.

    For numeric values: agree if |a - b| / max(|a|, |b|, 1) < tolerance
    For string values: agree if equal (case-insensitive)
    For bool values: agree if equal
    """
    if internal is None or external is None:
        return internal is None and external is None

    if isinstance(internal, bool) and isinstance(external, bool):
        return internal == external

    if isinstance(internal, (int, float)) and isinstance(external, (int, float)):
        denominator = max(abs(internal), abs(external), 1.0)
        return abs(internal - external) / denominator < tolerance

    if isinstance(internal, str) and isinstance(external, str):
        return internal.upper() == external.upper()

    return internal == external


def _more_conservative(
    field: str,
    value_a: Any,
    value_b: Any,
) -> Any:
    """Return the more conservative (more restrictive) of two values.

    For ranking_eligible: False is more conservative.
    For governance_tier: higher severity (NON_COMPARABLE > LOW_CONFIDENCE > ...).
    For numeric scores: higher score means more concentrated (worse).
    For usability: more restricted class.
    """
    # Tier ordering (worst = most conservative)
    tier_order = {
        "FULLY_COMPARABLE": 0,
        "PARTIALLY_COMPARABLE": 1,
        "LOW_CONFIDENCE": 2,
        "NON_COMPARABLE": 3,
    }

    # Usability ordering (worst = most conservative)
    usability_order = {
        "TRUSTED_COMPARABLE": 0,
        "COMPARABLE_WITH_CAVEATS": 1,
        "REQUIRES_CONTEXT": 2,
        "INVALID_FOR_COMPARISON": 3,
    }

    if isinstance(value_a, bool) and isinstance(value_b, bool):
        return False if (not value_a or not value_b) else True

    if isinstance(value_a, str) and isinstance(value_b, str):
        if value_a in tier_order and value_b in tier_order:
            return value_a if tier_order[value_a] >= tier_order[value_b] else value_b
        if value_a in usability_order and value_b in usability_order:
            return (
                value_a
                if usability_order[value_a] >= usability_order[value_b]
                else value_b
            )

    if isinstance(value_a, (int, float)) and isinstance(value_b, (int, float)):
        return max(value_a, value_b)

    return value_a
