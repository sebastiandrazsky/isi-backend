"""
Pick one winning authority per field when external authorities disagree.

authority_conflicts detects disagreements; this module makes a single,
deterministic decision with reasons for the winner and each loser. Claims
are ranked on tier, recency, domain specificity, construct validity and
data coverage. If the top two are too close to call, no authority wins:
the most conservative value is used and the residual conflict is flagged.
"""

from __future__ import annotations

from typing import Any

from backend.external_authority_registry import (
    AuthorityTier,
    AUTHORITY_TIER_ORDER,
    get_authority_by_id,
)


# Precedence dimensions scored for each claim:
# Tier: scored by _tier_to_score, higher tiers score higher
# Recency: 0.0 (oldest) to 1.0 (most recent)
# Domain specificity: 0.0 (general) to 1.0 (highly specific)
# Construct validity: 0.0 (weak) to 1.0 (strong)
# Data coverage: 0.0 (sparse) to 1.0 (comprehensive)


class PrecedenceOutcome:
    RESOLVED = "RESOLVED"           # Clear winner determined
    CONSERVATIVE_BOUND = "CONSERVATIVE_BOUND"  # Near tie, conservative value
    UNRESOLVABLE = "UNRESOLVABLE"   # Cannot determine precedence


VALID_PRECEDENCE_OUTCOMES = frozenset({
    PrecedenceOutcome.RESOLVED,
    PrecedenceOutcome.CONSERVATIVE_BOUND,
    PrecedenceOutcome.UNRESOLVABLE,
})


def resolve_authority_precedence(
    claims: list[dict[str, Any]],
    field: str | None = None,
) -> dict[str, Any]:
    """Pick the winning authority for one field.

    Each claim has authority_id and value, plus optional recency,
    domain_specificity, construct_validity and data_coverage scores in
    [0, 1] (default 0.5). Claims are ranked by a weighted composite of
    tier (40%) and those four scores. If the top two are within 0.05,
    no authority wins and the most conservative value is used.

    Args:
        claims: Authority claims with metadata.
        field: Name of the disputed field, used only in the output.

    Returns:
        Resolution dict with the winner, losers, reasoning and any
        residual conflict.
    """
    if not claims:
        return {
            "outcome": PrecedenceOutcome.UNRESOLVABLE,
            "field": field,
            "winning_authority": None,
            "winning_value": None,
            "precedence_reason": "No claims to resolve.",
            "losing_authorities": [],
            "residual_conflict": False,
            "residual_conflict_severity": "NONE",
            "conservative_bound_applied": False,
            "n_claims": 0,
            "honesty_note": (
                "Authority precedence: no claims provided. "
                "Cannot resolve precedence without authority claims."
            ),
        }

    if len(claims) == 1:
        claim = claims[0]
        authority_id = claim.get("authority_id", "unknown")
        authority = get_authority_by_id(authority_id)
        tier = authority["tier"] if authority else "UNKNOWN"

        return {
            "outcome": PrecedenceOutcome.RESOLVED,
            "field": field,
            "winning_authority": authority_id,
            "winning_value": claim.get("value"),
            "winning_tier": tier,
            "precedence_reason": (
                f"Single authority ({authority_id}, {tier}) — "
                f"no conflict to resolve."
            ),
            "losing_authorities": [],
            "residual_conflict": False,
            "residual_conflict_severity": "NONE",
            "conservative_bound_applied": False,
            "n_claims": 1,
            "honesty_note": (
                f"Authority precedence for {field or 'field'}: "
                f"single authority {authority_id} — resolved trivially."
            ),
        }

    scored_claims = []
    for claim in claims:
        authority_id = claim.get("authority_id", "unknown")
        authority = get_authority_by_id(authority_id)
        tier = authority["tier"] if authority else AuthorityTier.TIER_3_SUPPORTING
        tier_score = _tier_to_score(tier)

        recency = claim.get("recency", 0.5)
        domain_specificity = claim.get("domain_specificity", 0.5)
        construct_validity = claim.get("construct_validity", 0.5)
        data_coverage = claim.get("data_coverage", 0.5)

        composite = (
            tier_score * 0.40
            + recency * 0.20
            + domain_specificity * 0.15
            + construct_validity * 0.15
            + data_coverage * 0.10
        )

        scored_claims.append({
            "authority_id": authority_id,
            "value": claim.get("value"),
            "tier": tier,
            "tier_score": tier_score,
            "recency": recency,
            "domain_specificity": domain_specificity,
            "construct_validity": construct_validity,
            "data_coverage": data_coverage,
            "composite_score": round(composite, 4),
        })

    scored_claims.sort(key=lambda c: c["composite_score"], reverse=True)

    winner = scored_claims[0]
    runner_up = scored_claims[1]

    margin = winner["composite_score"] - runner_up["composite_score"]

    if margin < 0.05:
        conservative_value = _conservative_value(
            [c["value"] for c in scored_claims],
        )
        losing = [
            {
                "authority_id": c["authority_id"],
                "tier": c["tier"],
                "value": c["value"],
                "composite_score": c["composite_score"],
                "reason": "Too close to call — conservative bound applied.",
            }
            for c in scored_claims
        ]

        # Severity follows the highest tier among the claims.
        tiers = {c["tier"] for c in scored_claims}
        if AuthorityTier.TIER_1_PRIMARY in tiers:
            severity = "CRITICAL"
        elif AuthorityTier.TIER_2_AUTHORITATIVE in tiers:
            severity = "ERROR"
        else:
            severity = "WARNING"

        return {
            "outcome": PrecedenceOutcome.CONSERVATIVE_BOUND,
            "field": field,
            "winning_authority": None,
            "winning_value": conservative_value,
            "precedence_reason": (
                f"Precedence margin too small ({margin:.4f} < 0.05). "
                f"Enforcing conservative bound: {conservative_value}."
            ),
            "losing_authorities": losing,
            "residual_conflict": True,
            "residual_conflict_severity": severity,
            "conservative_bound_applied": True,
            "conservative_value": conservative_value,
            "margin": round(margin, 4),
            "n_claims": len(claims),
            "scored_claims": scored_claims,
            "honesty_note": (
                f"Authority precedence for {field or 'field'}: "
                f"CONSERVATIVE BOUND applied. {len(claims)} claims, "
                f"margin {margin:.4f} too small to determine winner. "
                f"Residual conflict severity: {severity}."
            ),
        }

    losers = [
        {
            "authority_id": c["authority_id"],
            "tier": c["tier"],
            "value": c["value"],
            "composite_score": c["composite_score"],
            "reason": (
                f"Outranked by {winner['authority_id']} "
                f"(margin: {winner['composite_score'] - c['composite_score']:.4f})."
            ),
        }
        for c in scored_claims[1:]
    ]

    # A clear winner can still leave losers that report different values.
    residual = any(
        c["value"] != winner["value"] for c in scored_claims[1:]
    )
    residual_severity = "NONE"
    if residual:
        loser_tiers = {c["tier"] for c in scored_claims[1:]}
        if AuthorityTier.TIER_1_PRIMARY in loser_tiers:
            residual_severity = "ERROR"
        elif AuthorityTier.TIER_2_AUTHORITATIVE in loser_tiers:
            residual_severity = "WARNING"
        else:
            residual_severity = "INFO"

    return {
        "outcome": PrecedenceOutcome.RESOLVED,
        "field": field,
        "winning_authority": winner["authority_id"],
        "winning_value": winner["value"],
        "winning_tier": winner["tier"],
        "winning_score": winner["composite_score"],
        "precedence_reason": (
            f"{winner['authority_id']} ({winner['tier']}) wins with "
            f"composite score {winner['composite_score']:.4f} "
            f"(margin: {margin:.4f} over runner-up)."
        ),
        "losing_authorities": losers,
        "residual_conflict": residual,
        "residual_conflict_severity": residual_severity,
        "conservative_bound_applied": False,
        "margin": round(margin, 4),
        "n_claims": len(claims),
        "scored_claims": scored_claims,
        "honesty_note": (
            f"Authority precedence for {field or 'field'}: "
            f"RESOLVED. Winner: {winner['authority_id']} ({winner['tier']}). "
            f"{len(claims)} claims evaluated, margin {margin:.4f}. "
            f"{'Residual conflict remains (losers disagree).' if residual else 'No residual conflict.'}"
        ),
    }


def resolve_multi_field_precedence(
    field_claims: dict[str, list[dict[str, Any]]],
) -> dict[str, Any]:
    """Resolve authority precedence for multiple fields at once.

    Args:
        field_claims: Mapping of field name to its authority claims.

    Returns:
        Dict with per-field resolutions and overall summary.
    """
    resolutions: dict[str, dict[str, Any]] = {}
    n_resolved = 0
    n_conservative = 0
    n_unresolvable = 0
    has_residual = False

    for field_name, claims in field_claims.items():
        resolution = resolve_authority_precedence(claims, field=field_name)
        resolutions[field_name] = resolution

        outcome = resolution["outcome"]
        if outcome == PrecedenceOutcome.RESOLVED:
            n_resolved += 1
        elif outcome == PrecedenceOutcome.CONSERVATIVE_BOUND:
            n_conservative += 1
        else:
            n_unresolvable += 1

        if resolution.get("residual_conflict", False):
            has_residual = True

    return {
        "resolutions": resolutions,
        "n_fields": len(field_claims),
        "n_resolved": n_resolved,
        "n_conservative_bound": n_conservative,
        "n_unresolvable": n_unresolvable,
        "has_residual_conflict": has_residual,
        "honesty_note": (
            f"Multi-field precedence: {len(field_claims)} fields. "
            f"{n_resolved} resolved, {n_conservative} conservative bound, "
            f"{n_unresolvable} unresolvable. "
            f"{'Residual conflicts remain.' if has_residual else 'No residual conflicts.'}"
        ),
    }


def _tier_to_score(tier: str) -> float:
    """Convert authority tier to a numeric score (higher = more precedence)."""
    tier_scores = {
        AuthorityTier.TIER_1_PRIMARY: 1.0,
        AuthorityTier.TIER_2_AUTHORITATIVE: 0.6,
        AuthorityTier.TIER_3_SUPPORTING: 0.3,
    }
    return tier_scores.get(tier, 0.1)


def _conservative_value(values: list[Any]) -> Any:
    """Return the most conservative value from a list.

    For booleans: False is more conservative.
    For numbers: higher is more conservative (higher concentration = worse).
    For strings with known orderings: most restrictive.
    """
    if not values:
        return None

    if all(isinstance(v, bool) for v in values):
        return any(v is False for v in values) is True and False or all(values)

    if all(isinstance(v, (int, float)) for v in values):
        return max(values)

    tier_order = {
        "FULLY_COMPARABLE": 0,
        "PARTIALLY_COMPARABLE": 1,
        "LOW_CONFIDENCE": 2,
        "NON_COMPARABLE": 3,
    }
    if all(isinstance(v, str) and v in tier_order for v in values):
        return max(values, key=lambda x: tier_order[x])

    return values[0]
