"""Decide how much output a country's data can support.

The truth resolver result, external overrides and data completeness can
each restrict the scope, and the most restrictive level wins. As scope
narrows, ranking goes first, then the composite, then axis scores and
classifications.
"""

from __future__ import annotations

from typing import Any


class ScopeLevel:
    """Permitted output scope, from least to most restrictive.

    FULL:         score, rank, classification, comparison and composite.
    RESTRICTED:   scores, composite and classification; no ranking or
                  comparison.
    CONTEXT_ONLY: scores and classification; no ranking, comparison or
                  composite.
    SUPPRESSED:   metadata and limitations only.
    BLOCKED:      nothing. Export must fail for this country.

    Every level below FULL requires caveats.
    """
    FULL = "FULL"
    RESTRICTED = "RESTRICTED"
    CONTEXT_ONLY = "CONTEXT_ONLY"
    SUPPRESSED = "SUPPRESSED"
    BLOCKED = "BLOCKED"


VALID_SCOPE_LEVELS = frozenset({
    ScopeLevel.FULL,
    ScopeLevel.RESTRICTED,
    ScopeLevel.CONTEXT_ONLY,
    ScopeLevel.SUPPRESSED,
    ScopeLevel.BLOCKED,
})

# Higher value means more restrictive.
SCOPE_ORDER: dict[str, int] = {
    ScopeLevel.FULL: 0,
    ScopeLevel.RESTRICTED: 1,
    ScopeLevel.CONTEXT_ONLY: 2,
    ScopeLevel.SUPPRESSED: 3,
    ScopeLevel.BLOCKED: 4,
}


def _most_restrictive_scope(*scopes: str) -> str:
    """Return the most restrictive of scopes. Unknown values count as BLOCKED."""
    worst_idx = max(SCOPE_ORDER.get(s, 4) for s in scopes)
    for level, idx in SCOPE_ORDER.items():
        if idx == worst_idx:
            return level
    return ScopeLevel.BLOCKED


SCOPE_PERMISSIONS: dict[str, dict[str, bool]] = {
    ScopeLevel.FULL: {
        "ranking_permitted": True,
        "comparison_permitted": True,
        "composite_permitted": True,
        "score_permitted": True,
        "classification_permitted": True,
        "caveats_required": False,
    },
    ScopeLevel.RESTRICTED: {
        "ranking_permitted": False,
        "comparison_permitted": False,
        "composite_permitted": True,
        "score_permitted": True,
        "classification_permitted": True,
        "caveats_required": True,
    },
    ScopeLevel.CONTEXT_ONLY: {
        "ranking_permitted": False,
        "comparison_permitted": False,
        "composite_permitted": False,
        "score_permitted": True,
        "classification_permitted": True,
        "caveats_required": True,
    },
    ScopeLevel.SUPPRESSED: {
        "ranking_permitted": False,
        "comparison_permitted": False,
        "composite_permitted": False,
        "score_permitted": False,
        "classification_permitted": False,
        "caveats_required": True,
    },
    ScopeLevel.BLOCKED: {
        "ranking_permitted": False,
        "comparison_permitted": False,
        "composite_permitted": False,
        "score_permitted": False,
        "classification_permitted": False,
        "caveats_required": True,
    },
}


def determine_permitted_scope(
    truth_result: dict[str, Any] | None = None,
    override_summary: dict[str, Any] | None = None,
    data_completeness: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Determine the permitted output scope for a country.

    Args:
        truth_result: Output of resolve_truth() for this country.
        override_summary: Output of compute_override_summary() if any.
        data_completeness: {axes_available, axes_required, ...}

    Returns:
        Scope determination with level, permissions, and reasons.
    """
    scope_reasons: list[dict[str, Any]] = []
    current_scope = ScopeLevel.FULL

    if truth_result is not None:
        truth_status = truth_result.get("truth_status", "VALID")
        export_blocked = truth_result.get("export_blocked", False)
        final_tier = truth_result.get("final_governance_tier", "FULLY_COMPARABLE")
        final_ranking = truth_result.get("final_ranking_eligible", True)
        final_composite_suppressed = truth_result.get(
            "final_composite_suppressed", False,
        )

        if export_blocked:
            current_scope = _most_restrictive_scope(current_scope, ScopeLevel.BLOCKED)
            scope_reasons.append({
                "check": "truth_export_blocked",
                "scope_applied": ScopeLevel.BLOCKED,
                "reason": (
                    "Truth resolver has blocked export. "
                    f"Block reasons: {truth_result.get('block_reasons', [])}"
                ),
            })

        if truth_status == "INVALID":
            current_scope = _most_restrictive_scope(
                current_scope, ScopeLevel.SUPPRESSED,
            )
            scope_reasons.append({
                "check": "truth_status_invalid",
                "scope_applied": ScopeLevel.SUPPRESSED,
                "reason": "Truth status is INVALID — irreconcilable contradictions.",
            })

        if final_tier == "NON_COMPARABLE":
            current_scope = _most_restrictive_scope(
                current_scope, ScopeLevel.SUPPRESSED,
            )
            scope_reasons.append({
                "check": "tier_non_comparable",
                "scope_applied": ScopeLevel.SUPPRESSED,
                "reason": "Governance tier is NON_COMPARABLE — no comparative output.",
            })

        if final_tier == "LOW_CONFIDENCE":
            current_scope = _most_restrictive_scope(
                current_scope, ScopeLevel.CONTEXT_ONLY,
            )
            scope_reasons.append({
                "check": "tier_low_confidence",
                "scope_applied": ScopeLevel.CONTEXT_ONLY,
                "reason": (
                    "Governance tier is LOW_CONFIDENCE — "
                    "scores available with mandatory caveats only."
                ),
            })

        if not final_ranking:
            current_scope = _most_restrictive_scope(
                current_scope, ScopeLevel.RESTRICTED,
            )
            scope_reasons.append({
                "check": "ranking_not_eligible",
                "scope_applied": ScopeLevel.RESTRICTED,
                "reason": "Country is not ranking-eligible.",
            })

        if final_composite_suppressed:
            current_scope = _most_restrictive_scope(
                current_scope, ScopeLevel.CONTEXT_ONLY,
            )
            scope_reasons.append({
                "check": "composite_suppressed",
                "scope_applied": ScopeLevel.CONTEXT_ONLY,
                "reason": "Composite score is suppressed — context-only output.",
            })

    if override_summary is not None:
        if override_summary.get("has_blocking", False):
            current_scope = _most_restrictive_scope(
                current_scope, ScopeLevel.BLOCKED,
            )
            scope_reasons.append({
                "check": "override_blocking",
                "scope_applied": ScopeLevel.BLOCKED,
                "reason": "Epistemic override engine detected blocking conflict.",
            })

        n_accepted = override_summary.get("n_accepted", 0)
        n_restricted = override_summary.get("n_restricted", 0)
        if n_accepted > 0 or n_restricted > 0:
            current_scope = _most_restrictive_scope(
                current_scope, ScopeLevel.RESTRICTED,
            )
            scope_reasons.append({
                "check": "override_restrictions",
                "scope_applied": ScopeLevel.RESTRICTED,
                "reason": (
                    f"External authority overrides applied: "
                    f"{n_accepted} accepted, {n_restricted} restricted."
                ),
            })

    if data_completeness is not None:
        axes_available = data_completeness.get("axes_available", 6)
        axes_required = data_completeness.get("axes_required", 6)

        if axes_available < axes_required:
            current_scope = _most_restrictive_scope(
                current_scope, ScopeLevel.CONTEXT_ONLY,
            )
            scope_reasons.append({
                "check": "incomplete_data",
                "scope_applied": ScopeLevel.CONTEXT_ONLY,
                "reason": (
                    f"Only {axes_available}/{axes_required} axes available. "
                    f"Incomplete data restricts scope."
                ),
            })

        if axes_available == 0:
            current_scope = _most_restrictive_scope(
                current_scope, ScopeLevel.SUPPRESSED,
            )
            scope_reasons.append({
                "check": "no_data",
                "scope_applied": ScopeLevel.SUPPRESSED,
                "reason": "No axis data available. All output suppressed.",
            })

    permissions = dict(SCOPE_PERMISSIONS.get(current_scope, SCOPE_PERMISSIONS[ScopeLevel.BLOCKED]))

    return {
        "scope_level": current_scope,
        "permissions": permissions,
        "scope_reasons": scope_reasons,
        "n_reasons": len(scope_reasons),
        "honesty_note": (
            f"Permitted scope is {current_scope}. "
            f"{len(scope_reasons)} restriction(s) applied. "
            f"The system will not produce output beyond this scope."
        ),
    }


def enforce_scope(
    output: dict[str, Any],
    scope_result: dict[str, Any],
) -> dict[str, Any]:
    """Return a copy of output with non-permitted fields set to None.

    Adds a "permitted_scope" block with the scope level and a warning for
    each suppression. The copy is shallow, so the axis dicts inside
    output["axes"] are updated in place.

    Args:
        output: The country JSON output dict.
        scope_result: Output of determine_permitted_scope().
    """
    permissions = scope_result.get("permissions", {})
    scope_level = scope_result.get("scope_level", ScopeLevel.BLOCKED)
    enforced = dict(output)

    scope_warnings: list[str] = []

    if not permissions.get("ranking_permitted", False):
        if enforced.get("ranking_position") is not None:
            enforced["ranking_position"] = None
            scope_warnings.append(
                "Ranking position suppressed: not permitted at scope "
                f"level {scope_level}."
            )

    if not permissions.get("composite_permitted", False):
        if enforced.get("isi_composite") is not None:
            scope_warnings.append(
                "Composite score suppressed: not permitted at scope "
                f"level {scope_level}."
            )
            enforced["isi_composite"] = None
            enforced["isi_classification"] = None

    if not permissions.get("score_permitted", False):
        for ax in enforced.get("axes", []):
            if isinstance(ax, dict) and ax.get("score") is not None:
                ax["score"] = None
                ax["classification"] = None
        scope_warnings.append(
            "Individual axis scores suppressed: not permitted at scope "
            f"level {scope_level}."
        )

    enforced["permitted_scope"] = {
        "scope_level": scope_level,
        "permissions": permissions,
        "scope_warnings": scope_warnings,
        "n_scope_warnings": len(scope_warnings),
        "scope_reasons": scope_result.get("scope_reasons", []),
    }

    return enforced
