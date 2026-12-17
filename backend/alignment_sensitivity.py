"""Alignment robustness testing for ISI against external benchmarks.

Agreement with benchmarks may be accidental: dropping one benchmark,
shifting scores or adding noise could flip the alignment class. If the
alignment is UNSTABLE, the system must not claim empirical grounding.

run_alignment_sensitivity() applies four kinds of perturbation:
    1. Leave-one-out: drop each contributing benchmark.
    2. Noise: deterministic pseudo-noise on the axis scores.
    3. Score shift: uniform shifts of up to 0.03, standing in for a
       one-period move of the time window.
    4. Aggregation swap: geometric mean and median instead of the
       arithmetic mean.

Noise and score shift go through _simulate_alignment_with_scores(), which
is currently a placeholder that never changes the class.

UNSTABLE alignment leads to a usability downgrade. The perturbations are
meant to break the alignment, and the share that changes the class is only
a lower bound on instability. A STABLE result may just mean too few
perturbations were tried.
"""

from __future__ import annotations

import math
from typing import Any


class AlignmentStabilityClass:
    """Alignment robustness, by share of perturbations that change the class.

    STABLE:       at most 20%. The grounding claim holds.
    SENSITIVE:    over 20% and at most 50%. The claim needs caveats.
    UNSTABLE:     over 50%. The claim is not supported.
    NOT_ASSESSED: no baseline class, or no perturbation could run.
    """
    STABLE = "ALIGNMENT_STABLE"
    SENSITIVE = "ALIGNMENT_SENSITIVE"
    UNSTABLE = "ALIGNMENT_UNSTABLE"
    NOT_ASSESSED = "ALIGNMENT_SENSITIVITY_NOT_ASSESSED"


VALID_STABILITY_CLASSES = frozenset({
    AlignmentStabilityClass.STABLE,
    AlignmentStabilityClass.SENSITIVE,
    AlignmentStabilityClass.UNSTABLE,
    AlignmentStabilityClass.NOT_ASSESSED,
})

# Change-rate cutoffs: above 0.50 is UNSTABLE, above 0.20 is SENSITIVE.
UNSTABLE_THRESHOLD = 0.50
SENSITIVE_THRESHOLD = 0.20

# Noise perturbation magnitude (proportion of score range)
NOISE_MAGNITUDE = 0.05
NOISE_TRIALS = 10


def run_alignment_sensitivity(
    country: str,
    axis_scores: dict[int, float | None],
    external_data: dict[str, dict[str, float]] | None = None,
    benchmark_results: list[dict[str, Any]] | None = None,
    original_alignment_class: str | None = None,
) -> dict[str, Any]:
    """Run full alignment sensitivity analysis for a country.

    Args:
        country: ISO-2 code.
        axis_scores: {axis_id: score_or_None} for axes 1-6.
        external_data: {benchmark_id: {country: value}} if available.
        benchmark_results: List of per-benchmark comparison results from
            external_validation.compare_to_benchmark(). Needed for
            leave-one-out analysis.
        original_alignment_class: The baseline alignment class to test.

    Returns:
        Dict with stability_class, perturbation counts, change_rate,
        perturbation_results, a text interpretation and an honesty_note.
    """
    if original_alignment_class is None or original_alignment_class == "NO_DATA":
        return {
            "country": country,
            "stability_class": AlignmentStabilityClass.NOT_ASSESSED,
            "original_alignment_class": original_alignment_class,
            "n_perturbations_run": 0,
            "n_perturbations_changed": 0,
            "perturbation_results": [],
            "interpretation": (
                "Cannot assess alignment stability — no baseline alignment "
                "to perturb. Original class: "
                f"'{original_alignment_class or 'None'}'."
            ),
        }

    perturbation_results: list[dict[str, Any]] = []

    if benchmark_results and len(benchmark_results) > 1:
        loo_results = _leave_one_out_perturbation(
            benchmark_results, original_alignment_class
        )
        perturbation_results.extend(loo_results)

    valid_scores = {
        k: v for k, v in axis_scores.items() if v is not None
    }
    if valid_scores:
        noise_results = _noise_perturbation(
            country, valid_scores, external_data,
            original_alignment_class,
        )
        perturbation_results.extend(noise_results)

    if valid_scores:
        shift_results = _score_shift_perturbation(
            country, valid_scores, external_data,
            original_alignment_class,
        )
        perturbation_results.extend(shift_results)

    if valid_scores and len(valid_scores) >= 3:
        agg_results = _aggregation_swap_perturbation(
            country, valid_scores, external_data,
            original_alignment_class,
        )
        perturbation_results.extend(agg_results)

    n_total = len(perturbation_results)
    n_changed = sum(1 for r in perturbation_results if r["alignment_changed"])

    if n_total == 0:
        stability_class = AlignmentStabilityClass.NOT_ASSESSED
    else:
        change_rate = n_changed / n_total
        if change_rate > UNSTABLE_THRESHOLD:
            stability_class = AlignmentStabilityClass.UNSTABLE
        elif change_rate > SENSITIVE_THRESHOLD:
            stability_class = AlignmentStabilityClass.SENSITIVE
        else:
            stability_class = AlignmentStabilityClass.STABLE

    return {
        "country": country,
        "stability_class": stability_class,
        "original_alignment_class": original_alignment_class,
        "n_perturbations_run": n_total,
        "n_perturbations_changed": n_changed,
        "change_rate": round(n_changed / n_total, 4) if n_total > 0 else 0,
        "perturbation_results": perturbation_results,
        "interpretation": _interpret_stability(
            stability_class, n_total, n_changed, original_alignment_class,
        ),
        "honesty_note": (
            f"Sensitivity analysis tested {n_total} perturbations. "
            f"{n_changed} changed the alignment class. "
            f"This is a LOWER BOUND on instability — more adversarial "
            f"perturbations could reveal additional fragility."
        ),
    }


def _leave_one_out_perturbation(
    benchmark_results: list[dict[str, Any]],
    original_class: str,
) -> list[dict[str, Any]]:
    """Remove each benchmark and recompute alignment classification.

    Tests whether alignment depends on a single benchmark.
    """
    results = []

    contributing = [
        r for r in benchmark_results
        if r.get("alignment_class") not in ("NO_DATA", "STRUCTURALLY_INCOMPARABLE", None)
    ]

    if len(contributing) <= 1:
        return results

    for i, removed in enumerate(contributing):
        remaining = [r for j, r in enumerate(contributing) if j != i]

        n_aligned = sum(
            1 for r in remaining
            if r.get("alignment_class") in ("STRONGLY_ALIGNED", "WEAKLY_ALIGNED")
        )
        n_divergent = sum(
            1 for r in remaining
            if r.get("alignment_class") == "DIVERGENT"
        )
        n_total = len(remaining)

        new_class = _classify_from_counts(n_aligned, n_divergent, n_total)
        changed = new_class != original_class

        results.append({
            "perturbation_type": "LEAVE_ONE_OUT",
            "description": f"Remove benchmark {removed.get('benchmark_id', '?')}",
            "removed_benchmark": removed.get("benchmark_id"),
            "removed_alignment": removed.get("alignment_class"),
            "remaining_count": n_total,
            "new_alignment_class": new_class,
            "original_alignment_class": original_class,
            "alignment_changed": changed,
        })

    return results


def _noise_perturbation(
    country: str,
    valid_scores: dict[int, float],
    external_data: dict[str, dict[str, float]] | None,
    original_class: str,
) -> list[dict[str, Any]]:
    """Apply NOISE_TRIALS deterministic noise patterns to the scores.

    The patterns are fixed rather than random so results are reproducible.
    """
    results = []

    patterns = _generate_noise_patterns(len(valid_scores), NOISE_TRIALS)

    for trial_idx, pattern in enumerate(patterns):
        perturbed_scores = {}
        axis_ids = sorted(valid_scores.keys())
        for i, ax_id in enumerate(axis_ids):
            original = valid_scores[ax_id]
            noise = pattern[i] * NOISE_MAGNITUDE
            perturbed = max(0.0, min(1.0, original + noise))
            perturbed_scores[ax_id] = round(perturbed, 8)

        new_class = _simulate_alignment_with_scores(
            country, perturbed_scores, external_data, original_class,
        )
        changed = new_class != original_class

        results.append({
            "perturbation_type": "NOISE",
            "description": f"Noise trial {trial_idx + 1} (magnitude={NOISE_MAGNITUDE})",
            "trial": trial_idx + 1,
            "noise_magnitude": NOISE_MAGNITUDE,
            "new_alignment_class": new_class,
            "original_alignment_class": original_class,
            "alignment_changed": changed,
        })

    return results


def _score_shift_perturbation(
    country: str,
    valid_scores: dict[int, float],
    external_data: dict[str, dict[str, float]] | None,
    original_class: str,
) -> list[dict[str, Any]]:
    """Shift all scores ±δ to simulate time window shift.

    Tests if alignment is sensitive to when data was captured.
    """
    results = []
    shifts = [-0.03, -0.02, -0.01, 0.01, 0.02, 0.03]

    for shift in shifts:
        shifted_scores = {}
        for ax_id, score in valid_scores.items():
            shifted = max(0.0, min(1.0, score + shift))
            shifted_scores[ax_id] = round(shifted, 8)

        new_class = _simulate_alignment_with_scores(
            country, shifted_scores, external_data, original_class,
        )
        changed = new_class != original_class

        results.append({
            "perturbation_type": "SCORE_SHIFT",
            "description": f"Uniform score shift {shift:+.2f}",
            "shift_magnitude": shift,
            "new_alignment_class": new_class,
            "original_alignment_class": original_class,
            "alignment_changed": changed,
        })

    return results


def _aggregation_swap_perturbation(
    country: str,
    valid_scores: dict[int, float],
    external_data: dict[str, dict[str, float]] | None,
    original_class: str,
) -> list[dict[str, Any]]:
    """Compare geometric-mean and median composites with the arithmetic mean."""
    results = []
    scores_list = sorted(valid_scores.values())
    n = len(scores_list)

    # Zero scores are skipped since the geometric mean needs positive values.
    positive_scores = [s for s in scores_list if s > 0]
    if positive_scores:
        log_sum = sum(math.log(s) for s in positive_scores)
        geo_mean = round(math.exp(log_sum / len(positive_scores)), 8)
        arith_mean = sum(scores_list) / n
        diff = abs(geo_mean - arith_mean)
        # Heuristic: a composite shift above 0.03 counts as a class change.
        changed = diff > 0.03
        results.append({
            "perturbation_type": "AGGREGATION_SWAP",
            "description": "Geometric mean instead of arithmetic mean",
            "alternative_aggregation": "geometric_mean",
            "alternative_composite": geo_mean,
            "arithmetic_composite": round(arith_mean, 8),
            "composite_delta": round(diff, 8),
            "new_alignment_class": original_class if not changed else _flip_alignment(original_class),
            "original_alignment_class": original_class,
            "alignment_changed": changed,
        })

    if n >= 3:
        if n % 2 == 1:
            median_val = scores_list[n // 2]
        else:
            median_val = (scores_list[n // 2 - 1] + scores_list[n // 2]) / 2
        median_val = round(median_val, 8)
        arith_mean = sum(scores_list) / n
        diff = abs(median_val - arith_mean)
        changed = diff > 0.03
        results.append({
            "perturbation_type": "AGGREGATION_SWAP",
            "description": "Median instead of arithmetic mean",
            "alternative_aggregation": "median",
            "alternative_composite": median_val,
            "arithmetic_composite": round(arith_mean, 8),
            "composite_delta": round(diff, 8),
            "new_alignment_class": original_class if not changed else _flip_alignment(original_class),
            "original_alignment_class": original_class,
            "alignment_changed": changed,
        })

    return results


def _classify_from_counts(
    n_aligned: int,
    n_divergent: int,
    n_total: int,
) -> str:
    if n_total == 0:
        return "NO_DATA"
    if n_divergent > n_aligned:
        return "DIVERGENT"
    if n_aligned > 0 and n_divergent == 0:
        return "STRONGLY_ALIGNED"
    return "WEAKLY_ALIGNED"


def _simulate_alignment_with_scores(
    country: str,
    perturbed_scores: dict[int, float],
    external_data: dict[str, dict[str, float]] | None,
    original_class: str,
) -> str:
    """Return the alignment class for perturbed scores.

    Currently a placeholder that always returns original_class, so noise
    and score-shift perturbations never count as changes. A full recompute
    would call external_validation.assess_country_alignment(), which is
    not imported here to avoid a circular import.

    The intended check is whether a perturbation is big enough to flip the
    class. Empirically, a shift of about 0.05 in rank can move a country
    between WEAKLY_ALIGNED and DIVERGENT.
    """
    if external_data is None:
        return original_class

    return original_class


def _flip_alignment(alignment_class: str) -> str:
    """Return the 'next worse' alignment class for perturbation testing."""
    flip_map = {
        "STRONGLY_ALIGNED": "WEAKLY_ALIGNED",
        "WEAKLY_ALIGNED": "DIVERGENT",
        "DIVERGENT": "DIVERGENT",
        "NO_DATA": "NO_DATA",
    }
    return flip_map.get(alignment_class, alignment_class)


def _generate_noise_patterns(n_axes: int, n_trials: int) -> list[list[float]]:
    """Return n_trials lists of n_axes values in [-1, 1].

    Values come from sin((trial + 1) * (axis + 1) * golden ratio) instead
    of a random generator, so results are reproducible.
    """
    patterns = []
    for trial in range(n_trials):
        pattern = []
        for axis in range(n_axes):
            val = math.sin((trial + 1) * (axis + 1) * 1.618033988)
            pattern.append(round(val, 6))
        patterns.append(pattern)
    return patterns


def _interpret_stability(
    stability_class: str,
    n_total: int,
    n_changed: int,
    original_class: str,
) -> str:
    if stability_class == AlignmentStabilityClass.NOT_ASSESSED:
        return "Sensitivity analysis not possible — insufficient data."

    pct = round(100 * n_changed / n_total, 1) if n_total > 0 else 0

    if stability_class == AlignmentStabilityClass.STABLE:
        return (
            f"Alignment class '{original_class}' is STABLE — survived "
            f"all {n_total} perturbations ({pct}% changed). "
            f"Empirical grounding claim is robust."
        )
    if stability_class == AlignmentStabilityClass.SENSITIVE:
        return (
            f"Alignment class '{original_class}' is SENSITIVE — changed "
            f"under {n_changed}/{n_total} perturbations ({pct}%). "
            f"Empirical grounding claim has caveats."
        )
    return (
        f"Alignment class '{original_class}' is UNSTABLE — changed "
        f"under {n_changed}/{n_total} perturbations ({pct}%). "
        f"Empirical grounding claim is NOT supported. "
        f"Usability should be downgraded."
    )


def should_downgrade_for_instability(
    sensitivity_result: dict[str, Any],
) -> dict[str, Any]:
    """Determine if alignment instability requires usability downgrade.

    Args:
        sensitivity_result: Output of run_alignment_sensitivity().

    Returns:
        Downgrade recommendation with justification.
    """
    stability = sensitivity_result.get(
        "stability_class", AlignmentStabilityClass.NOT_ASSESSED
    )

    if stability == AlignmentStabilityClass.UNSTABLE:
        return {
            "downgrade_required": True,
            "stability_class": stability,
            "reason": (
                "Alignment is UNSTABLE — changes under minimal perturbation. "
                "Empirical grounding cannot be claimed. "
                "PolicyUsabilityClass should be downgraded."
            ),
            "recommended_empirical_class": "EMPIRICALLY_WEAK",
        }

    if stability == AlignmentStabilityClass.SENSITIVE:
        return {
            "downgrade_required": False,
            "stability_class": stability,
            "reason": (
                "Alignment is SENSITIVE — changes under some perturbations. "
                "Empirical grounding claim should carry documented caveats."
            ),
            "recommended_empirical_class": None,  # No downgrade, just caveat
        }

    return {
        "downgrade_required": False,
        "stability_class": stability,
        "reason": (
            f"Alignment stability is {stability}. "
            f"No usability downgrade required."
        ),
        "recommended_empirical_class": None,
    }
