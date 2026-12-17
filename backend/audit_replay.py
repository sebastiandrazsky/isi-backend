"""Audit replay: rebuild the decision chain behind a country's result.

Answers "why does country X get this ranking?" by listing each decision
step (governance, enforcement, truth resolution, scope and so on) with its
inputs and output. It reads the materialized country JSON and does not
recompute anything, so the same input always gives the same audit.
Gaps are reported rather than skipped: a missing governance, enforcement
or truth-resolution layer makes the audit UNAUDITABLE, and any other
missing layer makes it PARTIAL.

Also builds counterfactuals: the smallest change that would unblock a
capability or restore a suppressed output.
"""

from __future__ import annotations

from typing import Any

from backend.epistemic_dependencies import (
    OutputType,
    VALID_OUTPUT_TYPES,
    get_output_dependencies,
    is_output_affected,
    compute_affected_outputs,
)
from backend.epistemic_fault_isolation import (
    ContainmentLevel,
    EpistemicFaultScope,
    fault_scope_to_dict,
)


class AuditStatus:
    """Classification of audit trail completeness."""
    COMPLETE = "COMPLETE"       # Full chain auditable
    PARTIAL = "PARTIAL"         # Some decisions missing context
    UNAUDITABLE = "UNAUDITABLE" # Critical decisions not traceable


VALID_AUDIT_STATUSES = frozenset({
    AuditStatus.COMPLETE,
    AuditStatus.PARTIAL,
    AuditStatus.UNAUDITABLE,
})


def replay_country_audit(
    country: str,
    country_json: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Construct a full audit trail for one country.

    Args:
        country: ISO-2 country code.
        country_json: The full materialized country JSON.

    Returns:
        Audit trail with decision chain, status, and gaps.
    """
    if country_json is None:
        return {
            "country": country,
            "audit_status": AuditStatus.UNAUDITABLE,
            "reason": "No materialized country JSON available.",
            "decision_chain": [],
            "gaps": ["country_json_missing"],
            "n_decision_steps": 0,
            "n_gaps": 1,
            "honesty_note": (
                f"Audit replay for {country}: 0 decision steps traced, "
                f"1 gaps detected. Audit status: {AuditStatus.UNAUDITABLE}. "
                f"UNAUDITABLE — critical decisions not traceable."
            ),
        }

    decision_chain: list[dict[str, Any]] = []
    gaps: list[str] = []

    governance = country_json.get("governance")
    if governance:
        decision_chain.append({
            "step": 1,
            "layer": "governance",
            "decision": "governance_tier_assignment",
            "input_summary": {
                "severity_total": governance.get("total_severity"),
                "n_producer_inverted": governance.get("n_producer_inverted_axes", 0),
            },
            "output": {
                "governance_tier": governance.get("governance_tier"),
                "ranking_eligible": governance.get("ranking_eligible"),
                "cross_country_comparable": governance.get("cross_country_comparable"),
            },
        })
    else:
        gaps.append("governance_missing")

    du = country_json.get("decision_usability")
    if du:
        decision_chain.append({
            "step": 2,
            "layer": "decision_usability",
            "decision": "usability_classification",
            "output": {
                "decision_usability_class": du.get("decision_usability_class"),
            },
        })
    else:
        gaps.append("decision_usability_missing")

    ev = country_json.get("external_validation")
    if ev:
        decision_chain.append({
            "step": 3,
            "layer": "external_validation",
            "decision": "alignment_assessment",
            "output": {
                "overall_alignment": ev.get("overall_alignment"),
                "n_benchmarks_assessed": ev.get("n_benchmarks_assessed", 0),
            },
        })
    else:
        gaps.append("external_validation_missing")

    ce = country_json.get("construct_enforcement")
    if ce:
        decision_chain.append({
            "step": 4,
            "layer": "construct_enforcement",
            "decision": "composite_producibility",
            "output": {
                "composite_producible": ce.get("composite_producible"),
                "n_valid": ce.get("n_valid"),
                "n_invalid": ce.get("n_invalid"),
            },
        })
    else:
        gaps.append("construct_enforcement_missing")

    fv = country_json.get("failure_visibility")
    if fv:
        decision_chain.append({
            "step": 5,
            "layer": "failure_visibility",
            "decision": "trust_level_assessment",
            "output": {
                "trust_level": fv.get("trust_level"),
            },
        })
    else:
        gaps.append("failure_visibility_missing")

    rc = country_json.get("reality_conflicts")
    if rc:
        decision_chain.append({
            "step": 6,
            "layer": "reality_conflicts",
            "decision": "conflict_detection",
            "output": {
                "n_conflicts": rc.get("n_conflicts", 0),
                "has_critical": rc.get("has_critical", False),
            },
        })
    else:
        gaps.append("reality_conflicts_missing")

    enforcement = country_json.get("enforcement_actions")
    if enforcement:
        decision_chain.append({
            "step": 7,
            "layer": "enforcement_matrix",
            "decision": "enforcement_application",
            "output": {
                "n_actions": enforcement.get("n_actions", 0),
                "export_blocked": enforcement.get("export_blocked", False),
                "enforced_tier": enforcement.get("enforced_governance_tier"),
                "enforced_ranking": enforcement.get("enforced_ranking_eligible"),
            },
        })
    else:
        gaps.append("enforcement_actions_missing")

    truth = country_json.get("truth_resolution")
    if truth:
        decision_chain.append({
            "step": 8,
            "layer": "truth_resolver",
            "decision": "authoritative_resolution",
            "output": {
                "truth_status": truth.get("truth_status"),
                "final_tier": truth.get("final_governance_tier"),
                "final_ranking": truth.get("final_ranking_eligible"),
                "n_conflicts": truth.get("n_conflicts", 0),
                "n_resolutions": truth.get("n_resolutions", 0),
            },
        })
    else:
        gaps.append("truth_resolution_missing")

    scope = country_json.get("permitted_scope")
    if scope:
        decision_chain.append({
            "step": 9,
            "layer": "permitted_scope",
            "decision": "output_scope_determination",
            "output": {
                "scope_level": scope.get("scope_level"),
                "ranking_permitted": scope.get("permissions", {}).get("ranking_permitted"),
                "n_scope_reasons": scope.get("n_scope_warnings", 0),
            },
        })
    else:
        gaps.append("permitted_scope_missing")

    critical_layers = {
        "governance_missing",
        "enforcement_actions_missing",
        "truth_resolution_missing",
    }
    if critical_layers & set(gaps):
        audit_status = AuditStatus.UNAUDITABLE
    elif gaps:
        audit_status = AuditStatus.PARTIAL
    else:
        audit_status = AuditStatus.COMPLETE

    return {
        "country": country,
        "audit_status": audit_status,
        "n_decision_steps": len(decision_chain),
        "n_gaps": len(gaps),
        "gaps": gaps,
        "decision_chain": decision_chain,
        "honesty_note": (
            f"Audit replay for {country}: {len(decision_chain)} decision steps "
            f"traced, {len(gaps)} gaps detected. "
            f"Audit status: {audit_status}. "
            f"{'COMPLETE — all decisions traceable.' if audit_status == AuditStatus.COMPLETE else ''}"
            f"{'PARTIAL — some decisions missing context.' if audit_status == AuditStatus.PARTIAL else ''}"
            f"{'UNAUDITABLE — critical decisions not traceable.' if audit_status == AuditStatus.UNAUDITABLE else ''}"
        ),
    }


def build_counterfactual_replay(
    country: str,
    country_json: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a counterfactual replay for a country.

    For each blocked capability (ranking, comparison, high confidence,
    publication, policy claims), find the binding constraint and the
    smallest change that would remove it.

    Args:
        country: ISO-2 country code.
        country_json: The full materialized country JSON.

    Returns:
        Counterfactual analysis with binding constraints and
        minimal changes needed for each capability.
    """
    if country_json is None:
        return {
            "country": country,
            "counterfactual_status": "UNANALYZABLE",
            "reason": "No materialized country JSON available.",
            "binding_constraints": [],
            "counterfactuals": [],
            "n_counterfactuals": 0,
            "honesty_note": (
                f"Counterfactual replay for {country}: "
                f"UNANALYZABLE — no data available."
            ),
        }

    binding_constraints: list[dict[str, Any]] = []
    counterfactuals: list[dict[str, Any]] = []

    governance = country_json.get("governance", {})
    ranking_eligible = governance.get("ranking_eligible", True)
    gov_tier = governance.get("governance_tier", "FULLY_COMPARABLE")

    if not ranking_eligible:
        constraint = {
            "capability": "ranking",
            "blocked_by": "governance",
            "current_value": ranking_eligible,
            "blocking_reason": f"Governance tier {gov_tier} prevents ranking.",
        }
        binding_constraints.append(constraint)

        if gov_tier == "NON_COMPARABLE":
            counterfactuals.append({
                "capability": "ranking",
                "minimal_change": (
                    "Reduce governance severity or resolve producer "
                    "inversions to move tier from NON_COMPARABLE to at "
                    "least PARTIALLY_COMPARABLE."
                ),
                "difficulty": "HIGH",
                "requires": ["governance_tier_upgrade"],
            })
        elif gov_tier == "LOW_CONFIDENCE":
            counterfactuals.append({
                "capability": "ranking",
                "minimal_change": (
                    "Improve axis confidence scores to move tier from "
                    "LOW_CONFIDENCE to PARTIALLY_COMPARABLE."
                ),
                "difficulty": "MODERATE",
                "requires": ["confidence_improvement"],
            })

    truth = country_json.get("truth_resolution", {})
    comparable = truth.get("final_cross_country_comparable", True)

    if not comparable:
        constraint = {
            "capability": "comparison",
            "blocked_by": "truth_resolution",
            "current_value": comparable,
            "blocking_reason": "Truth resolution disabled cross-country comparison.",
        }
        binding_constraints.append(constraint)

        n_conflicts = truth.get("n_conflicts", 0)
        counterfactuals.append({
            "capability": "comparison",
            "minimal_change": (
                f"Resolve {n_conflicts} truth conflict(s) that prevent "
                f"cross-country comparison."
            ),
            "difficulty": "HIGH" if n_conflicts > 2 else "MODERATE",
            "requires": ["conflict_resolution"],
        })

    confidence = country_json.get("confidence", 1.0)
    if isinstance(confidence, (int, float)) and confidence < 0.5:
        constraint = {
            "capability": "high_confidence",
            "blocked_by": "data_quality",
            "current_value": confidence,
            "blocking_reason": f"Confidence {confidence} below 0.5 threshold.",
        }
        binding_constraints.append(constraint)

        counterfactuals.append({
            "capability": "high_confidence",
            "minimal_change": (
                f"Improve data quality to raise confidence from "
                f"{confidence} to at least 0.5."
            ),
            "difficulty": "MODERATE",
            "requires": ["data_quality_improvement"],
        })

    pub = country_json.get("publishability", {})
    pub_status = pub.get("publishability_status", "PUBLISHABLE")
    if pub_status in ("NOT_PUBLISHABLE", "RESTRICTED"):
        blockers = pub.get("blockers", [])
        constraint = {
            "capability": "publication",
            "blocked_by": "publishability",
            "current_value": pub_status,
            "blocking_reason": f"Publishability: {pub_status}. Blockers: {blockers}",
        }
        binding_constraints.append(constraint)

        counterfactuals.append({
            "capability": "publication",
            "minimal_change": (
                f"Address {len(blockers)} blocker(s): {blockers}. "
                f"Each blocker must be individually resolved."
            ),
            "difficulty": "HIGH",
            "requires": ["blocker_resolution"],
        })

    truth_status = truth.get("truth_status", "VALID")
    if truth_status != "VALID":
        constraint = {
            "capability": "policy_claim",
            "blocked_by": "truth_status",
            "current_value": truth_status,
            "blocking_reason": (
                f"Truth status {truth_status} prevents policy claims. "
                f"Only VALID truth status permits policy claims."
            ),
        }
        binding_constraints.append(constraint)

        counterfactuals.append({
            "capability": "policy_claim",
            "minimal_change": (
                f"Resolve all truth conflicts to achieve VALID truth status "
                f"(currently {truth_status})."
            ),
            "difficulty": "HIGH",
            "requires": ["truth_status_upgrade"],
        })

    return {
        "country": country,
        "counterfactual_status": "COMPLETE",
        "n_binding_constraints": len(binding_constraints),
        "n_counterfactuals": len(counterfactuals),
        "binding_constraints": binding_constraints,
        "counterfactuals": counterfactuals,
        "currently_blocked_capabilities": [
            c["capability"] for c in binding_constraints
        ],
        "honesty_note": (
            f"Counterfactual replay for {country}: {len(binding_constraints)} "
            f"binding constraint(s), {len(counterfactuals)} counterfactual(s). "
            f"Blocked capabilities: "
            f"{[c['capability'] for c in binding_constraints] or 'none'}. "
            f"This analysis shows the MINIMUM changes needed to enable "
            f"each blocked capability."
        ),
    }


def counterfactual_fault_resolution(
    country: str,
    fault_scope: EpistemicFaultScope | None = None,
) -> dict[str, Any]:
    """Find the smallest fault-scope change that restores each suppressed output.

    Each resolution names the blocking constraint (remove_constraint), the
    condition for restoring the output (restore_if) and the minimal fix
    (smallest_fix).

    Args:
        country: ISO-2 country code.
        fault_scope: The computed epistemic fault scope.

    Returns:
        Counterfactual fault resolution with per-output restoration paths.
    """
    if fault_scope is None:
        return {
            "country": country,
            "resolution_status": "NO_FAULTS",
            "resolutions": [],
            "n_resolutions": 0,
            "n_restorable": 0,
            "honesty_note": (
                f"Counterfactual fault resolution for {country}: "
                f"No fault scope provided — no outputs suppressed."
            ),
        }

    if not fault_scope.affected_outputs:
        return {
            "country": country,
            "resolution_status": "ALL_CLEAR",
            "fault_scope_level": fault_scope.containment_level,
            "resolutions": [],
            "n_resolutions": 0,
            "n_restorable": 0,
            "honesty_note": (
                f"Counterfactual fault resolution for {country}: "
                f"No affected outputs — all outputs are valid."
            ),
        }

    resolutions: list[dict[str, Any]] = []
    n_restorable = 0

    for output in sorted(fault_scope.affected_outputs):
        # Per-axis outputs are named like "axis_insight_3" or "axis_score_5".
        try:
            if output.startswith("axis_insight_") or output.startswith("axis_score_"):
                parts = output.rsplit("_", 1)
                base_type = parts[0].rsplit("_", 1)[0]  # e.g., "axis_insight"
                ax_id = int(parts[1])
                dependencies = frozenset({ax_id})
            else:
                dependencies = get_output_dependencies(output)
        except (ValueError, IndexError):
            dependencies = frozenset()

        blocking_axes = fault_scope.affected_axes & dependencies

        if not blocking_axes:
            # No blocking axis, so most likely GLOBAL escalation.
            resolution = {
                "output": output,
                "remove_constraint": f"De-escalate from {fault_scope.containment_level} containment.",
                "restore_if": (
                    f"Reduce fault scope below GLOBAL. "
                    f"Currently {len(fault_scope.affected_axes)} axes affected."
                ),
                "smallest_fix": (
                    f"Resolve failures in at least "
                    f"{max(0, len(fault_scope.affected_axes) - 3)} axes to "
                    f"prevent GLOBAL escalation."
                ),
                "difficulty": "HIGH",
                "blocking_axes": [],
            }
        elif len(blocking_axes) == 1:
            ax = next(iter(blocking_axes))
            resolution = {
                "output": output,
                "remove_constraint": f"Resolve failure in axis {ax}.",
                "restore_if": f"Axis {ax} returns to valid state.",
                "smallest_fix": f"Fix axis {ax} data or authority conflict on axis {ax}.",
                "difficulty": "LOW",
                "blocking_axes": sorted(blocking_axes),
            }
            n_restorable += 1
        else:
            resolution = {
                "output": output,
                "remove_constraint": f"Resolve failures in axes {sorted(blocking_axes)}.",
                "restore_if": (
                    f"All {len(blocking_axes)} blocking axes return to valid state."
                ),
                "smallest_fix": (
                    f"Fix {len(blocking_axes)} axes: {sorted(blocking_axes)}. "
                    f"Each axis must be independently resolved."
                ),
                "difficulty": "MODERATE" if len(blocking_axes) <= 2 else "HIGH",
                "blocking_axes": sorted(blocking_axes),
            }
            n_restorable += 1

        resolutions.append(resolution)

    # COMPOSITE follows a failed-weight threshold, not just axis validity.
    if fault_scope.composite_action == "SUPPRESS":
        composite_resolution = {
            "output": OutputType.COMPOSITE,
            "remove_constraint": (
                f"Reduce failed axis weight below 50% threshold. "
                f"Currently {len(fault_scope.affected_axes)} axes failed."
            ),
            "restore_if": (
                f"Failed axes represent ≤50% of composite weight."
            ),
            "smallest_fix": (
                f"Resolve failures in enough axes to bring failed weight "
                f"below 50%. Currently {len(fault_scope.affected_axes)} of 6 axes failed."
            ),
            "difficulty": "HIGH",
            "blocking_axes": sorted(fault_scope.affected_axes),
            "note": "COMPOSITE requires special threshold — not just axis validity.",
        }
        resolutions = [
            r for r in resolutions
            if r["output"] != OutputType.COMPOSITE
        ]
        resolutions.append(composite_resolution)

    return {
        "country": country,
        "resolution_status": "ANALYZED",
        "fault_scope_level": fault_scope.containment_level,
        "n_affected_outputs": len(fault_scope.affected_outputs),
        "n_unaffected_outputs": len(fault_scope.unaffected_outputs),
        "n_resolutions": len(resolutions),
        "n_restorable": n_restorable,
        "resolutions": resolutions,
        "affected_axes": sorted(fault_scope.affected_axes),
        "honesty_note": (
            f"Counterfactual fault resolution for {country}: "
            f"{len(resolutions)} resolution(s) identified, "
            f"{n_restorable} output(s) restorable with targeted fixes. "
            f"Fault scope: {fault_scope.containment_level}, "
            f"{len(fault_scope.affected_axes)} axes affected. "
            f"This analysis shows the SMALLEST changes needed to restore "
            f"each suppressed output."
        ),
    }
