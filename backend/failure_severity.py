"""Severity levels for pipeline failures, used by enforcement, truth
resolution, export gating and observability."""

from __future__ import annotations

from enum import Enum
from typing import Any


class FailureSeverity(Enum):
    """Severity of a pipeline failure, lowest to highest.

    INFO          no action needed
    WARNING       logged, no enforcement
    ERROR         triggers enforcement
    CRITICAL      structural failure, may block export
    INVALIDATING  export is blocked
    """
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"
    CRITICAL = "CRITICAL"
    INVALIDATING = "INVALIDATING"


VALID_FAILURE_SEVERITIES = frozenset({
    FailureSeverity.INFO,
    FailureSeverity.WARNING,
    FailureSeverity.ERROR,
    FailureSeverity.CRITICAL,
    FailureSeverity.INVALIDATING,
})

SEVERITY_ORDER: dict[FailureSeverity, int] = {
    FailureSeverity.INFO: 0,
    FailureSeverity.WARNING: 1,
    FailureSeverity.ERROR: 2,
    FailureSeverity.CRITICAL: 3,
    FailureSeverity.INVALIDATING: 4,
}

# These must always produce an enforcement consequence.
CONSEQUENTIAL_SEVERITIES = frozenset({
    FailureSeverity.CRITICAL,
    FailureSeverity.INVALIDATING,
})

EXPORT_BLOCKING_SEVERITIES = frozenset({
    FailureSeverity.INVALIDATING,
})


def worst_severity(*severities: FailureSeverity) -> FailureSeverity:
    """Return the highest of the given severities.

    Raises ValueError if none are given.
    """
    if not severities:
        raise ValueError("worst_severity requires at least one severity")
    return max(severities, key=lambda s: SEVERITY_ORDER[s])


def severity_at_least(
    severity: FailureSeverity,
    threshold: FailureSeverity,
) -> bool:
    """Return True if severity >= threshold."""
    return SEVERITY_ORDER[severity] >= SEVERITY_ORDER[threshold]


def classify_layer_failure(
    layer_name: str,
    error: Exception | None = None,
    has_fallback_data: bool = False,
) -> FailureSeverity:
    """Classify a layer failure.

    The severity, governance and invariants layers always fail as CRITICAL.
    For other layers an error is ERROR, or WARNING if the layer still
    produced fallback data. No error gives INFO.
    """
    critical_layers = frozenset({
        "severity", "governance", "invariants",
    })

    if layer_name in critical_layers:
        return FailureSeverity.CRITICAL

    if error is not None and not has_fallback_data:
        return FailureSeverity.ERROR

    if error is not None and has_fallback_data:
        return FailureSeverity.WARNING

    return FailureSeverity.INFO


def severity_to_dict(severity: FailureSeverity) -> dict[str, Any]:
    """Serialize severity for export."""
    return {
        "level": severity.value,
        "ordinal": SEVERITY_ORDER[severity],
        "is_consequential": severity in CONSEQUENTIAL_SEVERITIES,
        "blocks_export": severity in EXPORT_BLOCKING_SEVERITIES,
    }
