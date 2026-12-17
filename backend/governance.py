"""Governance rules for ISI results: axis confidence, country comparability
tiers, ranking and composite eligibility, and the export truthfulness contract.

A score can be computed correctly and still not be fit to compare across
countries. This module never changes scores; it decides how they may be
interpreted, ranked and exported. Evidence and falsifiability criteria for
each threshold are in backend/calibration.py.
"""

from __future__ import annotations

from typing import Any

from backend.constants import ROUND_PRECISION


# Each tier changes behavior: ranking, composite suppression and export
# framing. _determine_governance_tier has the exact rules; their ordering
# is HEURISTIC and not empirically validated.
#
# FULLY_COMPARABLE: all 6 axes, no producer inversions, primary logistics
#   data, TIER_1 severity. Ranked and compared across countries.
# PARTIALLY_COMPARABLE: 4 or 5 axes, one inversion, missing or proxy
#   logistics, or TIER_2 severity. Ranked if eligible; comparisons need
#   a caveat.
# LOW_CONFIDENCE: 2+ inversions, TIER_3 severity or weak axis confidence.
#   Composite computed but not ranked.
# NON_COMPARABLE: fewer than 4 axes, 3+ inversions or TIER_4 severity.
#   Composite suppressed and excluded from rankings.

GOVERNANCE_TIERS = (
    "FULLY_COMPARABLE",
    "PARTIALLY_COMPARABLE",
    "LOW_CONFIDENCE",
    "NON_COMPARABLE",
)

# Confidence is separate from data_quality_flags: flags record what went
# wrong, confidence says how far the axis result can be trusted.
#
# HIGH:     full source scope, dual channel, no proxy, no gaps.
# MODERATE: minor limits (HS6 granularity, partial year).
# LOW:      major limits (single channel, CPIS absent, proxy data).
# MINIMAL:  structurally unsuitable (producer inversion, zero suppliers).

CONFIDENCE_LEVELS = ("HIGH", "MODERATE", "LOW", "MINIMAL")

# Starting confidence per axis before penalties, mirrored from AXIS_REGISTRY.
# Calibration class SEMI_EMPIRICAL: based on source coverage, but the
# magnitudes are judgment calls.
AXIS_CONFIDENCE_BASELINES: dict[int, float] = {
    1: 0.75,  # Financial: BIS+CPIS dual-channel, ~30 reporting countries
    2: 0.80,  # Energy: Comtrade, good coverage
    3: 0.80,  # Technology: Comtrade, good coverage (HS6 risk)
    4: 0.55,  # Defense: SIPRI TIV, lumpy, major weapons only
    5: 0.75,  # Critical inputs: Comtrade, good coverage
    6: 0.60,  # Logistics: mixed sources, partial coverage
}

# Subtracted from the baseline for each flag present.
# Calibration class: mostly HEURISTIC.
CONFIDENCE_PENALTIES: dict[str, float] = {
    "SINGLE_CHANNEL_A": 0.20,
    "SINGLE_CHANNEL_B": 0.20,
    "CPIS_NON_PARTICIPANT": 0.25,
    "REDUCED_PRODUCT_GRANULARITY": 0.10,
    "TEMPORAL_MISMATCH": 0.15,
    "PRODUCER_INVERSION": 0.30,
    "SANCTIONS_DISTORTION": 0.50,
    "ZERO_BILATERAL_SUPPLIERS": 0.25,
    "INVALID_AXIS": 1.00,  # Axis absent → confidence = 0
}

# Lower bound of confidence_score for each level, checked in order.
# Calibration class: HEURISTIC, not calibrated against external
# reliability measures.
CONFIDENCE_THRESHOLDS: list[tuple[float, str]] = [
    (0.65, "HIGH"),
    (0.45, "MODERATE"),
    (0.25, "LOW"),
    # Everything < 0.25 → MINIMAL
]


# Countries whose ISI reading is inverted on some axes. For a major
# exporter, import concentration reflects the absence of import
# dependency, not strategic vulnerability. Calibration class
# SEMI_EMPIRICAL, based on trade position data.

PRODUCER_INVERSION_REGISTRY: dict[str, dict[str, Any]] = {
    "US": {
        "inverted_axes": [2, 4, 5],
        "rationale": "Major exporter in energy (shale), defense (arms), critical inputs (rare earths limited, but net exporter in many minerals)",
        "structural_class": "PRODUCER",
    },
    "NO": {
        "inverted_axes": [2],
        "rationale": "Major petroleum/gas exporter; energy import concentration structurally misleading",
        "structural_class": "BALANCED",
    },
    "AU": {
        "inverted_axes": [2, 5],
        "rationale": "Major exporter of coal, LNG, iron ore, lithium, rare earths",
        "structural_class": "PRODUCER",
    },
    "FR": {
        "inverted_axes": [4],
        "rationale": "Top-5 global arms exporter; defense import concentration reflects procurement choice, not dependency",
        "structural_class": "BALANCED",
    },
    "DE": {
        "inverted_axes": [4],
        "rationale": "Top-5 global arms exporter",
        "structural_class": "BALANCED",
    },
    "CN": {
        "inverted_axes": [4, 5],
        "rationale": "Dominant exporter of rare earths, processed critical minerals; major defense exporter; CPIS non-participant",
        "structural_class": "PRODUCER",
    },
    "SA": {
        "inverted_axes": [2],
        "rationale": "Largest petroleum exporter globally; energy import concentration is meaningless",
        "structural_class": "PRODUCER",
    },
    "RU": {
        "inverted_axes": [2, 4, 5],
        "rationale": "Major energy/defense/minerals exporter AND sanctions-distorted",
        "structural_class": "PRODUCER",
    },
}


# Axis 6 has the weakest coverage globally. Missing or proxy logistics data
# must lower comparability: two countries are not measured the same way if
# only one of them has logistics data.

LOGISTICS_AXIS_ID: int = 6

LOGISTICS_ABSENT_MAX_TIER = "PARTIALLY_COMPARABLE"

# Applied to any axis that uses proxy data, not only logistics.
LOGISTICS_PROXY_CONFIDENCE_CAP: float = 0.40


# Composite and ranking eligibility thresholds. The axis-count and
# inversion limits are design choices (STRUCTURAL_NORMATIVE); the two
# confidence limits are HEURISTIC.

MIN_AXES_FOR_COMPOSITE: int = 4

MIN_AXES_FOR_RANKING: int = 5

MIN_MEAN_CONFIDENCE_FOR_RANKING: float = 0.45

# More LOW/MINIMAL axes than this drops a country to LOW_CONFIDENCE.
MAX_LOW_CONFIDENCE_AXES_FOR_RANKING: int = 2

# This many inverted axes or more drops a country to LOW_CONFIDENCE or
# below and blocks cross-country comparison.
MAX_INVERTED_AXES_FOR_COMPARABLE: int = 2


def assess_axis_confidence(
    axis_id: int,
    data_quality_flags: list[str],
    is_proxy: bool = False,
    has_data: bool = True,
) -> dict[str, Any]:
    """Assess confidence for a single axis result.

    Separate from flag-based severity: this measures how far the axis
    result can be trusted for comparison and interpretation.

    Args:
        axis_id: Axis identifier (1-6).
        data_quality_flags: Flags from AxisResult.to_dict().
        is_proxy: Whether this axis uses proxy data.
        has_data: Whether the axis has any data at all.

    Returns:
        Dict with:
            axis_id: int
            confidence_score: float [0.0, 1.0]
            confidence_level: str (HIGH/MODERATE/LOW/MINIMAL)
            penalties_applied: list of {flag, penalty}
            baseline: float
            is_proxy: bool
            interpretation_constraints: list[str]
    """
    if not has_data:
        return {
            "axis_id": axis_id,
            "confidence_score": 0.0,
            "confidence_level": "MINIMAL",
            "penalties_applied": [{"flag": "NO_DATA", "penalty": 1.0}],
            "baseline": AXIS_CONFIDENCE_BASELINES.get(axis_id, 0.5),
            "is_proxy": is_proxy,
            "interpretation_constraints": [
                "Axis has no data — excluded from all comparative analysis"
            ],
        }

    baseline = AXIS_CONFIDENCE_BASELINES.get(axis_id, 0.5)
    score = baseline
    penalties: list[dict[str, Any]] = []
    constraints: list[str] = []

    for flag in data_quality_flags:
        penalty = CONFIDENCE_PENALTIES.get(flag, 0.0)
        if penalty > 0:
            penalties.append({"flag": flag, "penalty": penalty})
            score -= penalty

    if is_proxy:
        if score > LOGISTICS_PROXY_CONFIDENCE_CAP:
            old = score
            score = LOGISTICS_PROXY_CONFIDENCE_CAP
            penalties.append({
                "flag": "PROXY_DATA",
                "penalty": round(old - score, ROUND_PRECISION),
            })
        constraints.append(
            "Uses proxy data — not directly comparable to axes with primary data"
        )

    if axis_id == LOGISTICS_AXIS_ID:
        constraints.append(
            "Logistics axis has structurally lower coverage than trade-based axes. "
            "Maritime data is most complete; rail and air cargo are partial."
        )

    if "PRODUCER_INVERSION" in data_quality_flags:
        constraints.append(
            "Country is a major exporter on this axis. Import concentration "
            "does NOT measure strategic vulnerability — it measures absence "
            "of import dependency, a fundamentally different construct."
        )

    if "CPIS_NON_PARTICIPANT" in data_quality_flags:
        constraints.append(
            "Country is not an IMF CPIS participant. Portfolio investment "
            "concentration is unavailable — financial axis measures only "
            "banking claims (BIS LBS), not full financial exposure."
        )

    if "ZERO_BILATERAL_SUPPLIERS" in data_quality_flags:
        constraints.append(
            "Zero bilateral suppliers recorded. Score of 0.0 means "
            "'no measured imports', not 'low concentration'. "
            "Semantically distinct from a low but positive score."
        )

    score = max(0.0, score)
    score = round(score, ROUND_PRECISION)

    level = "MINIMAL"
    for threshold, lev in CONFIDENCE_THRESHOLDS:
        if score >= threshold:
            level = lev
            break

    return {
        "axis_id": axis_id,
        "confidence_score": score,
        "confidence_level": level,
        "penalties_applied": penalties,
        "baseline": baseline,
        "is_proxy": is_proxy,
        "interpretation_constraints": constraints,
    }


def assess_country_governance(
    country: str,
    axis_results: list[dict[str, Any]],
    severity_total: float,
    strict_comparability_tier: str,
) -> dict[str, Any]:
    """Classify a country's governance tier and its ranking, comparison and
    composite eligibility.

    Works on already computed axis results and severity; scores are not
    recomputed.

    Args:
        country: ISO-2 code.
        axis_results: List of axis to_dict() outputs.
        severity_total: Total severity from compute_country_severity().
        strict_comparability_tier: From assign_comparability_tier().

    Returns:
        Governance assessment dict.
    """
    axis_confidences: list[dict[str, Any]] = []
    for ad in axis_results:
        flags = ad.get("data_quality_flags", [])
        is_proxy = ad.get("is_proxy", False)
        has_data = ad.get("validity") != "INVALID"
        ac = assess_axis_confidence(
            axis_id=ad["axis_id"],
            data_quality_flags=flags,
            is_proxy=is_proxy,
            has_data=has_data,
        )
        axis_confidences.append(ac)

    included_confidences = [
        ac for ac in axis_confidences if ac["confidence_level"] != "MINIMAL"
        or ac["confidence_score"] > 0
    ]
    n_axes_with_data = sum(
        1 for ad in axis_results if ad.get("validity") != "INVALID"
    )
    confidence_scores = [ac["confidence_score"] for ac in axis_confidences]
    mean_confidence = (
        sum(confidence_scores) / len(confidence_scores)
        if confidence_scores else 0.0
    )
    n_low_minimal = sum(
        1 for ac in axis_confidences
        if ac["confidence_level"] in ("LOW", "MINIMAL")
    )
    n_high = sum(
        1 for ac in axis_confidences
        if ac["confidence_level"] == "HIGH"
    )

    producer_info = PRODUCER_INVERSION_REGISTRY.get(country, None)
    n_inverted = 0
    inverted_axes: list[int] = []
    if producer_info:
        n_inverted = len(producer_info["inverted_axes"])
        inverted_axes = producer_info["inverted_axes"]

    logistics_present = False
    logistics_proxy = False
    for ad in axis_results:
        if ad["axis_id"] == LOGISTICS_AXIS_ID:
            if ad.get("validity") != "INVALID":
                logistics_present = True
                if ad.get("is_proxy", False):
                    logistics_proxy = True
            break

    governance_tier = _determine_governance_tier(
        n_axes=n_axes_with_data,
        n_inverted=n_inverted,
        n_low_minimal=n_low_minimal,
        mean_confidence=mean_confidence,
        severity_total=severity_total,
        strict_tier=strict_comparability_tier,
        logistics_present=logistics_present,
        logistics_proxy=logistics_proxy,
    )

    ranking_eligible = _is_ranking_eligible(
        governance_tier=governance_tier,
        n_axes=n_axes_with_data,
        mean_confidence=mean_confidence,
        n_low_minimal=n_low_minimal,
    )

    cross_country_comparable = _is_cross_country_comparable(
        governance_tier=governance_tier,
        n_inverted=n_inverted,
    )

    composite_defensible = _is_composite_defensible(
        governance_tier=governance_tier,
        n_axes=n_axes_with_data,
        mean_confidence=mean_confidence,
    )

    limitations: list[str] = []

    if strict_comparability_tier == "TIER_4":
        limitations.append(
            f"Severity tier TIER_4 (total={severity_total:.2f}). "
            f"Structural distortions render ISI output non-comparable."
        )
    elif strict_comparability_tier == "TIER_3":
        limitations.append(
            f"Severity tier TIER_3 (total={severity_total:.2f}). "
            f"Significant data quality issues reduce confidence."
        )

    if n_inverted > 0:
        limitations.append(
            f"Producer-inverted on {n_inverted} axis(es) {inverted_axes}. "
            f"ISI import-concentration construct is structurally inapplicable "
            f"on these axes."
        )
    if not logistics_present:
        limitations.append(
            "Logistics axis (Axis 6) absent. Country cannot be compared to "
            "countries with full logistics coverage without explicit caveat."
        )
    elif logistics_proxy:
        limitations.append(
            "Logistics axis uses proxy data. Comparability with countries "
            "using primary logistics data is limited."
        )
    if n_low_minimal > MAX_LOW_CONFIDENCE_AXES_FOR_RANKING:
        limitations.append(
            f"{n_low_minimal} axes have LOW or MINIMAL confidence. "
            f"Composite is structurally fragile."
        )
    if n_axes_with_data < MIN_AXES_FOR_COMPOSITE:
        limitations.append(
            f"Only {n_axes_with_data} axes with data (minimum {MIN_AXES_FOR_COMPOSITE}). "
            f"Composite not computable."
        )

    interpretation = _build_governance_interpretation(
        governance_tier=governance_tier,
        ranking_eligible=ranking_eligible,
        cross_country_comparable=cross_country_comparable,
        composite_defensible=composite_defensible,
        limitations=limitations,
        country=country,
    )

    return {
        "country": country,
        "governance_tier": governance_tier,
        "ranking_eligible": ranking_eligible,
        "cross_country_comparable": cross_country_comparable,
        "composite_defensible": composite_defensible,
        "n_axes_with_data": n_axes_with_data,
        "mean_axis_confidence": round(mean_confidence, ROUND_PRECISION),
        "n_low_confidence_axes": n_low_minimal,
        "n_high_confidence_axes": n_high,
        "n_producer_inverted_axes": n_inverted,
        "producer_inverted_axes": inverted_axes,
        "logistics_present": logistics_present,
        "logistics_proxy": logistics_proxy,
        "axis_confidences": axis_confidences,
        "structural_limitations": limitations,
        "governance_interpretation": interpretation,
        "calibration_note": (
            "This governance assessment is based on structured expert "
            "judgment. Thresholds are documented with calibration classes "
            "(EMPIRICAL/SEMI_EMPIRICAL/HEURISTIC/STRUCTURAL_NORMATIVE) "
            "in backend/calibration.py. See that module for evidence "
            "basis and falsifiability criteria for every threshold."
        ),
    }


def _determine_governance_tier(
    *,
    n_axes: int,
    n_inverted: int,
    n_low_minimal: int,
    mean_confidence: float,
    severity_total: float,
    strict_tier: str,
    logistics_present: bool,
    logistics_proxy: bool,
) -> str:
    """Return the governance tier. Rules are checked in order and the
    first match wins, so later rules only cap countries that passed the
    earlier ones.
    """
    if strict_tier == "TIER_4":
        return "NON_COMPARABLE"

    if n_axes < MIN_AXES_FOR_COMPOSITE:
        return "NON_COMPARABLE"

    if n_inverted >= 3:
        return "NON_COMPARABLE"

    if n_inverted >= MAX_INVERTED_AXES_FOR_COMPARABLE and not logistics_present:
        return "LOW_CONFIDENCE"

    if n_inverted >= MAX_INVERTED_AXES_FOR_COMPARABLE:
        return "LOW_CONFIDENCE"

    if strict_tier == "TIER_3":
        return "LOW_CONFIDENCE"

    if mean_confidence < MIN_MEAN_CONFIDENCE_FOR_RANKING:
        return "LOW_CONFIDENCE"

    if n_low_minimal > MAX_LOW_CONFIDENCE_AXES_FOR_RANKING:
        return "LOW_CONFIDENCE"

    if not logistics_present:
        return "PARTIALLY_COMPARABLE"

    if logistics_proxy:
        return "PARTIALLY_COMPARABLE"

    if n_inverted == 1:
        return "PARTIALLY_COMPARABLE"

    if n_axes < 6:
        return "PARTIALLY_COMPARABLE"

    if strict_tier == "TIER_2":
        return "PARTIALLY_COMPARABLE"

    return "FULLY_COMPARABLE"


def _is_ranking_eligible(
    *,
    governance_tier: str,
    n_axes: int,
    mean_confidence: float,
    n_low_minimal: int,
) -> bool:
    """Return True if the country may appear in cross-country rankings."""
    if governance_tier in ("NON_COMPARABLE", "LOW_CONFIDENCE"):
        return False

    if n_axes < MIN_AXES_FOR_RANKING:
        return False

    if mean_confidence < MIN_MEAN_CONFIDENCE_FOR_RANKING:
        return False

    if n_low_minimal > MAX_LOW_CONFIDENCE_AXES_FOR_RANKING:
        return False

    return True


def _is_cross_country_comparable(
    *,
    governance_tier: str,
    n_inverted: int,
) -> bool:
    """Return True if the country's ISI can be compared with other countries.

    For a producer with 2+ inverted axes, the index measures a different
    construct than it does for importers.
    """
    if governance_tier == "NON_COMPARABLE":
        return False

    if governance_tier == "LOW_CONFIDENCE":
        return False

    if n_inverted >= MAX_INVERTED_AXES_FOR_COMPARABLE:
        return False

    return True


def _is_composite_defensible(
    *,
    governance_tier: str,
    n_axes: int,
    mean_confidence: float,
) -> bool:
    """Return True if the composite is sound enough for publication or
    policy use. A composite can be computable without being defensible.
    """
    if governance_tier == "NON_COMPARABLE":
        return False

    if n_axes < MIN_AXES_FOR_COMPOSITE:
        return False

    if mean_confidence < 0.30:
        return False

    return True


def _build_governance_interpretation(
    *,
    governance_tier: str,
    ranking_eligible: bool,
    cross_country_comparable: bool,
    composite_defensible: bool,
    limitations: list[str],
    country: str,
) -> str:
    """Build the human-readable governance text that must accompany every
    exported country result.
    """
    parts: list[str] = []

    tier_descriptions = {
        "FULLY_COMPARABLE": (
            f"{country}: FULLY COMPARABLE — all structural requirements met. "
            f"ISI composite and axis scores are suitable for cross-country "
            f"comparison and ranking within the measured construct."
        ),
        "PARTIALLY_COMPARABLE": (
            f"{country}: PARTIALLY COMPARABLE — comparison is valid but requires "
            f"awareness of structural limitations. Some axes may have reduced "
            f"reliability or coverage gaps. Rank comparisons should note caveats."
        ),
        "LOW_CONFIDENCE": (
            f"{country}: LOW CONFIDENCE — ISI composite is computable but not "
            f"defensible for cross-country ranking. Significant structural "
            f"limitations affect interpretation. Use for directional insight "
            f"only, not for definitive comparative claims."
        ),
        "NON_COMPARABLE": (
            f"{country}: NON-COMPARABLE — ISI output is either not computable "
            f"or too structurally compromised for any comparative purpose. "
            f"Do NOT include in rankings, league tables, or cross-country "
            f"comparisons."
        ),
    }

    parts.append(tier_descriptions.get(governance_tier, f"{country}: UNKNOWN TIER"))

    if not ranking_eligible:
        parts.append("RANKING EXCLUDED: not eligible for ranked comparisons.")

    if not cross_country_comparable:
        parts.append(
            "CROSS-COUNTRY COMPARISON SUPPRESSED: structural class mismatch "
            "or insufficient reliability prevents meaningful comparison."
        )

    if not composite_defensible:
        parts.append(
            "COMPOSITE NOT DEFENSIBLE: score is arithmetically valid but "
            "methodologically insufficient for publication or policy use."
        )

    for lim in limitations:
        parts.append(f"LIMITATION: {lim}")

    return " | ".join(parts)


# Fields every exported result's governance block must contain. gate_export
# refuses to export a result that breaks the contract.

TRUTHFULNESS_REQUIRED_FIELDS: frozenset[str] = frozenset({
    "governance_tier",
    "ranking_eligible",
    "cross_country_comparable",
    "composite_defensible",
    "axis_confidences",
    "structural_limitations",
    "governance_interpretation",
    "n_producer_inverted_axes",
    "logistics_present",
    "mean_axis_confidence",
})


def enforce_truthfulness_contract(
    country_result: dict[str, Any],
) -> list[str]:
    """Check a country result against the truthfulness contract.

    Returns a list of violations; empty means the contract holds. Call this
    before any export or materialization.
    """
    violations: list[str] = []
    country = country_result.get("country", "UNKNOWN")

    governance = country_result.get("governance", {})
    if not governance:
        violations.append(
            f"{country}: missing 'governance' block — "
            f"result cannot be exported without governance metadata"
        )
        return violations  # Can't check further

    missing = TRUTHFULNESS_REQUIRED_FIELDS - set(governance.keys())
    if missing:
        violations.append(
            f"{country}: governance block missing required fields: "
            f"{sorted(missing)}"
        )

    tier = governance.get("governance_tier")
    if tier == "NON_COMPARABLE":
        if country_result.get("rank") is not None:
            violations.append(
                f"{country}: NON_COMPARABLE but rank is not NULL"
            )
        if country_result.get("composite_adjusted") is not None:
            violations.append(
                f"{country}: NON_COMPARABLE but composite_adjusted is not NULL"
            )

    if tier == "LOW_CONFIDENCE":
        if governance.get("ranking_eligible", False):
            violations.append(
                f"{country}: LOW_CONFIDENCE but ranking_eligible is True"
            )

    axis_confs = governance.get("axis_confidences", [])
    if len(axis_confs) < 1:
        violations.append(
            f"{country}: no axis confidence assessments present"
        )

    if tier != "FULLY_COMPARABLE":
        lims = governance.get("structural_limitations", [])
        if not lims:
            violations.append(
                f"{country}: governance_tier={tier} but no "
                f"structural_limitations documented"
            )

    return violations


def assess_all_countries(
    country_composite_dicts: dict[str, dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Run governance assessment for all countries in a result set.

    Args:
        country_composite_dicts: Dict of country_code → composite.to_dict() output.

    Returns:
        Dict of country_code → governance assessment.
    """
    results: dict[str, dict[str, Any]] = {}

    for country, cd in country_composite_dicts.items():
        axis_dicts = cd.get("axes", [])
        severity_total = cd.get("severity_analysis", {}).get("total_severity", 0.0)
        strict_tier = cd.get("strict_comparability_tier", "TIER_4")

        gov = assess_country_governance(
            country=country,
            axis_results=axis_dicts,
            severity_total=severity_total,
            strict_comparability_tier=strict_tier,
        )
        results[country] = gov

    return results


def gate_export(
    country_result: dict[str, Any],
    governance: dict[str, Any],
) -> dict[str, Any]:
    """Attach governance to a country result and apply its consequences.

    Clears rank for ranking-ineligible countries, clears composite_adjusted
    when the composite is not defensible, sets ranking_partition for
    NON_COMPARABLE and LOW_CONFIDENCE, then checks the truthfulness contract.

    Mutates and returns country_result. Raises ValueError if the contract
    is violated.
    """
    country_result["governance"] = governance

    tier = governance["governance_tier"]

    if not governance["ranking_eligible"]:
        country_result["rank"] = None
        country_result["exclude_from_rankings"] = True

    if not governance["composite_defensible"]:
        country_result["composite_adjusted"] = None

    if tier == "NON_COMPARABLE":
        country_result["composite_adjusted"] = None
        country_result["rank"] = None
        country_result["exclude_from_rankings"] = True
        country_result["ranking_partition"] = "NON_COMPARABLE"

    if tier == "LOW_CONFIDENCE":
        country_result["ranking_partition"] = "LIMITED"

    violations = enforce_truthfulness_contract(country_result)
    if violations:
        raise ValueError(
            f"Truthfulness contract violation for "
            f"{governance.get('country', 'UNKNOWN')}: "
            + "; ".join(violations)
        )

    return country_result
