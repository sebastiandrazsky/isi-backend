"""Epistemic hierarchy: which source prevails when claims disagree.

From highest to lowest authority: external authority (BIS, IMF, IEA,
Eurostat, OECD, SIPRI, USGS, EU CRM), structural benchmarks, ISI's own
governance assessment, ISI's computed values, and inferences derived from
those values. A higher level overrides a lower one, so a derived inference
can never override an external authority. The order is fixed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


class EpistemicLevel:
    """Epistemic authority levels, highest first.

    A higher level always overrides a lower one in a conflict.
    """
    EXTERNAL_AUTHORITY = "EXTERNAL_AUTHORITY"
    STRUCTURAL_BENCHMARK = "STRUCTURAL_BENCHMARK"
    INTERNAL_GOVERNANCE = "INTERNAL_GOVERNANCE"
    INTERNAL_COMPUTATION = "INTERNAL_COMPUTATION"
    DERIVED_INFERENCE = "DERIVED_INFERENCE"


# Lower value is higher authority.
EPISTEMIC_ORDER: dict[str, int] = {
    EpistemicLevel.EXTERNAL_AUTHORITY: 0,
    EpistemicLevel.STRUCTURAL_BENCHMARK: 1,
    EpistemicLevel.INTERNAL_GOVERNANCE: 2,
    EpistemicLevel.INTERNAL_COMPUTATION: 3,
    EpistemicLevel.DERIVED_INFERENCE: 4,
}

VALID_EPISTEMIC_LEVELS = frozenset(EPISTEMIC_ORDER.keys())

EPISTEMIC_DESCRIPTIONS: dict[str, str] = {
    EpistemicLevel.EXTERNAL_AUTHORITY: (
        "Data from recognized international bodies (BIS, IMF, IEA, "
        "Eurostat, OECD, SIPRI, USGS, EU CRM). Highest epistemic "
        "authority. Internal computation must defer."
    ),
    EpistemicLevel.STRUCTURAL_BENCHMARK: (
        "Hard structural constraints (EU membership, geographic facts, "
        "commodity classifications). Cannot be overridden by data."
    ),
    EpistemicLevel.INTERNAL_GOVERNANCE: (
        "ISI's data quality assessment: governance tiers, eligibility, "
        "comparability. Based on internal evaluation of data integrity."
    ),
    EpistemicLevel.INTERNAL_COMPUTATION: (
        "ISI's computed values: axis scores, composite indices, HHI "
        "concentrations. These are the system's analytical outputs."
    ),
    EpistemicLevel.DERIVED_INFERENCE: (
        "Anything inferred from computed values: rankings, "
        "classifications, scenario simulations, trend extrapolations. "
        "Lowest epistemic authority."
    ),
}


@dataclass(frozen=True)
class EpistemicClaim:
    """A single claim with epistemic provenance.

    Every value in the system should be traceable to an EpistemicClaim
    that records who says it, at what level, and with what confidence.

    Attributes:
        field: The field this claim is about (e.g., "governance_tier").
        value: The claimed value.
        level: The epistemic level of the source.
        source: Human-readable source identifier.
        source_id: Machine-readable source identifier.
        confidence: Source confidence (0.0 to 1.0). None if not applicable.
        justification: Why this claim is at this level.
    """
    field: str
    value: Any
    level: str
    source: str
    source_id: str
    confidence: float | None = None
    justification: str = ""

    def __post_init__(self) -> None:
        if self.level not in VALID_EPISTEMIC_LEVELS:
            raise ValueError(
                f"Invalid epistemic level: {self.level}. "
                f"Must be one of {sorted(VALID_EPISTEMIC_LEVELS)}"
            )
        if self.confidence is not None and not (0.0 <= self.confidence <= 1.0):
            raise ValueError(
                f"Confidence must be between 0.0 and 1.0, got {self.confidence}"
            )


def epistemic_authority(level: str) -> int:
    """Return the authority rank of an epistemic level.

    Lower number = higher authority.
    Returns 999 for unknown levels (lowest possible authority).
    """
    return EPISTEMIC_ORDER.get(level, 999)


def outranks(level_a: str, level_b: str) -> bool:
    """True if level_a has strictly higher epistemic authority than level_b."""
    return epistemic_authority(level_a) < epistemic_authority(level_b)


def resolve_conflict(
    claim_a: EpistemicClaim,
    claim_b: EpistemicClaim,
) -> tuple[EpistemicClaim, EpistemicClaim, str]:
    """Resolve a conflict between two claims by epistemic authority.

    The claim with higher epistemic authority wins. On a tie, claim_a is
    kept and the returned reason flags the conflict for domain logic.

    Returns:
        (winner, loser, resolution_reason)
    """
    auth_a = epistemic_authority(claim_a.level)
    auth_b = epistemic_authority(claim_b.level)

    if auth_a < auth_b:
        return (
            claim_a,
            claim_b,
            f"Claim from {claim_a.source} ({claim_a.level}) outranks "
            f"claim from {claim_b.source} ({claim_b.level}). "
            f"Higher epistemic authority prevails.",
        )
    elif auth_b < auth_a:
        return (
            claim_b,
            claim_a,
            f"Claim from {claim_b.source} ({claim_b.level}) outranks "
            f"claim from {claim_a.source} ({claim_a.level}). "
            f"Higher epistemic authority prevails.",
        )
    else:
        # Which value is more restrictive depends on the field, so keep the
        # first claim and leave the decision to domain logic.
        return (
            claim_a,
            claim_b,
            f"Both claims at same level ({claim_a.level}). "
            f"Claim from {claim_a.source} retained (first-registered). "
            f"Same-level conflicts should be resolved by domain logic.",
        )


def build_claim(
    field: str,
    value: Any,
    level: str,
    source: str,
    source_id: str = "",
    confidence: float | None = None,
    justification: str = "",
) -> EpistemicClaim:
    """Build an EpistemicClaim. source_id defaults to a slug of source."""
    return EpistemicClaim(
        field=field,
        value=value,
        level=level,
        source=source,
        source_id=source_id or source.lower().replace(" ", "_"),
        confidence=confidence,
        justification=justification,
    )


def claim_to_dict(claim: EpistemicClaim) -> dict[str, Any]:
    return {
        "field": claim.field,
        "value": claim.value,
        "level": claim.level,
        "source": claim.source,
        "source_id": claim.source_id,
        "confidence": claim.confidence,
        "justification": claim.justification,
        "authority_rank": epistemic_authority(claim.level),
    }


def get_hierarchy() -> list[dict[str, Any]]:
    """Return the hierarchy as a list, highest authority first."""
    return [
        {
            "level": level,
            "authority_rank": rank,
            "description": EPISTEMIC_DESCRIPTIONS.get(level, ""),
        }
        for level, rank in sorted(EPISTEMIC_ORDER.items(), key=lambda x: x[1])
    ]
