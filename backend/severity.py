"""Weighted degradation severity model for ISI v1.1+.

Quantifies how far each data quality issue reduces the interpretability and
comparability of an axis or composite score. Scores, formulas and the HHI
construct are not modified here.
"""

from __future__ import annotations

import math
from typing import Any

from backend.constants import ROUND_PRECISION


# Each weight in [0.0, 1.0] is the fractional loss of interpretive
# reliability caused by the corresponding data quality issue.
#
#   HS6_GRANULARITY (0.2):
#       HS6 vs CN8 collapses ~7 semiconductor subcategories to ~3. HHI uses
#       the same partner set; only Channel B category weights change. For
#       EU-27, the CN8 to HS6 mapping moves most scores by less than 5%.
#
#   TEMPORAL_MISMATCH (0.3):
#       Mixing partners from different years breaks point-in-time bilateral
#       structure. PRO-003 classes this as DEGRADED, not INVALID.
#
#   SINGLE_CHANNEL_A (0.4):
#       Losing Channel B removes one dimension of bilateral structure
#       (portfolio debt for financial, category weights for technology).
#       The construct is narrowed but not destroyed.
#
#   SOURCE_HETEROGENEITY (0.4):
#       The composite merges axes from sources with different partner
#       universes, coverage and classification (BIS, Comtrade, SIPRI).
#       Weighted the same as channel loss.
#
#   CPIS_NON_PARTICIPANT (0.5):
#       Without IMF CPIS, Axis 1 measures only banking claims (BIS LBS).
#       Higher than generic channel loss because the missing channel,
#       portfolio debt, is economically significant.
#
#   ZERO_BILATERAL_SUPPLIERS (0.6):
#       Zero imports give HHI = 0.0 (D-5 semantic). The score then measures
#       absence of bilateral dependency, not low concentration.
#
#   PRODUCER_INVERSION (0.7):
#       The country is a major global exporter of the measured commodity, so
#       import concentration is mechanically low or undefined and does not
#       capture its strategic position on this axis.
#
#   SANCTIONS_DISTORTION (1.0):
#       An active sanctions regime during the measurement window means the
#       data reflects crisis-distorted trade, not steady-state bilateral
#       structure. Not comparable to any non-sanctioned country.
#
# A new flag needs a weight here and an entry in _FLAG_TO_SEVERITY_KEY;
# flags missing from that mapping are ignored.

SEVERITY_WEIGHTS: dict[str, float] = {
    "HS6_GRANULARITY": 0.2,
    "SINGLE_CHANNEL_A": 0.4,
    "SINGLE_CHANNEL_B": 0.4,          # same construct loss as A
    "CPIS_NON_PARTICIPANT": 0.5,
    "PRODUCER_INVERSION": 0.7,
    "SANCTIONS_DISTORTION": 1.0,
    "ZERO_BILATERAL_SUPPLIERS": 0.6,
    "TEMPORAL_MISMATCH": 0.3,
    "SOURCE_HETEROGENEITY": 0.4,
    "REDUCED_PRODUCT_GRANULARITY": 0.2,  # Alias for HS6 in flag namespace
}

# Maps data_quality_flags names to SEVERITY_WEIGHTS keys.
_FLAG_TO_SEVERITY_KEY: dict[str, str] = {
    "SINGLE_CHANNEL_A": "SINGLE_CHANNEL_A",
    "SINGLE_CHANNEL_B": "SINGLE_CHANNEL_B",
    "REDUCED_PRODUCT_GRANULARITY": "REDUCED_PRODUCT_GRANULARITY",
    "PRODUCER_INVERSION": "PRODUCER_INVERSION",
    "SANCTIONS_DISTORTION": "SANCTIONS_DISTORTION",
    "CPIS_NON_PARTICIPANT": "CPIS_NON_PARTICIPANT",
    "ZERO_BILATERAL_SUPPLIERS": "ZERO_BILATERAL_SUPPLIERS",
    "TEMPORAL_MISMATCH": "TEMPORAL_MISMATCH",
}


# CPIS_NON_PARTICIPANT and SINGLE_CHANNEL_A both mean loss of a bilateral
# data channel, so summing them double-counts the same damage. Likewise
# HS6_GRANULARITY and REDUCED_PRODUCT_GRANULARITY are one issue (CN8 to HS6
# collapse). Flags are grouped by degradation mechanism: the max counts
# within a group, groups are summed, and ungrouped flags are added as is.
#
#   CHANNEL_LOSS: a bilateral data channel is missing. CPIS absence removes
#       Channel B for Axis 1; SINGLE_CHANNEL_A/B are the generic form.
#   DATA_GRANULARITY: product granularity or temporal resolution.
#   STRUCTURAL_BIAS: the country's structural position makes the
#       import-concentration construct inapplicable.
#   DATA_VALIDITY: regime-level data distortion.
#   CONSTRUCT_AMBIGUITY: the value is correct but semantically misleading.

DEGRADATION_GROUPS: dict[str, list[str]] = {
    "CHANNEL_LOSS": [
        "CPIS_NON_PARTICIPANT",
        "SINGLE_CHANNEL_A",
        "SINGLE_CHANNEL_B",
    ],
    "DATA_GRANULARITY": [
        "HS6_GRANULARITY",
        "REDUCED_PRODUCT_GRANULARITY",
        "TEMPORAL_MISMATCH",
    ],
    "STRUCTURAL_BIAS": [
        "PRODUCER_INVERSION",
    ],
    "DATA_VALIDITY": [
        "SANCTIONS_DISTORTION",
    ],
    "CONSTRUCT_AMBIGUITY": [
        "ZERO_BILATERAL_SUPPLIERS",
    ],
}

_SEVERITY_KEY_TO_GROUP: dict[str, str] = {}
for _group_name, _members in DEGRADATION_GROUPS.items():
    for _member in _members:
        _SEVERITY_KEY_TO_GROUP[_member] = _group_name


# Flags that describe the country's economic position rather than data
# quality. They count toward total_severity (tier and comparability) but not
# toward the quality weight ω(·) of the degradation-adjusted composite. A
# producer-inverted axis is measured correctly; only the construct is
# inapplicable, so downweighting it would bias the composite.
STRUCTURAL_FLAGS: frozenset[str] = frozenset({
    "PRODUCER_INVERSION",
})


# Comparability tiers over total_severity, calibrated to the weights above:
#   TIER_1 (< 0.5): minor issues or one moderate issue (single channel).
#   TIER_2 (< 1.5): several moderate issues or one severe issue; usable
#                   with explicit caveats.
#   TIER_3 (< 3.0): major structural compromise; weakly comparable at best.
#   TIER_4 (≥ 3.0): sanctions-level or compound severe distortion; not
#                   comparable to any clean country.

TIER_THRESHOLDS: list[tuple[float, str]] = [
    (0.5, "TIER_1"),
    (1.5, "TIER_2"),
    (3.0, "TIER_3"),
    # Everything ≥ 3.0 → TIER_4
]

# A country pair is non-comparable if the severity difference exceeds
# DIFF_THRESHOLD or the max/min ratio exceeds RATIO_THRESHOLD. A diff test
# alone misses 0.1 vs 0.5 (ratio 5.0, diff 0.4); a ratio test alone misses
# 2.0 vs 3.6 (ratio 1.8, diff 1.6).
CROSS_COUNTRY_SEVERITY_THRESHOLD: float = 1.5  # backward-compat alias (diff)
CROSS_COUNTRY_DIFF_THRESHOLD: float = 1.5
CROSS_COUNTRY_RATIO_THRESHOLD: float = 3.0
CROSS_COUNTRY_RATIO_EPSILON: float = 0.05  # avoid division by near-zero

# Aggregation weight per axis: max(exp(-alpha * severity), MIN_WEIGHT).
# A linear penalty, max(1.0 - severity * 0.5, 0.1), is too generous at
# moderate severity (0.6 gives 0.7). With alpha = 1.2:
#     severity=0.0 gives w=1.0 (clean)
#     severity=0.4 gives w≈0.62 (single channel loss)
#     severity=0.7 gives w≈0.43 (producer inversion)
#     severity=1.0 gives w≈0.30 (sanctions)
#     severity=1.5 gives w≈0.17 (compound severe)
#     severity>1.9 gives w=0.10 (floor, never fully suppressed)
AGGREGATION_ALPHA: float = 1.2
AGGREGATION_MIN_WEIGHT: float = 0.1

# Legacy constant, kept because tests import it.
AGGREGATION_PENALTY_RATE: float = 0.5


def compute_axis_severity(data_quality_flags: list[str]) -> float:
    """Compute degradation severity for a single axis.

    Within a DEGRADATION_GROUP only the largest weight counts; group maxima
    and ungrouped weights are summed. CPIS_NON_PARTICIPANT and
    SINGLE_CHANNEL_A both mean channel loss, so only the worse one counts.

    INVALID axes return 0.0 because they are excluded from composites.

    Args:
        data_quality_flags: Flags from AxisResult.to_dict()["data_quality_flags"].

    Returns:
        Severity score (non-negative float).
    """
    if "INVALID_AXIS" in data_quality_flags:
        return 0.0

    group_max: dict[str, float] = {}
    ungrouped_total = 0.0

    for flag in data_quality_flags:
        key = _FLAG_TO_SEVERITY_KEY.get(flag)
        if key is None or key not in SEVERITY_WEIGHTS:
            continue
        weight = SEVERITY_WEIGHTS[key]
        group = _SEVERITY_KEY_TO_GROUP.get(key)
        if group is not None:
            group_max[group] = max(group_max.get(group, 0.0), weight)
        else:
            ungrouped_total += weight

    severity = sum(group_max.values()) + ungrouped_total
    return round(severity, ROUND_PRECISION)


def compute_axis_data_severity(data_quality_flags: list[str]) -> float:
    """Compute data reliability severity, excluding STRUCTURAL_FLAGS.

    Same as compute_axis_severity() without structural flags such as
    PRODUCER_INVERSION. Used only for the quality weight ω(·) in the
    degradation-adjusted composite.

    Args:
        data_quality_flags: Flags from AxisResult.to_dict()["data_quality_flags"].

    Returns:
        Data reliability severity (non-negative float).
    """
    if "INVALID_AXIS" in data_quality_flags:
        return 0.0

    group_max: dict[str, float] = {}
    ungrouped_total = 0.0

    for flag in data_quality_flags:
        key = _FLAG_TO_SEVERITY_KEY.get(flag)
        if key is None or key not in SEVERITY_WEIGHTS:
            continue
        if key in STRUCTURAL_FLAGS:
            continue
        weight = SEVERITY_WEIGHTS[key]
        group = _SEVERITY_KEY_TO_GROUP.get(key)
        if group is not None:
            group_max[group] = max(group_max.get(group, 0.0), weight)
        else:
            ungrouped_total += weight

    severity = sum(group_max.values()) + ungrouped_total
    return round(severity, ROUND_PRECISION)


def compute_axis_severity_breakdown(
    data_quality_flags: list[str],
) -> dict[str, float]:
    """Compute severity with per-flag breakdown and group resolution.

    Returns a dict mapping each contributing flag to its weight, plus
    "total" (the group-aware aggregate) and "group_resolution" (max weight
    and winning flag per group). A flag shadowed by a higher weight in the
    same group keeps its own weight here, but only the group max counts
    toward "total".
    """
    if "INVALID_AXIS" in data_quality_flags:
        return {"total": 0.0}

    breakdown: dict[str, float] = {}
    group_max: dict[str, float] = {}
    group_winner: dict[str, str] = {}
    ungrouped_total = 0.0

    for flag in data_quality_flags:
        key = _FLAG_TO_SEVERITY_KEY.get(flag)
        if key is None or key not in SEVERITY_WEIGHTS:
            continue
        w = SEVERITY_WEIGHTS[key]
        breakdown[flag] = w

        group = _SEVERITY_KEY_TO_GROUP.get(key)
        if group is not None:
            if w > group_max.get(group, 0.0):
                group_max[group] = w
                group_winner[group] = flag
        else:
            ungrouped_total += w

    total = sum(group_max.values()) + ungrouped_total
    breakdown["total"] = round(total, ROUND_PRECISION)

    if group_max:
        breakdown["group_resolution"] = {  # type: ignore[assignment]
            g: {"max_weight": mw, "representative_flag": group_winner[g]}
            for g, mw in group_max.items()
        }

    return breakdown


def compute_country_severity(
    axis_severities: list[tuple[int, str, float]],
) -> dict[str, Any]:
    """Compute country-level severity profile from per-axis severities.

    Args:
        axis_severities: List of (axis_id, axis_slug, severity) tuples
                         for all included (non-INVALID) axes.

    Returns:
        Dict with:
            total_severity: sum of all axis severities
            mean_severity: mean across included axes
            max_axis_severity: highest single-axis severity
            worst_axis: slug of the worst axis
            severity_profile: axis slug → severity
            n_clean_axes: axes with severity == 0.0
            n_degraded_axes: axes with severity > 0.0
    """
    if not axis_severities:
        return {
            "total_severity": 0.0,
            "mean_severity": 0.0,
            "max_axis_severity": 0.0,
            "worst_axis": None,
            "severity_profile": {},
            "n_clean_axes": 0,
            "n_degraded_axes": 0,
        }

    total = sum(s for _, _, s in axis_severities)
    mean = total / len(axis_severities)
    max_sev = max(s for _, _, s in axis_severities)
    worst_idx = max(range(len(axis_severities)), key=lambda i: axis_severities[i][2])
    worst_slug = axis_severities[worst_idx][1]

    profile = {}
    n_clean = 0
    n_degraded = 0
    for axis_id, slug, sev in axis_severities:
        profile[slug] = round(sev, ROUND_PRECISION)
        if sev == 0.0:
            n_clean += 1
        else:
            n_degraded += 1

    return {
        "total_severity": round(total, ROUND_PRECISION),
        "mean_severity": round(mean, ROUND_PRECISION),
        "max_axis_severity": round(max_sev, ROUND_PRECISION),
        "worst_axis": worst_slug,
        "severity_profile": profile,
        "n_clean_axes": n_clean,
        "n_degraded_axes": n_degraded,
    }


def assign_comparability_tier(total_severity: float) -> str:
    """Assign strict comparability tier based on total severity.

    Tiers:
        TIER_1: fully comparable (total_severity < 0.5)
        TIER_2: comparable with caveats (0.5 ≤ total_severity < 1.5)
        TIER_3: weakly comparable (1.5 ≤ total_severity < 3.0)
        TIER_4: not comparable (total_severity ≥ 3.0)
    """
    for threshold, tier in TIER_THRESHOLDS:
        if total_severity < threshold:
            return tier
    return "TIER_4"


def check_cross_country_comparability(
    country_severities: dict[str, float],
) -> list[dict[str, Any]]:
    """Check all country pairs for comparability violations.

    A pair is non-comparable if either:
      1. abs(severity_A - severity_B) > DIFF_THRESHOLD, or
      2. max(sA, sB) / (min(sA, sB) + epsilon) > RATIO_THRESHOLD

    The ratio test catches low severities that differ a lot relative to
    scale (0.0 vs 0.4: diff 0.4, ratio ~8.0). The diff test catches high
    severities that differ substantially (2.0 vs 3.6: ratio ~1.8, diff 1.6).

    Returns a list of warnings, each with country_a, country_b, severity_a,
    severity_b, severity_differential, severity_ratio, trigger, warning_code.
    """
    violations: list[dict[str, Any]] = []
    countries = sorted(country_severities.keys())

    for i, ca in enumerate(countries):
        for cb in countries[i + 1:]:
            sa = country_severities[ca]
            sb = country_severities[cb]
            diff = abs(sa - sb)
            hi = max(sa, sb)
            lo = min(sa, sb)
            ratio = hi / (lo + CROSS_COUNTRY_RATIO_EPSILON)

            triggers: list[str] = []
            if diff > CROSS_COUNTRY_DIFF_THRESHOLD:
                triggers.append("DIFF")
            if ratio > CROSS_COUNTRY_RATIO_THRESHOLD:
                triggers.append("RATIO")

            if triggers:
                violations.append({
                    "country_a": ca,
                    "country_b": cb,
                    "severity_a": round(sa, ROUND_PRECISION),
                    "severity_b": round(sb, ROUND_PRECISION),
                    "severity_differential": round(diff, ROUND_PRECISION),
                    "severity_ratio": round(ratio, ROUND_PRECISION),
                    "trigger": "+".join(triggers),
                    "warning_code": "W-CROSS-COUNTRY-NONCOMPARABLE",
                })

    return violations


def compute_adjusted_composite(
    axis_scores: list[tuple[float, float]],
) -> float | None:
    """Compute degradation-adjusted composite score.

        composite_adjusted = Σ(score_i * w_i) / Σ(w_i)
        w_i = max(exp(-alpha * severity_i), MIN_WEIGHT)

    Clean axes get weight 1.0. Compared with a linear penalty, the
    exponential is steeper at mid-range severity and approaches the floor
    smoothly instead of hitting 0.1 abruptly at severity 1.8.

    Args:
        axis_scores: List of (score, severity) tuples for included axes.

    Returns:
        Adjusted composite score, rounded to ROUND_PRECISION.
        None if no axes provided.
    """
    if not axis_scores:
        return None

    weighted_sum = 0.0
    weight_sum = 0.0

    for score, severity in axis_scores:
        quality_weight = max(
            math.exp(-AGGREGATION_ALPHA * severity),
            AGGREGATION_MIN_WEIGHT,
        )
        weighted_sum += score * quality_weight
        weight_sum += quality_weight

    if weight_sum == 0.0:
        return None

    return round(weighted_sum / weight_sum, ROUND_PRECISION)


def compute_stability_analysis(
    included_axes: list[tuple[int, str, float]],
) -> dict[str, Any]:
    """Leave-one-out stability analysis for a country's composite.

    Removes each included axis in turn and recomputes the composite (a plain
    mean) from the remaining axes.

    Args:
        included_axes: List of (axis_id, slug, score) for all included axes.

    Returns:
        Dict with:
            baseline_composite: mean of all included scores
            leave_one_out: axis_slug → composite without that axis
            axis_impacts: axis_slug → signed impact (removal - baseline)
            stability_score: 1.0 - (max absolute impact / baseline),
                             clamped to [0.0, 1.0]. Higher = more stable.
            max_axis_impact: largest absolute change from removing one axis
            most_influential_axis: slug of the axis whose removal changes
                                   the composite most
    """
    if len(included_axes) < 2:
        baseline = included_axes[0][2] if included_axes else 0.0
        slug = included_axes[0][1] if included_axes else None
        return {
            "baseline_composite": round(baseline, ROUND_PRECISION),
            "leave_one_out": {},
            "axis_impacts": {},
            "stability_score": 0.0,
            "max_axis_impact": 0.0,
            "most_influential_axis": slug,
        }

    total = sum(s for _, _, s in included_axes)
    n = len(included_axes)
    baseline = total / n

    leave_one_out: dict[str, float] = {}
    axis_impacts: dict[str, float] = {}

    for axis_id, slug, score in included_axes:
        remaining_total = total - score
        remaining_n = n - 1
        if remaining_n == 0:
            loo_composite = 0.0
        else:
            loo_composite = remaining_total / remaining_n
        loo_composite = round(loo_composite, ROUND_PRECISION)
        leave_one_out[slug] = loo_composite

        impact = loo_composite - round(baseline, ROUND_PRECISION)
        axis_impacts[slug] = round(impact, ROUND_PRECISION)

    max_abs_impact = max(abs(v) for v in axis_impacts.values())
    most_influential = max(axis_impacts.keys(), key=lambda k: abs(axis_impacts[k]))

    if baseline > 0.0:
        stability = 1.0 - (max_abs_impact / abs(round(baseline, ROUND_PRECISION)))
        stability = max(0.0, min(1.0, stability))
    else:
        stability = 1.0 if max_abs_impact == 0.0 else 0.0

    return {
        "baseline_composite": round(baseline, ROUND_PRECISION),
        "leave_one_out": leave_one_out,
        "axis_impacts": axis_impacts,
        "stability_score": round(stability, ROUND_PRECISION),
        "max_axis_impact": round(max_abs_impact, ROUND_PRECISION),
        "most_influential_axis": most_influential,
    }


def build_interpretation(
    total_severity: float,
    comparability_tier: str,
    n_degraded_axes: int,
    n_included_axes: int,
    confidence: str,
    warnings: list[str],
) -> dict[str, Any]:
    """Build mandatory interpretation flags and summary text.

    Called for every composite output. Severe degradation or TIER_3/TIER_4
    always adds explicit warning language to the summary.

    Returns:
        Dict with:
            interpretation_flags: machine-readable flags
            interpretation_summary: human-readable summary
    """
    flags: list[str] = []
    parts: list[str] = []

    if total_severity == 0.0:
        flags.append("CLEAN")
        parts.append("All included axes are clean with no structural degradation.")
    elif total_severity < 0.5:
        flags.append("MINOR_DEGRADATION")
        parts.append(
            f"Minor data quality issues detected (total severity: "
            f"{total_severity:.2f}). Scores are reliable for most purposes."
        )
    elif total_severity < 1.5:
        flags.append("MODERATE_DEGRADATION")
        parts.append(
            f"Moderate data quality degradation (total severity: "
            f"{total_severity:.2f}). Scores should be interpreted "
            f"with awareness of structural limitations."
        )
    elif total_severity < 3.0:
        flags.append("SEVERE_DEGRADATION")
        parts.append(
            f"WARNING: Severe data quality degradation (total severity: "
            f"{total_severity:.2f}). Scores reflect significant structural "
            f"compromise. Direct comparison with clean countries is NOT valid."
        )
    else:
        flags.append("CRITICAL_DEGRADATION")
        parts.append(
            f"CRITICAL WARNING: Extreme data quality degradation "
            f"(total severity: {total_severity:.2f}). Scores are NOT "
            f"comparable to any other country. Use only for isolated, "
            f"within-country temporal analysis."
        )

    if comparability_tier in ("TIER_3", "TIER_4"):
        flags.append("COMPARABILITY_WARNING")
        tier_label = (
            "weakly comparable" if comparability_tier == "TIER_3"
            else "not comparable"
        )
        parts.append(
            f"Comparability tier: {comparability_tier} ({tier_label}). "
            f"Cross-country ranking including this country is methodologically unsound."
        )

    if n_included_axes < 6:
        flags.append("INCOMPLETE_COVERAGE")
        n_excluded = 6 - n_included_axes
        parts.append(
            f"{n_excluded} axis(es) excluded from composite. "
            f"Score is based on {n_included_axes}/6 axes."
        )

    if confidence == "LOW_CONFIDENCE":
        flags.append("LOW_CONFIDENCE_WARNING")
        parts.append(
            "Confidence level is LOW_CONFIDENCE. Result has limited "
            "reliability for policy or publication use."
        )

    if any("W-SANCTIONS-DISTORTION" in w for w in warnings):
        flags.append("SANCTIONS_AFFECTED")
        parts.append(
            "Active sanctions regime distorts bilateral data. "
            "Score reflects crisis-era patterns, not steady-state structure."
        )

    if any("W-PRODUCER-INVERSION" in w for w in warnings):
        flags.append("PRODUCER_COUNTRY")
        parts.append(
            "Country is a major exporter on one or more axes. "
            "Low import concentration may not reflect strategic vulnerability."
        )

    interpretation_summary = " ".join(parts)

    return {
        "interpretation_flags": flags,
        "interpretation_summary": interpretation_summary,
    }


# The ISI measures import concentration. A country that is a major exporter
# on several axes is in a different structural position from a pure
# importer, so their scores do not measure the same thing.
#
#   PRODUCER: producer-inverted on ≥2 included axes
#   BALANCED: producer-inverted on exactly 1 included axis
#   IMPORTER: producer-inverted on 0 included axes
#
# A PRODUCER/IMPORTER pair gets W-STRUCTURAL-CLASS-NONCOMPARABLE even when
# their severity scores are similar.

STRUCTURAL_CLASSES = ("IMPORTER", "BALANCED", "PRODUCER")


def classify_structural_class(
    country: str,
    axis_results: list[dict[str, Any]],
) -> dict[str, Any]:
    """Classify a country's structural position.

    Args:
        country: ISO-2 country code.
        axis_results: List of axis to_dict() outputs (included only).

    Returns:
        Dict with:
            structural_class: IMPORTER, BALANCED or PRODUCER
            n_producer_inverted: count of producer-inverted axes
            producer_inverted_axes: slugs of inverted axes
    """
    from backend.scope import PRODUCER_INVERSION_FLAGS

    n_inverted = 0
    inverted_slugs: list[str] = []

    for ad in axis_results:
        if ad.get("validity") == "INVALID":
            continue
        axis_id = ad["axis_id"]
        producers = PRODUCER_INVERSION_FLAGS.get(axis_id, frozenset())
        if country in producers:
            n_inverted += 1
            inverted_slugs.append(ad["axis_slug"])

    n_included = sum(1 for ad in axis_results if ad.get("validity") != "INVALID")

    if n_included > 0 and n_inverted >= 2:
        structural_class = "PRODUCER"
    elif n_inverted == 1:
        structural_class = "BALANCED"
    else:
        structural_class = "IMPORTER"

    return {
        "structural_class": structural_class,
        "n_producer_inverted": n_inverted,
        "producer_inverted_axes": inverted_slugs,
    }


def check_structural_class_comparability(
    country_classes: dict[str, str],
) -> list[dict[str, Any]]:
    """Flag PRODUCER vs IMPORTER pairs as W-STRUCTURAL-CLASS-NONCOMPARABLE.

    Pairs involving BALANCED, and same-class pairs, are not flagged.

    Args:
        country_classes: Dict of country → structural_class.

    Returns:
        List of pairwise structural non-comparability warnings.
    """
    violations: list[dict[str, Any]] = []
    countries = sorted(country_classes.keys())

    for i, ca in enumerate(countries):
        for cb in countries[i + 1:]:
            class_a = country_classes[ca]
            class_b = country_classes[cb]
            pair = frozenset({class_a, class_b})
            if pair == frozenset({"PRODUCER", "IMPORTER"}):
                violations.append({
                    "country_a": ca,
                    "country_b": cb,
                    "class_a": class_a,
                    "class_b": class_b,
                    "warning_code": "W-STRUCTURAL-CLASS-NONCOMPARABLE",
                })

    return violations


# Countries are ranked only against others in the same partition; a single
# ranking mixing TIER_1 and TIER_4 is not meaningful. TIER_3 scores exist but
# are structurally compromised. TIER_4 has composite_adjusted = NULL and is
# never ranked.

RANKING_PARTITIONS: dict[str, list[str]] = {
    "FULLY_COMPARABLE": ["TIER_1", "TIER_2"],
    "LIMITED": ["TIER_3"],
    "NON_COMPARABLE": ["TIER_4"],
}

_TIER_TO_PARTITION: dict[str, str] = {}
for _part_name, _part_tiers in RANKING_PARTITIONS.items():
    for _t in _part_tiers:
        _TIER_TO_PARTITION[_t] = _part_name


def assign_ranking_partition(tier: str) -> str:
    """Map a comparability tier to its ranking partition.

    Unknown tiers map to NON_COMPARABLE.
    """
    return _TIER_TO_PARTITION.get(tier, "NON_COMPARABLE")


def compute_tier_segregated_rankings(
    country_composites: dict[str, float | None],
    country_tiers: dict[str, str],
) -> dict[str, Any]:
    """Compute rankings separately within each comparability partition.

    TIER_4 countries (composite_adjusted=None) and countries without a
    score are never ranked.

    Args:
        country_composites: Dict of country → composite_adjusted (None for TIER_4).
        country_tiers: Dict of country → strict_comparability_tier.

    Returns:
        Dict with:
            rankings: partition → list of {country, rank, score}
            partition_membership: country → partition
            excluded_from_ranking: countries with no rank
    """
    partition_members: dict[str, list[tuple[str, float | None]]] = {
        "FULLY_COMPARABLE": [],
        "LIMITED": [],
        "NON_COMPARABLE": [],
    }
    partition_membership: dict[str, str] = {}

    for country, tier in sorted(country_tiers.items()):
        partition = assign_ranking_partition(tier)
        composite = country_composites.get(country)
        partition_members[partition].append((country, composite))
        partition_membership[country] = partition

    rankings: dict[str, list[dict[str, Any]]] = {}
    excluded: list[str] = []

    for partition_name, members in partition_members.items():
        if partition_name == "NON_COMPARABLE":
            excluded.extend(c for c, _ in members)
            rankings[partition_name] = [
                {"country": c, "rank": None, "score": None}
                for c, _ in members
            ]
            continue

        scoreable = [(c, s) for c, s in members if s is not None]
        # Rank 1 is the highest (most concentrated) score.
        scoreable.sort(key=lambda x: x[1], reverse=True)

        ranked: list[dict[str, Any]] = []
        for rank, (country, score) in enumerate(scoreable, 1):
            ranked.append({
                "country": country,
                "rank": rank,
                "score": round(score, ROUND_PRECISION),
            })
        rankings[partition_name] = ranked

        for c, s in members:
            if s is None:
                excluded.append(c)

    return {
        "rankings": rankings,
        "partition_membership": partition_membership,
        "excluded_from_ranking": sorted(set(excluded)),
    }


def _spearman_rank_correlation(
    ranks_a: list[float],
    ranks_b: list[float],
) -> float:
    """Compute Spearman rank correlation between two equal-length rank lists.

    Uses ρ = 1 - (6 * Σd²) / (n * (n² - 1)), which assumes no tied ranks.
    Returns 1.0 for n < 2.
    """
    n = len(ranks_a)
    if n < 2:
        return 1.0
    d_sq_sum = sum((a - b) ** 2 for a, b in zip(ranks_a, ranks_b))
    return round(1.0 - (6.0 * d_sq_sum) / (n * (n * n - 1)), ROUND_PRECISION)


def _rank_scores(scores: dict[str, float]) -> dict[str, float]:
    """Assign ranks to scores (1 = highest). Ties get distinct ranks."""
    sorted_items = sorted(scores.items(), key=lambda x: x[1], reverse=True)
    return {country: float(rank) for rank, (country, _) in enumerate(sorted_items, 1)}


def compute_sensitivity_analysis(
    axis_data: list[dict[str, Any]],
    perturbation_pct: float = 0.30,
) -> dict[str, Any]:
    """Run sensitivity analysis by perturbing severity weights and α.

    Six scenarios scale severities, alpha, or both by ±perturbation_pct,
    recompute each country's adjusted composite and compare rankings with
    the baseline.

    Args:
        axis_data: List of per-country dicts, each with:
            "country": str
            "axis_scores": list of (score, data_severity) tuples
        perturbation_pct: Fraction to perturb (default 0.30 = ±30%)

    Returns:
        Dict with:
            baseline_rankings: country → rank
            perturbed_scenarios: list of scenario results
            spearman_min: worst-case Spearman ρ
            spearman_mean: mean Spearman ρ across scenarios
            max_rank_shift: largest rank change for any country
            mean_absolute_deviation: mean |rank_change| across all
            sensitivity_verdict: ROBUST, SENSITIVE or UNSTABLE
    """
    if not axis_data:
        return {
            "baseline_rankings": {},
            "perturbed_scenarios": [],
            "spearman_min": 1.0,
            "spearman_mean": 1.0,
            "max_rank_shift": 0,
            "mean_absolute_deviation": 0.0,
            "sensitivity_verdict": "ROBUST",
        }

    baseline_composites: dict[str, float] = {}
    for entry in axis_data:
        country = entry["country"]
        axis_scores = entry["axis_scores"]
        if not axis_scores:
            continue
        adj = compute_adjusted_composite(axis_scores)
        if adj is not None:
            baseline_composites[country] = adj

    if not baseline_composites:
        return {
            "baseline_rankings": {},
            "perturbed_scenarios": [],
            "spearman_min": 1.0,
            "spearman_mean": 1.0,
            "max_rank_shift": 0,
            "mean_absolute_deviation": 0.0,
            "sensitivity_verdict": "ROBUST",
        }

    baseline_ranks = _rank_scores(baseline_composites)

    scenarios: list[dict[str, Any]] = []
    all_spearman: list[float] = []
    all_rank_shifts: list[int] = []

    perturbation_configs = [
        ("weights_up", 1.0 + perturbation_pct, AGGREGATION_ALPHA),
        ("weights_down", 1.0 - perturbation_pct, AGGREGATION_ALPHA),
        ("alpha_up", 1.0, AGGREGATION_ALPHA * (1.0 + perturbation_pct)),
        ("alpha_down", 1.0, AGGREGATION_ALPHA * (1.0 - perturbation_pct)),
        ("weights_alpha_up", 1.0 + perturbation_pct,
         AGGREGATION_ALPHA * (1.0 + perturbation_pct)),
        ("weights_alpha_down", 1.0 - perturbation_pct,
         AGGREGATION_ALPHA * (1.0 - perturbation_pct)),
    ]

    for scenario_name, weight_factor, alpha in perturbation_configs:
        perturbed_composites: dict[str, float] = {}
        for entry in axis_data:
            country = entry["country"]
            axis_scores = entry["axis_scores"]
            if not axis_scores:
                continue
            weighted_sum = 0.0
            weight_sum = 0.0
            for score, severity in axis_scores:
                perturbed_severity = severity * weight_factor
                quality_weight = max(
                    math.exp(-alpha * perturbed_severity),
                    AGGREGATION_MIN_WEIGHT,
                )
                weighted_sum += score * quality_weight
                weight_sum += quality_weight
            if weight_sum > 0.0:
                perturbed_composites[country] = round(
                    weighted_sum / weight_sum, ROUND_PRECISION
                )

        common = sorted(set(baseline_composites) & set(perturbed_composites))
        if len(common) < 2:
            continue

        perturbed_ranks = _rank_scores(
            {c: perturbed_composites[c] for c in common}
        )
        baseline_common = _rank_scores(
            {c: baseline_composites[c] for c in common}
        )

        ranks_a = [baseline_common[c] for c in common]
        ranks_b = [perturbed_ranks[c] for c in common]
        rho = _spearman_rank_correlation(ranks_a, ranks_b)
        all_spearman.append(rho)

        for c in common:
            shift = abs(int(baseline_common[c]) - int(perturbed_ranks[c]))
            all_rank_shifts.append(shift)

        scenarios.append({
            "scenario": scenario_name,
            "weight_factor": round(weight_factor, 4),
            "alpha": round(alpha, 4),
            "spearman_rho": rho,
            "perturbed_rankings": perturbed_ranks,
        })

    spearman_min = min(all_spearman) if all_spearman else 1.0
    spearman_mean = (
        round(sum(all_spearman) / len(all_spearman), ROUND_PRECISION)
        if all_spearman else 1.0
    )
    max_shift = max(all_rank_shifts) if all_rank_shifts else 0
    mad = (
        round(sum(all_rank_shifts) / len(all_rank_shifts), ROUND_PRECISION)
        if all_rank_shifts else 0.0
    )

    if spearman_min >= 0.9 and max_shift <= 1:
        verdict = "ROBUST"
    elif spearman_min >= 0.7 and max_shift <= 3:
        verdict = "SENSITIVE"
    else:
        verdict = "UNSTABLE"

    return {
        "baseline_rankings": baseline_ranks,
        "perturbed_scenarios": scenarios,
        "spearman_min": spearman_min,
        "spearman_mean": spearman_mean,
        "max_rank_shift": max_shift,
        "mean_absolute_deviation": mad,
        "sensitivity_verdict": verdict,
    }


# Shock simulation: remove the top-1, then top-2 supplier and recompute HHI
# to measure single-point-of-failure exposure. Supplier-level data is not
# available at this stage, so removal uses the HHI identity with the removed
# share redistributed proportionally (HHI = Σ s_i²):
#   HHI_after_removal = (HHI - s_1²) / (1 - s_1)²

def simulate_supplier_removal_hhi(
    hhi: float,
    top_share: float,
) -> float:
    """Simulate HHI after removing a supplier with the given share.

    The removed share is redistributed proportionally:
        HHI_new = (HHI - top_share²) / (1 - top_share)²

    Edge cases:
        - top_share >= 1.0 → return 1.0 (treated as collapse to a single
          remaining supplier)
        - top_share <= 0.0 → return hhi (no change)
        - hhi <= 0.0 → return 0.0

    Args:
        hhi: Current HHI score (0.0 to 1.0).
        top_share: Market share of the supplier being removed (0.0 to 1.0).

    Returns:
        Simulated HHI after removal, clamped to [0.0, 1.0].
    """
    if hhi <= 0.0:
        return 0.0
    if top_share <= 0.0:
        return round(hhi, ROUND_PRECISION)
    if top_share >= 1.0:
        return 1.0

    denominator = (1.0 - top_share) ** 2
    if denominator < 1e-12:
        return 1.0

    new_hhi = (hhi - top_share ** 2) / denominator
    return round(max(0.0, min(1.0, new_hhi)), ROUND_PRECISION)


def compute_shock_vulnerability(
    axis_score: float,
    top1_share: float,
    top2_share: float = 0.0,
) -> dict[str, Any]:
    """Simulate removing the top-1 and top-2 suppliers from one axis.

    Args:
        axis_score: Current HHI-based axis score.
        top1_share: Market share of the largest supplier.
        top2_share: Market share of the second-largest supplier.

    Returns:
        Dict with:
            baseline_score
            score_after_top1_removal
            score_after_top2_removal: both top-1 and top-2 removed
            delta_top1: change from removing top-1
            delta_top2: change from removing both top-1 and top-2
            vulnerability_class: LOW, MODERATE, HIGH or CRITICAL, from
                                 abs(delta_top1)
    """
    after_top1 = simulate_supplier_removal_hhi(axis_score, top1_share)
    delta_top1 = round(after_top1 - axis_score, ROUND_PRECISION)

    after_top2 = simulate_supplier_removal_hhi(after_top1, top2_share)
    delta_top2 = round(after_top2 - axis_score, ROUND_PRECISION)

    abs_delta = abs(delta_top1)
    if abs_delta < 0.05:
        vuln_class = "LOW"
    elif abs_delta < 0.15:
        vuln_class = "MODERATE"
    elif abs_delta < 0.30:
        vuln_class = "HIGH"
    else:
        vuln_class = "CRITICAL"

    return {
        "baseline_score": round(axis_score, ROUND_PRECISION),
        "score_after_top1_removal": after_top1,
        "score_after_top2_removal": after_top2,
        "delta_top1": delta_top1,
        "delta_top2": delta_top2,
        "vulnerability_class": vuln_class,
    }


KNOWN_CASE_EXPECTATIONS: dict[str, dict[str, Any]] = {
    "DE": {
        "expected_composite_range": (0.10, 0.50),
        "expected_class": "IMPORTER",
        "rationale": "Major industrial economy, net importer across most axes",
    },
    "CN": {
        "expected_composite_range": (0.05, 0.40),
        "expected_class": "PRODUCER",
        "rationale": "Major exporter in critical inputs and defense; "
                     "CPIS non-participant reduces financial axis reliability",
    },
    "NO": {
        "expected_composite_range": (0.05, 0.45),
        "expected_class": "BALANCED",
        "rationale": "Major energy exporter (Axis 2 producer-inverted), "
                     "net importer on other axes",
    },
    "JP": {
        "expected_composite_range": (0.10, 0.55),
        "expected_class": "IMPORTER",
        "rationale": "Resource-poor economy, high external dependency across axes",
    },
    "US": {
        "expected_composite_range": (0.05, 0.40),
        "expected_class": "PRODUCER",
        "rationale": "Major exporter in energy, defense, critical inputs; "
                     "import concentration structurally low on producer axes",
    },
}


def validate_known_cases(
    country_results: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Validate composite results against KNOWN_CASE_EXPECTATIONS.

    For each listed country, checks that the composite (if not NULL) is in
    the expected range and that the structural class matches. Countries
    missing from country_results are reported as SKIP.
    """
    results: list[dict[str, Any]] = []
    n_pass = 0
    n_fail = 0
    n_skip = 0

    for country, expectations in KNOWN_CASE_EXPECTATIONS.items():
        if country not in country_results:
            results.append({
                "country": country,
                "status": "SKIP",
                "reason": "Country not in result set",
            })
            n_skip += 1
            continue

        cr = country_results[country]
        checks: list[dict[str, Any]] = []
        country_pass = True

        composite = cr.get("composite_adjusted") or cr.get("composite_raw")
        lo, hi = expectations["expected_composite_range"]
        if composite is not None:
            in_range = lo <= composite <= hi
            checks.append({
                "check": "composite_range",
                "expected": f"[{lo}, {hi}]",
                "actual": round(composite, ROUND_PRECISION),
                "pass": in_range,
            })
            if not in_range:
                country_pass = False
        else:
            checks.append({
                "check": "composite_range",
                "expected": f"[{lo}, {hi}]",
                "actual": None,
                "pass": True,  # NULL composite is valid for excluded countries
                "note": "Composite is NULL (TIER_4 or ineligible)",
            })

        sc_info = cr.get("structural_class", {})
        actual_class = sc_info.get("structural_class", "UNKNOWN")
        expected_class = expectations["expected_class"]
        class_match = actual_class == expected_class
        checks.append({
            "check": "structural_class",
            "expected": expected_class,
            "actual": actual_class,
            "pass": class_match,
        })
        if not class_match:
            country_pass = False

        status = "PASS" if country_pass else "FAIL"
        if country_pass:
            n_pass += 1
        else:
            n_fail += 1

        results.append({
            "country": country,
            "status": status,
            "checks": checks,
            "rationale": expectations["rationale"],
        })

    return {
        "validation_cases": results,
        "n_pass": n_pass,
        "n_fail": n_fail,
        "n_skip": n_skip,
        "validation_verdict": "PASS" if n_fail == 0 else "FAIL",
    }


def validate_cross_axis_sanity(
    country_axes: dict[str, list[dict[str, Any]]],
) -> dict[str, Any]:
    """Soft check that no single axis dominates cross-country variance.

    Warns when one axis contributes more than 60% of the summed per-axis
    score variance.
    """
    warnings: list[str] = []

    axes_by_id: dict[int, list[float]] = {}
    for country, axes in country_axes.items():
        for ad in axes:
            if ad.get("validity") == "INVALID" or ad.get("score") is None:
                continue
            aid = ad["axis_id"]
            axes_by_id.setdefault(aid, []).append(ad["score"])

    axis_variances: dict[int, float] = {}
    for aid, scores in axes_by_id.items():
        if len(scores) < 2:
            continue
        mean = sum(scores) / len(scores)
        var = sum((s - mean) ** 2 for s in scores) / len(scores)
        axis_variances[aid] = var

    total_var = sum(axis_variances.values())
    if total_var > 0:
        for aid, var in axis_variances.items():
            contribution = var / total_var
            if contribution > 0.60:
                warnings.append(
                    f"Axis {aid} contributes {contribution:.1%} of cross-country "
                    f"score variance — may dominate composite implausibly"
                )

    return {
        "axis_variance_contributions": {
            aid: round(v / total_var, ROUND_PRECISION) if total_var > 0 else 0.0
            for aid, v in axis_variances.items()
        },
        "total_variance": round(total_var, ROUND_PRECISION),
        "sanity_warnings": warnings,
        "sanity_pass": len(warnings) == 0,
    }


REQUIRED_COMPOSITE_FIELDS: frozenset[str] = frozenset({
    "country",
    "country_name",
    "isi_composite",
    "composite_raw",
    "composite_adjusted",
    "classification",
    "axes_included",
    "axes_excluded",
    "confidence",
    "comparability_tier",
    "strict_comparability_tier",
    "severity_analysis",
    "structural_degradation_profile",
    "structural_class",
    "stability_analysis",
    "interpretation_flags",
    "interpretation_summary",
    "scope",
    "methodology_version",
    "warnings",
    "axes",
    "exclude_from_rankings",
    "ranking_partition",
})

REQUIRED_AXIS_FIELDS: frozenset[str] = frozenset({
    "country",
    "axis_id",
    "axis_slug",
    "score",
    "basis",
    "validity",
    "coverage",
    "source",
    "warnings",
    "channel_a_concentration",
    "channel_b_concentration",
    "data_quality_flags",
    "degradation_severity",
    "data_severity",
})


def enforce_output_integrity(
    composite_dict: dict[str, Any],
) -> list[str]:
    """Check required fields and TIER_4 invariants in a composite output.

    Returns a list of violation messages; an empty list means OK. Callers
    that hard-fail should raise ValueError on a non-empty list.
    """
    violations: list[str] = []
    country = composite_dict.get("country", "UNKNOWN")

    missing_composite = REQUIRED_COMPOSITE_FIELDS - set(composite_dict.keys())
    if missing_composite:
        violations.append(
            f"CompositeOutput({country}): missing required fields: "
            f"{sorted(missing_composite)}"
        )

    sev = composite_dict.get("severity_analysis", {})
    if isinstance(sev, dict):
        required_sev = {"total_severity", "mean_severity", "max_axis_severity",
                        "worst_axis", "severity_profile", "n_clean_axes",
                        "n_degraded_axes"}
        missing_sev = required_sev - set(sev.keys())
        if missing_sev:
            violations.append(
                f"CompositeOutput({country}): severity_analysis missing: "
                f"{sorted(missing_sev)}"
            )

    for ad in composite_dict.get("axes", []):
        axis_id = ad.get("axis_id", "?")
        missing_axis = REQUIRED_AXIS_FIELDS - set(ad.keys())
        if missing_axis:
            violations.append(
                f"CompositeOutput({country}), axis {axis_id}: missing required "
                f"fields: {sorted(missing_axis)}"
            )

    tier = composite_dict.get("strict_comparability_tier")
    if tier == "TIER_4":
        if composite_dict.get("composite_adjusted") is not None:
            violations.append(
                f"CompositeOutput({country}): TIER_4 but composite_adjusted "
                f"is not NULL — violates TIER_4 nullification invariant"
            )
        if not composite_dict.get("exclude_from_rankings"):
            violations.append(
                f"CompositeOutput({country}): TIER_4 but exclude_from_rankings "
                f"is not TRUE — violates ranking exclusion invariant"
            )

    return violations
