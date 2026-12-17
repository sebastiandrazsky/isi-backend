"""Output dependency graph: which axes each output type depends on.

An axis failure only affects outputs that declare a dependency on that
axis. Without the graph, a failure would either take down every output or
let invalid ones through. The graph is static.
"""

from __future__ import annotations

from typing import Any


class OutputType:
    RANKING = "ranking"
    COMPOSITE = "composite"
    AXIS_INSIGHT = "axis_insight"
    POLICY_CLAIM = "policy_claim"
    COMPARISON = "comparison"
    COUNTRY_ORDERING = "country_ordering"
    AXIS_SCORE = "axis_score"


VALID_OUTPUT_TYPES = frozenset({
    OutputType.RANKING,
    OutputType.COMPOSITE,
    OutputType.AXIS_INSIGHT,
    OutputType.POLICY_CLAIM,
    OutputType.COMPARISON,
    OutputType.COUNTRY_ORDERING,
    OutputType.AXIS_SCORE,
})


# An output is only affected by failures in its declared dependencies.
OUTPUT_DEPENDENCIES: dict[str, frozenset[int]] = {
    # Ranking requires the composite, which requires all axes
    OutputType.RANKING: frozenset({1, 2, 3, 4, 5, 6}),

    OutputType.COMPOSITE: frozenset({1, 2, 3, 4, 5, 6}),

    # Per-axis insight depends only on its own axis
    OutputType.AXIS_INSIGHT: frozenset(),  # resolved per-axis at query time

    # Policy claims require composite + governance (all axes)
    OutputType.POLICY_CLAIM: frozenset({1, 2, 3, 4, 5, 6}),

    # Comparison requires composite (all axes)
    OutputType.COMPARISON: frozenset({1, 2, 3, 4, 5, 6}),

    # Country ordering requires ranking (all axes)
    OutputType.COUNTRY_ORDERING: frozenset({1, 2, 3, 4, 5, 6}),

    # Axis score depends only on its own axis
    OutputType.AXIS_SCORE: frozenset(),  # resolved per-axis at query time
}


def get_axis_insight_dependencies(axis_id: int) -> frozenset[int]:
    """Return the dependencies of one axis insight: only its own axis.

    This is what isolates faults: an axis 3 failure cannot affect the
    axis 1 insight.

    Args:
        axis_id: The axis (1–6).
    """
    if not 1 <= axis_id <= 6:
        raise ValueError(f"Invalid axis_id: {axis_id}. Must be 1–6.")
    return frozenset({axis_id})


def get_output_dependencies(
    output_type: str,
    axis_id: int | None = None,
) -> frozenset[int]:
    """Get the axis dependencies for a given output type.

    Args:
        output_type: One of VALID_OUTPUT_TYPES.
        axis_id: Required for AXIS_INSIGHT and AXIS_SCORE (specifies which axis).

    Returns:
        Set of axis IDs (1–6) that this output depends on.

    Raises:
        ValueError: If output_type is invalid or axis_id missing when required.
    """
    if output_type not in VALID_OUTPUT_TYPES:
        raise ValueError(f"Unknown output type: {output_type}")

    if output_type in (OutputType.AXIS_INSIGHT, OutputType.AXIS_SCORE):
        if axis_id is None:
            raise ValueError(
                f"{output_type} requires axis_id to determine dependencies."
            )
        return get_axis_insight_dependencies(axis_id)

    return OUTPUT_DEPENDENCIES[output_type]


def is_output_affected(
    output_type: str,
    failed_axes: set[int],
    axis_id: int | None = None,
) -> bool:
    """Return True if at least one of the output's dependencies has failed.

    Args:
        output_type: The output type to check.
        failed_axes: Set of axis IDs that have failed.
        axis_id: Required for per-axis outputs.
    """
    deps = get_output_dependencies(output_type, axis_id=axis_id)
    return bool(deps & failed_axes)


def compute_affected_outputs(
    failed_axes: set[int],
) -> dict[str, Any]:
    """Compute which outputs are affected by a set of axis failures.

    Args:
        failed_axes: Set of axis IDs that have failed.

    Returns:
        Dict with affected_outputs and unaffected_outputs (global output
        types plus axis_insight_<n> and axis_score_<n>) and per-axis detail.
    """
    if not failed_axes:
        return {
            "affected_outputs": [],
            "unaffected_outputs": sorted(VALID_OUTPUT_TYPES),
            "n_affected": 0,
            "n_unaffected": len(VALID_OUTPUT_TYPES),
            "failed_axes": sorted(failed_axes),
            "per_axis_insights": {
                ax: {"affected": False} for ax in range(1, 7)
            },
            "honesty_note": "No axis failures — all outputs valid.",
        }

    affected: list[str] = []
    unaffected: list[str] = []

    for otype in sorted(VALID_OUTPUT_TYPES):
        if otype in (OutputType.AXIS_INSIGHT, OutputType.AXIS_SCORE):
            continue  # handled per-axis below
        if is_output_affected(otype, failed_axes):
            affected.append(otype)
        else:
            unaffected.append(otype)

    per_axis: dict[int, dict[str, Any]] = {}
    for ax in range(1, 7):
        ax_affected = ax in failed_axes
        per_axis[ax] = {
            "affected": ax_affected,
            "insight_valid": not ax_affected,
            "score_valid": not ax_affected,
        }
        if ax_affected:
            affected.append(f"axis_insight_{ax}")
            affected.append(f"axis_score_{ax}")
        else:
            unaffected.append(f"axis_insight_{ax}")
            unaffected.append(f"axis_score_{ax}")

    return {
        "affected_outputs": sorted(set(affected)),
        "unaffected_outputs": sorted(set(unaffected)),
        "n_affected": len(affected),
        "n_unaffected": len(unaffected),
        "failed_axes": sorted(failed_axes),
        "per_axis_insights": per_axis,
        "honesty_note": (
            f"Fault isolation: {len(failed_axes)} axis failure(s) "
            f"(axes {sorted(failed_axes)}). "
            f"{len(affected)} output(s) affected, "
            f"{len(unaffected)} output(s) survive. "
            f"Unaffected outputs remain valid and publishable."
        ),
    }


def get_composite_weight_threshold() -> float:
    """Return the weight threshold for composite suppression.

    If the failed axes carry more than this share of total weight, the
    composite is suppressed. Otherwise it is degraded, with caveats naming
    the missing axes.

    Returns:
        Weight threshold (fraction of total weight).
    """
    return 0.50  # Suppress composite if >50% of weight is invalid


def should_suppress_composite(
    failed_axes: set[int],
    axis_weights: dict[int, float] | None = None,
) -> dict[str, Any]:
    """Determine whether composite should be suppressed or degraded.

    FI-004: suppress the composite only if the failed weight exceeds the
    threshold. Otherwise degrade it rather than remove it.

    Args:
        failed_axes: Set of failed axis IDs.
        axis_weights: Optional weight per axis (default: equal weights).

    Returns:
        Decision with suppress/degrade and reasoning.
    """
    if not failed_axes:
        return {
            "action": "VALID",
            "suppress": False,
            "degrade": False,
            "failed_weight": 0.0,
            "threshold": get_composite_weight_threshold(),
            "reasoning": "No axis failures — composite valid.",
        }

    if axis_weights is None:
        axis_weights = {ax: 1.0 / 6 for ax in range(1, 7)}

    total_weight = sum(axis_weights.values())
    failed_weight = sum(
        axis_weights.get(ax, 0.0) for ax in failed_axes
    )

    if total_weight == 0:
        frac = 1.0
    else:
        frac = failed_weight / total_weight

    threshold = get_composite_weight_threshold()

    if frac > threshold:
        return {
            "action": "SUPPRESS",
            "suppress": True,
            "degrade": False,
            "failed_weight": round(frac, 4),
            "threshold": threshold,
            "failed_axes": sorted(failed_axes),
            "reasoning": (
                f"Failed axis weight {frac:.2%} exceeds threshold "
                f"{threshold:.0%}. Composite suppressed."
            ),
        }
    else:
        return {
            "action": "DEGRADE",
            "suppress": False,
            "degrade": True,
            "failed_weight": round(frac, 4),
            "threshold": threshold,
            "failed_axes": sorted(failed_axes),
            "reasoning": (
                f"Failed axis weight {frac:.2%} below threshold "
                f"{threshold:.0%}. Composite degraded with caveats, "
                f"not suppressed. Axes {sorted(failed_axes)} excluded."
            ),
        }
