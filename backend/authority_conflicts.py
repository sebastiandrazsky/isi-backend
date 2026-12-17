"""
Detect and resolve disagreements between external authorities on the same field.

Two authorities (for example BIS and IMF on financial concentration) can
report different values. The higher tier wins a cross-tier conflict. A
same-tier conflict resolves to the more conservative value and raises a
warning. Two Tier 1 authorities disagreeing is critical and restricts
output. Conflicts are recorded with provenance rather than treated as
errors, since they reflect real measurement differences.
"""

from __future__ import annotations

from typing import Any

from backend.external_authority_registry import (
    AUTHORITY_TIER_ORDER,
    AuthorityTier,
    get_authority_by_id,
)


class ConflictSeverity:
    INFO = "INFO"           # Minor disagreement, same direction
    WARNING = "WARNING"     # Significant disagreement
    ERROR = "ERROR"         # Major disagreement, may affect output
    CRITICAL = "CRITICAL"   # Irreconcilable, must restrict output


VALID_CONFLICT_SEVERITIES = frozenset({
    ConflictSeverity.INFO,
    ConflictSeverity.WARNING,
    ConflictSeverity.ERROR,
    ConflictSeverity.CRITICAL,
})


def detect_authority_conflicts(
    authority_claims: list[dict[str, Any]],
) -> dict[str, Any]:
    """Detect and resolve disagreements among authority claims.

    Each claim is a dict with authority_id, field and value. Claims are
    compared pairwise within each field.

    Returns a dict with the conflicts, their resolutions, warnings, and
    whether output must be restricted.
    """
    if not authority_claims:
        return {
            "n_claims": 0,
            "n_conflicts": 0,
            "conflicts": [],
            "resolutions": [],
            "has_critical": False,
            "output_restricted": False,
            "warnings": [],
            "n_warnings": 0,
            "honesty_note": (
                "Authority conflict engine processed 0 claims, "
                "detected 0 conflicts. No critical conflicts."
            ),
        }

    claims_by_field: dict[str, list[dict[str, Any]]] = {}
    for claim in authority_claims:
        field = claim.get("field", "unknown")
        if field not in claims_by_field:
            claims_by_field[field] = []
        claims_by_field[field].append(claim)

    conflicts: list[dict[str, Any]] = []
    resolutions: list[dict[str, Any]] = []
    warnings: list[str] = []
    has_critical = False
    output_restricted = False

    for field, field_claims in claims_by_field.items():
        if len(field_claims) < 2:
            continue

        for i in range(len(field_claims)):
            for j in range(i + 1, len(field_claims)):
                claim_a = field_claims[i]
                claim_b = field_claims[j]

                if _values_agree(claim_a.get("value"), claim_b.get("value")):
                    continue

                auth_a = get_authority_by_id(claim_a.get("authority_id", ""))
                auth_b = get_authority_by_id(claim_b.get("authority_id", ""))

                tier_a = auth_a["tier"] if auth_a else "UNKNOWN"
                tier_b = auth_b["tier"] if auth_b else "UNKNOWN"
                name_a = auth_a["name"] if auth_a else claim_a.get("authority_id", "unknown")
                name_b = auth_b["name"] if auth_b else claim_b.get("authority_id", "unknown")

                severity = _assess_conflict_severity(
                    tier_a, tier_b,
                    claim_a.get("value"), claim_b.get("value"),
                )

                if severity == ConflictSeverity.CRITICAL:
                    has_critical = True
                    output_restricted = True

                conflict_record = {
                    "field": field,
                    "authority_a": name_a,
                    "authority_a_id": claim_a.get("authority_id"),
                    "authority_a_tier": tier_a,
                    "value_a": claim_a.get("value"),
                    "authority_b": name_b,
                    "authority_b_id": claim_b.get("authority_id"),
                    "authority_b_tier": tier_b,
                    "value_b": claim_b.get("value"),
                    "severity": severity,
                }
                conflicts.append(conflict_record)

                resolution = _resolve_authority_conflict(
                    field, claim_a, claim_b, tier_a, tier_b, name_a, name_b,
                )
                resolutions.append(resolution)
                if resolution.get("warning"):
                    warnings.append(resolution["warning"])

    return {
        "n_claims": len(authority_claims),
        "n_conflicts": len(conflicts),
        "conflicts": conflicts,
        "resolutions": resolutions,
        "has_critical": has_critical,
        "output_restricted": output_restricted,
        "warnings": warnings,
        "n_warnings": len(warnings),
        "honesty_note": (
            f"Authority conflict engine processed {len(authority_claims)} claims, "
            f"detected {len(conflicts)} conflicts. "
            f"{'CRITICAL conflicts detected — output restricted.' if has_critical else 'No critical conflicts.'}"
        ),
    }


def _resolve_authority_conflict(
    field: str,
    claim_a: dict[str, Any],
    claim_b: dict[str, Any],
    tier_a: str,
    tier_b: str,
    name_a: str,
    name_b: str,
) -> dict[str, Any]:
    order_a = AUTHORITY_TIER_ORDER.get(tier_a, 999)
    order_b = AUTHORITY_TIER_ORDER.get(tier_b, 999)

    # A lower tier order means a higher-ranked authority.
    if order_a < order_b:
        return {
            "field": field,
            "resolved_value": claim_a.get("value"),
            "resolved_by": name_a,
            "reason": (
                f"{name_a} ({tier_a}) outranks {name_b} ({tier_b}). "
                f"Higher-tier authority prevails."
            ),
            "warning": (
                f"Authority conflict on {field}: {name_a} ({tier_a}) says "
                f"{claim_a.get('value')}, {name_b} ({tier_b}) says "
                f"{claim_b.get('value')}. Resolved to {claim_a.get('value')}."
            ),
        }
    elif order_b < order_a:
        return {
            "field": field,
            "resolved_value": claim_b.get("value"),
            "resolved_by": name_b,
            "reason": (
                f"{name_b} ({tier_b}) outranks {name_a} ({tier_a}). "
                f"Higher-tier authority prevails."
            ),
            "warning": (
                f"Authority conflict on {field}: {name_b} ({tier_b}) says "
                f"{claim_b.get('value')}, {name_a} ({tier_a}) says "
                f"{claim_a.get('value')}. Resolved to {claim_b.get('value')}."
            ),
        }
    else:
        conservative = _more_conservative(
            claim_a.get("value"), claim_b.get("value"),
        )
        return {
            "field": field,
            "resolved_value": conservative,
            "resolved_by": "conservative_resolution",
            "reason": (
                f"{name_a} and {name_b} are both {tier_a}. "
                f"Same-tier conflict resolved to more conservative value."
            ),
            "warning": (
                f"SAME-TIER authority conflict on {field}: {name_a} says "
                f"{claim_a.get('value')}, {name_b} says {claim_b.get('value')}. "
                f"Conservative value used: {conservative}."
            ),
        }


def _assess_conflict_severity(
    tier_a: str,
    tier_b: str,
    value_a: Any,
    value_b: Any,
) -> str:
    if tier_a == AuthorityTier.TIER_1_PRIMARY and tier_b == AuthorityTier.TIER_1_PRIMARY:
        return ConflictSeverity.CRITICAL

    order_a = AUTHORITY_TIER_ORDER.get(tier_a, 999)
    order_b = AUTHORITY_TIER_ORDER.get(tier_b, 999)
    if abs(order_a - order_b) >= 2:
        return ConflictSeverity.ERROR

    if tier_a == tier_b:
        return ConflictSeverity.WARNING

    return ConflictSeverity.INFO


def _values_agree(
    value_a: Any,
    value_b: Any,
    tolerance: float = 0.05,
) -> bool:
    """Numbers agree if they differ by less than `tolerance` relative to the
    larger magnitude (floored at 1.0). Strings compare case-insensitively.
    """
    if value_a is None or value_b is None:
        return value_a is None and value_b is None

    if isinstance(value_a, bool) and isinstance(value_b, bool):
        return value_a == value_b

    if isinstance(value_a, (int, float)) and isinstance(value_b, (int, float)):
        denominator = max(abs(value_a), abs(value_b), 1.0)
        return abs(value_a - value_b) / denominator < tolerance

    if isinstance(value_a, str) and isinstance(value_b, str):
        return value_a.upper() == value_b.upper()

    return value_a == value_b


def _more_conservative(value_a: Any, value_b: Any) -> Any:
    """Booleans give False if either is False. Numbers give the larger value,
    since higher concentration is worse. Anything else returns value_a.
    """
    if isinstance(value_a, bool) and isinstance(value_b, bool):
        return False if (not value_a or not value_b) else True

    if isinstance(value_a, (int, float)) and isinstance(value_b, (int, float)):
        return max(value_a, value_b)

    return value_a
