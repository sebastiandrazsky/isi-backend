"""Construct validity enforcement for ISI axes.

Some axes measure a proxy instead of the construct their label names (for
example, axis 6 logistics for non-EU countries uses Comtrade trade data).
That is a measurement problem, not a data-quality one. At full weight such
an axis would make the composite look better supported than it is, so it
gets a capped weight or is excluded. Each decision records the rule_ids
(CE-001 to CE-004) that produced it.
"""

from __future__ import annotations

from typing import Any


class ConstructValidityClass:
    """Classification of axis construct validity.

    VALID:    Axis measures what it claims. Full composite contribution.
    DEGRADED: Axis uses construct substitution (proxy, not genuine measurement).
              Contribution capped at DEGRADED_WEIGHT_CAP.
    INVALID:  Substituted construct or axis 6 proxy with DIVERGENT external
              alignment, or no data at all. Excluded from composite entirely.
    """
    VALID = "CONSTRUCT_VALID"
    DEGRADED = "CONSTRUCT_DEGRADED"
    INVALID = "CONSTRUCT_INVALID"


VALID_CONSTRUCT_CLASSES = frozenset({
    ConstructValidityClass.VALID,
    ConstructValidityClass.DEGRADED,
    ConstructValidityClass.INVALID,
})

# Fraction of its composite weight a DEGRADED axis keeps. A substituted
# construct still measures something related, so it is capped, not dropped.
DEGRADED_WEIGHT_CAP = 0.50

MIN_VALID_AXES_FOR_COMPOSITE = 3


CONSTRUCT_ENFORCEMENT_RULES: list[dict[str, str]] = [
    {
        "rule_id": "CE-001",
        "name": "Construct Substitution Degrades Axis",
        "description": (
            "If an axis uses CONSTRUCT_SUBSTITUTION (measurement does not "
            "match axis label), the axis is DEGRADED — its contribution "
            "to composite is capped."
        ),
        "trigger": "readiness_level == CONSTRUCT_SUBSTITUTION",
        "action": "DEGRADE — cap composite weight",
    },
    {
        "rule_id": "CE-002",
        "name": "Invalid Construct Excludes Axis",
        "description": (
            "If an axis has CONSTRUCT_SUBSTITUTION AND external validation "
            "shows DIVERGENT alignment on that axis, the construct is "
            "INVALID — excluded from composite entirely."
        ),
        "trigger": (
            "readiness_level == CONSTRUCT_SUBSTITUTION AND "
            "external_alignment == DIVERGENT"
        ),
        "action": "EXCLUDE from composite",
    },
    {
        "rule_id": "CE-003",
        "name": "Logistics Proxy Requires Alignment Evidence",
        "description": (
            "Axis 6 (logistics) for non-EU countries uses Comtrade trade "
            "data as a proxy for logistics capacity. This is acceptable "
            "ONLY if external benchmarks (UNCTAD LSCI, WB LPI) show at "
            "least WEAKLY_ALIGNED."
        ),
        "trigger": (
            "axis_id == 6 AND is_proxy AND "
            "alignment NOT in (STRONGLY_ALIGNED, WEAKLY_ALIGNED)"
        ),
        "action": "DEGRADE or EXCLUDE depending on alignment",
    },
    {
        "rule_id": "CE-004",
        "name": "Insufficient Valid Axes Blocks Composite",
        "description": (
            f"If fewer than {MIN_VALID_AXES_FOR_COMPOSITE} axes have "
            f"CONSTRUCT_VALID status, the composite score is not "
            f"defensible and should not be produced."
        ),
        "trigger": f"n_valid_axes < {MIN_VALID_AXES_FOR_COMPOSITE}",
        "action": "Block composite production",
    },
]


def enforce_construct_validity(
    axis_id: int,
    readiness_level: str,
    is_proxy: bool = False,
    external_alignment_class: str | None = None,
) -> dict[str, Any]:
    """Enforce construct validity for a single axis.

    Args:
        axis_id: ISI axis number (1-6).
        readiness_level: From ReadinessLevel (SOURCE_CONFIDENT, ...,
            CONSTRUCT_SUBSTITUTION, NOT_AVAILABLE).
        is_proxy: Whether this axis uses proxy data for this country.
        external_alignment_class: AlignmentClass from external validation
            for this axis. None if not assessed.

    Returns:
        Enforcement result with construct_validity_class, weight_factor,
        applied_rules, and explanation.
    """
    applied_rules: list[str] = []
    reasons: list[str] = []

    validity_class = ConstructValidityClass.VALID
    weight_factor = 1.0

    # CE-001: construct substitution degrades the axis.
    if readiness_level == "CONSTRUCT_SUBSTITUTION":
        validity_class = ConstructValidityClass.DEGRADED
        weight_factor = DEGRADED_WEIGHT_CAP
        applied_rules.append("CE-001")
        reasons.append(
            f"Axis {axis_id} uses CONSTRUCT_SUBSTITUTION — measurement "
            f"does not match axis label. Weight capped at {DEGRADED_WEIGHT_CAP}."
        )

        # CE-002: with DIVERGENT external alignment it is INVALID.
        if external_alignment_class == "DIVERGENT":
            validity_class = ConstructValidityClass.INVALID
            weight_factor = 0.0
            applied_rules.append("CE-002")
            reasons.append(
                f"Axis {axis_id} CONSTRUCT_SUBSTITUTION + DIVERGENT "
                f"external alignment → INVALID. Excluded from composite."
            )

    # CE-003: a logistics proxy needs alignment evidence.
    if axis_id == 6 and is_proxy:
        aligned_classes = {"STRONGLY_ALIGNED", "WEAKLY_ALIGNED"}
        if external_alignment_class not in aligned_classes:
            if validity_class == ConstructValidityClass.VALID:
                validity_class = ConstructValidityClass.DEGRADED
                weight_factor = DEGRADED_WEIGHT_CAP
            applied_rules.append("CE-003")
            if external_alignment_class == "DIVERGENT":
                validity_class = ConstructValidityClass.INVALID
                weight_factor = 0.0
                reasons.append(
                    f"Axis 6 logistics proxy with DIVERGENT alignment → "
                    f"INVALID. No evidence proxy captures logistics capacity."
                )
            elif external_alignment_class is None or external_alignment_class == "NO_DATA":
                reasons.append(
                    f"Axis 6 logistics proxy without alignment evidence. "
                    f"Degraded — cannot confirm proxy measures logistics."
                )
            else:
                reasons.append(
                    f"Axis 6 logistics proxy with alignment class "
                    f"'{external_alignment_class}'. Degraded pending "
                    f"stronger evidence."
                )

    # No data makes the axis INVALID regardless of the rules above.
    if readiness_level == "NOT_AVAILABLE":
        validity_class = ConstructValidityClass.INVALID
        weight_factor = 0.0
        if "CE-001" not in applied_rules and "CE-002" not in applied_rules:
            applied_rules.append("CE-004")
        reasons.append(
            f"Axis {axis_id} has NO data. Cannot contribute to composite."
        )

    return {
        "axis_id": axis_id,
        "construct_validity_class": validity_class,
        "weight_factor": weight_factor,
        "readiness_level": readiness_level,
        "is_proxy": is_proxy,
        "external_alignment_class": external_alignment_class,
        "applied_rules": applied_rules,
        "reasons": reasons,
        "explanation": "; ".join(reasons) if reasons else (
            f"Axis {axis_id} construct is valid — full composite contribution."
        ),
    }


def enforce_all_axes(
    readiness_matrix: list[dict[str, Any]],
    axis_alignment_map: dict[int, str] | None = None,
) -> dict[str, Any]:
    """Enforce construct validity across all 6 axes for a country.

    Args:
        readiness_matrix: Output of build_axis_readiness_matrix(), a list of
            per-axis readiness dicts with fields: axis_id, readiness_level,
            construct_substitution, proxy_used.
        axis_alignment_map: {axis_id: alignment_class} from external
            validation. None if not assessed.

    Returns:
        Full enforcement result with per-axis results, composite_producible,
        and effective weights.
    """
    alignment_map = axis_alignment_map or {}
    per_axis: list[dict[str, Any]] = []

    for readiness in readiness_matrix:
        axis_id = readiness["axis_id"]
        level = readiness.get("readiness_level", "NOT_AVAILABLE")
        is_proxy = readiness.get("proxy_used", False)
        alignment = alignment_map.get(axis_id)

        result = enforce_construct_validity(
            axis_id=axis_id,
            readiness_level=level,
            is_proxy=is_proxy,
            external_alignment_class=alignment,
        )
        per_axis.append(result)

    n_valid = sum(1 for r in per_axis if r["construct_validity_class"] == ConstructValidityClass.VALID)
    n_degraded = sum(1 for r in per_axis if r["construct_validity_class"] == ConstructValidityClass.DEGRADED)
    n_invalid = sum(1 for r in per_axis if r["construct_validity_class"] == ConstructValidityClass.INVALID)

    composite_producible = n_valid >= MIN_VALID_AXES_FOR_COMPOSITE

    blocked_rules: list[str] = []
    if not composite_producible:
        blocked_rules.append("CE-004")

    effective_weights: dict[int, float] = {}
    for r in per_axis:
        effective_weights[r["axis_id"]] = r["weight_factor"]

    # Normalized effective weights (sum to 1.0 for contributing axes)
    total_weight = sum(w for w in effective_weights.values() if w > 0)
    normalized_weights: dict[int, float] = {}
    for ax, w in effective_weights.items():
        if total_weight > 0 and w > 0:
            normalized_weights[ax] = round(w / total_weight, 8)
        else:
            normalized_weights[ax] = 0.0

    return {
        "per_axis": per_axis,
        "n_valid": n_valid,
        "n_degraded": n_degraded,
        "n_invalid": n_invalid,
        "composite_producible": composite_producible,
        "blocked_rules": blocked_rules,
        "effective_weights": effective_weights,
        "normalized_weights": normalized_weights,
        "honesty_note": (
            f"Construct enforcement: {n_valid} VALID, {n_degraded} DEGRADED, "
            f"{n_invalid} INVALID axes. "
            f"{'Composite IS producible.' if composite_producible else 'Composite IS NOT producible — insufficient valid axes.'} "
            f"Degraded axes contribute at {DEGRADED_WEIGHT_CAP:.0%} weight. "
            f"Invalid axes are excluded entirely."
        ),
    }


def compute_construct_adjusted_composite(
    axis_scores: dict[int, float | None],
    enforcement_result: dict[str, Any],
) -> dict[str, Any]:
    """Compute composite score with construct validity adjustments.

    Unlike the raw unweighted mean, this applies construct-adjusted
    weights: VALID axes get full weight, DEGRADED axes get capped weight,
    INVALID axes get zero weight.

    Args:
        axis_scores: {axis_id: score_or_None} for axes 1-6.
        enforcement_result: Output of enforce_all_axes().

    Returns:
        Adjusted composite with comparison to raw composite.
    """
    if not enforcement_result["composite_producible"]:
        return {
            "adjusted_composite": None,
            "raw_composite": _raw_mean(axis_scores),
            "composite_blocked": True,
            "block_reason": (
                f"Only {enforcement_result['n_valid']} VALID axes — "
                f"minimum {MIN_VALID_AXES_FOR_COMPOSITE} required."
            ),
            "effective_weights": enforcement_result["effective_weights"],
        }

    weights = enforcement_result["effective_weights"]
    weighted_sum = 0.0
    total_weight = 0.0

    for axis_id in range(1, 7):
        score = axis_scores.get(axis_id)
        w = weights.get(axis_id, 0.0)
        if score is not None and w > 0:
            weighted_sum += score * w
            total_weight += w

    if total_weight == 0:
        adjusted = None
    else:
        adjusted = round(weighted_sum / total_weight, 8)

    raw = _raw_mean(axis_scores)

    return {
        "adjusted_composite": adjusted,
        "raw_composite": raw,
        "composite_blocked": False,
        "adjustment_delta": (
            round(adjusted - raw, 8)
            if adjusted is not None and raw is not None
            else None
        ),
        "effective_weights": weights,
        "honesty_note": (
            f"Adjusted composite applies construct validity weights. "
            f"Raw (unweighted) mean: {raw}. Adjusted: {adjusted}. "
            f"{'Delta shows construct substitution impact.' if adjusted != raw else 'No adjustment needed — all constructs valid.'}"
        ),
    }


def _raw_mean(axis_scores: dict[int, float | None]) -> float | None:
    """Compute raw unweighted mean of available axis scores."""
    valid = [s for s in axis_scores.values() if s is not None]
    if not valid:
        return None
    return round(sum(valid) / len(valid), 8)


def should_exclude_from_ranking(
    enforcement_result: dict[str, Any],
) -> dict[str, Any]:
    """Decide whether construct enforcement keeps a country out of rankings.

    A country is excluded when its composite is blocked (too few VALID
    axes) or when 3 or more of its axes are INVALID.
    """
    blocked = not enforcement_result["composite_producible"]
    n_invalid = enforcement_result["n_invalid"]

    exclude = blocked or n_invalid >= 3

    reasons: list[str] = []
    if blocked:
        reasons.append(
            f"Composite not producible — {enforcement_result['n_valid']} "
            f"valid axes (min {MIN_VALID_AXES_FOR_COMPOSITE})"
        )
    if n_invalid >= 3:
        reasons.append(
            f"{n_invalid} axes with INVALID construct — majority of profile "
            f"is not measuring stated constructs"
        )

    return {
        "exclude_from_ranking": exclude,
        "reasons": reasons,
        "n_invalid_axes": n_invalid,
        "n_valid_axes": enforcement_result["n_valid"],
        "rule_id": "CE-004" if blocked else ("CE-002" if n_invalid >= 3 else None),
    }


def get_construct_enforcement_rules() -> list[dict[str, str]]:
    """Return a shallow copy of the rule registry."""
    return list(CONSTRUCT_ENFORCEMENT_RULES)


def get_degraded_weight_cap() -> float:
    return DEGRADED_WEIGHT_CAP
