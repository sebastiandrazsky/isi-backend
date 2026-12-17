"""Frozen record of one pipeline layer execution."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class LayerExecutionStatus(Enum):
    """Execution status of a pipeline layer.

    SUCCESS: ran to completion and produced all declared outputs.
    DEGRADED: ran but returned partial or fallback data.
    FAILED: raised, or produced no usable data.
    SKIPPED: not run because an upstream layer failed critically.
    """
    SUCCESS = "SUCCESS"
    DEGRADED = "DEGRADED"
    FAILED = "FAILED"
    SKIPPED = "SKIPPED"


VALID_EXECUTION_STATUSES = frozenset({
    LayerExecutionStatus.SUCCESS,
    LayerExecutionStatus.DEGRADED,
    LayerExecutionStatus.FAILED,
    LayerExecutionStatus.SKIPPED,
})


@dataclass(frozen=True)
class LayerResult:
    """Frozen result of a single pipeline layer execution.

    Attributes:
        layer_name: Name of the layer that produced this result.
        status: Execution status (SUCCESS/DEGRADED/FAILED/SKIPPED).
        data: Dict of produced key→value pairs (empty on FAILED/SKIPPED).
        warnings: Warning messages from execution.
        errors: Error messages from execution.
        timing_ms: Wall-clock execution time in milliseconds.
        version: Version tag for the layer's logic (for reproducibility).
    """
    layer_name: str
    status: LayerExecutionStatus
    data: dict[str, Any] = field(default_factory=dict)
    warnings: tuple[str, ...] = ()
    errors: tuple[str, ...] = ()
    timing_ms: float = 0.0
    version: str = "1.0.0"

    def __post_init__(self) -> None:
        if not isinstance(self.status, LayerExecutionStatus):
            raise TypeError(
                f"LayerResult.status must be LayerExecutionStatus, "
                f"got {type(self.status).__name__}"
            )
        if not isinstance(self.layer_name, str) or not self.layer_name:
            raise ValueError("LayerResult.layer_name must be a non-empty string")
        if not isinstance(self.data, dict):
            raise TypeError(
                f"LayerResult.data must be a dict, got {type(self.data).__name__}"
            )
        if not isinstance(self.warnings, tuple):
            raise TypeError(
                f"LayerResult.warnings must be a tuple, "
                f"got {type(self.warnings).__name__}"
            )
        if not isinstance(self.errors, tuple):
            raise TypeError(
                f"LayerResult.errors must be a tuple, "
                f"got {type(self.errors).__name__}"
            )
        if self.timing_ms < 0:
            raise ValueError(
                f"LayerResult.timing_ms must be >= 0, got {self.timing_ms}"
            )
        if self.status in (LayerExecutionStatus.FAILED, LayerExecutionStatus.SKIPPED):
            if self.data:
                raise ValueError(
                    f"LayerResult with status {self.status.value} must have "
                    f"empty data, but got keys: {sorted(self.data.keys())}"
                )
        if self.status == LayerExecutionStatus.SUCCESS and self.errors:
            raise ValueError(
                "LayerResult with status SUCCESS must have no errors"
            )

    @property
    def is_usable(self) -> bool:
        return self.status in (
            LayerExecutionStatus.SUCCESS,
            LayerExecutionStatus.DEGRADED,
        )

    @property
    def is_healthy(self) -> bool:
        return (
            self.status == LayerExecutionStatus.SUCCESS
            and not self.warnings
            and not self.errors
        )

    def to_dict(self) -> dict[str, Any]:
        """Summary for export and logs. Lists data keys, not values."""
        return {
            "layer_name": self.layer_name,
            "status": self.status.value,
            "data_keys": sorted(self.data.keys()),
            "n_warnings": len(self.warnings),
            "n_errors": len(self.errors),
            "warnings": list(self.warnings),
            "errors": list(self.errors),
            "timing_ms": self.timing_ms,
            "version": self.version,
            "is_usable": self.is_usable,
            "is_healthy": self.is_healthy,
        }
