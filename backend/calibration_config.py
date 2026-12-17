"""Versioned weights for dominant-constraint scoring in epistemic_arbiter.

The hand-tuned heuristic weights below have never been validated, so this
module lets an offline-fitted config replace them. Weights are fixed at
runtime, with no online learning. Until a fitted config is loaded, the
arbiter uses the heuristic weights. The CALIBRATION_LOCK invariant
(ARB-005) checks that every arbiter verdict used the active config's
version and weights.
"""

from __future__ import annotations

from typing import Any


class CalibrationMode:
    """Where the active weights came from.

    HEURISTIC_DEFAULT: hand-tuned defaults; no fitting was done.
    FITTED: produced by offline fitting against labeled data. Requires
        method != 'manual_heuristic' and dataset != 'none'.
    """
    HEURISTIC_DEFAULT = "HEURISTIC_DEFAULT"
    FITTED = "FITTED"


# Calibration changes the weights, never the feature set.
DOMINANCE_FEATURES: tuple[str, ...] = (
    "severity",          # ARBITER_STATUS_ORDER level of the reason
    "claims_forbidden",  # Number of claim categories this source forbids
    "primary_path",      # 1 if source is on primary decision path, else 0
    "recurrence",        # Number of times this source appears in reasons
)

FEATURE_DESCRIPTIONS: dict[str, str] = {
    "severity": (
        "Maps to ARBITER_STATUS_ORDER: VALID=0, RESTRICTED=1, "
        "FLAGGED=2, SUPPRESSED=3, BLOCKED=4."
    ),
    "claims_forbidden": (
        "Number of outward-facing claim categories this reason's "
        "source directly forbids (0-5)."
    ),
    "primary_path": (
        "Binary: 1 if source is truth_resolution, governance, or "
        "runtime_status (primary epistemic decision path); 0 otherwise."
    ),
    "recurrence": (
        "Count of how many times this source appears across all "
        "arbiter reasons. Higher recurrence = more pervasive constraint."
    ),
}


HEURISTIC_WEIGHTS: dict[str, float] = {
    "severity": 3.0,
    "claims_forbidden": 2.0,
    "primary_path": 1.0,
    "recurrence": 0.0,  # Not used in heuristic mode
}

HEURISTIC_VERSION = "heuristic-v1"


class CalibrationConfig:
    """Calibration weights plus provenance metadata, read-only once built.

    The arbiter must not change calibration at runtime.
    """

    __slots__ = (
        "_version", "_weights", "_method", "_dataset",
        "_timestamp", "_notes", "_frozen", "_mode",
    )

    def __init__(
        self,
        *,
        version: str,
        weights: dict[str, float],
        method: str = "manual_heuristic",
        dataset: str = "none",
        timestamp: str = "unknown",
        notes: str = "",
    ) -> None:
        required = set(DOMINANCE_FEATURES)
        provided = set(weights.keys())
        if provided != required:
            missing = required - provided
            extra = provided - required
            raise ValueError(
                f"CalibrationConfig weight keys must match DOMINANCE_FEATURES. "
                f"Missing: {missing}, Extra: {extra}"
            )

        for feature, w in weights.items():
            if not isinstance(w, (int, float)) or w < 0:
                raise ValueError(
                    f"Weight for '{feature}' must be non-negative number, "
                    f"got {w!r}."
                )

        self._version = version
        self._weights = dict(weights)  # defensive copy
        self._method = method
        self._dataset = dataset
        self._timestamp = timestamp
        self._notes = notes
        # Mode is determined by actual metadata, not by declaration
        self._mode = (
            CalibrationMode.FITTED
            if method != "manual_heuristic" and dataset != "none"
            else CalibrationMode.HEURISTIC_DEFAULT
        )
        self._frozen = True

    @property
    def version(self) -> str:
        return self._version

    @property
    def weights(self) -> dict[str, float]:
        return dict(self._weights)  # always return copy

    @property
    def method(self) -> str:
        return self._method

    @property
    def dataset(self) -> str:
        return self._dataset

    @property
    def timestamp(self) -> str:
        return self._timestamp

    @property
    def notes(self) -> str:
        return self._notes

    @property
    def mode(self) -> str:
        """Return calibration mode: HEURISTIC_DEFAULT or FITTED."""
        return self._mode

    def is_fitted(self) -> bool:
        """True only if weights were produced by offline fitting.

        Requires: method != 'manual_heuristic' AND dataset != 'none'.
        """
        return self._mode == CalibrationMode.FITTED

    def weight(self, feature: str) -> float:
        if feature not in self._weights:
            raise KeyError(
                f"Unknown feature '{feature}'. "
                f"Valid features: {sorted(self._weights.keys())}"
            )
        return self._weights[feature]

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self._version,
            "weights": dict(self._weights),
            "method": self._method,
            "dataset": self._dataset,
            "timestamp": self._timestamp,
            "notes": self._notes,
            "features": list(DOMINANCE_FEATURES),
            "calibration_mode": self._mode,
            "calibration_artifact_present": self.is_fitted(),
        }

    def __repr__(self) -> str:
        return (
            f"CalibrationConfig(version={self._version!r}, "
            f"weights={self._weights!r}, method={self._method!r})"
        )


DEFAULT_CALIBRATION = CalibrationConfig(
    version=HEURISTIC_VERSION,
    weights=HEURISTIC_WEIGHTS,
    method="manual_heuristic",
    dataset="none",
    timestamp="2026-03-27",
    notes=(
        "Hand-tuned heuristic weights. "
        "severity=3, claims_forbidden=2, primary_path=1, recurrence=0. "
        "These are heuristic defaults — not fitted to data."
    ),
)


_active_config: CalibrationConfig = DEFAULT_CALIBRATION


def get_active_calibration() -> CalibrationConfig:
    """Return the active calibration config.

    This is the heuristic default unless load_calibration() was called.
    config.mode says whether the weights were fitted.
    """
    return _active_config


def load_calibration(config: CalibrationConfig) -> None:
    """Set the active calibration config.

    Call once at startup, never from inside the pipeline. The arbiter
    reads whatever was loaded through get_active_calibration().

    Args:
        config: A validated CalibrationConfig instance.
    """
    global _active_config
    if not isinstance(config, CalibrationConfig):
        raise TypeError(
            f"Expected CalibrationConfig, got {type(config).__name__}."
        )
    _active_config = config


def reset_to_heuristic() -> None:
    """Reset active calibration to the heuristic default.

    Used in testing and as the fallback path.
    """
    global _active_config
    _active_config = DEFAULT_CALIBRATION


# Schemas for offline calibration. The fitting itself runs outside the pipeline.

CALIBRATION_DATA_SCHEMA: dict[str, str] = {
    "country": "ISO-2 country code",
    "reason_source": "Source module that produced the reason",
    "reason_decision": "Arbiter decision (VALID/RESTRICTED/FLAGGED/SUPPRESSED/BLOCKED)",
    "n_claims_forbidden": "Number of claim categories forbidden by this source",
    "is_primary_path": "Boolean: source is on primary decision path",
    "n_recurrence": "Number of times this source appears in reasons",
    "was_true_bottleneck": "Boolean: expert label — was this the actual dominant bottleneck?",
}

CALIBRATION_OBJECTIVE: str = (
    "Minimize binary cross-entropy between the model's predicted dominant "
    "constraint (argmax of dominance scores) and the expert-labeled "
    "'was_true_bottleneck' field. The optimization is convex in the "
    "weight space when features are non-negative."
)

CALIBRATION_OUTPUT_FORMAT: dict[str, str] = {
    "version": "Semantic version string (e.g. 'calibrated-v1')",
    "weights": "Dict[str, float] mapping feature names to calibrated weights",
    "method": "Optimization method used (e.g. 'logistic_regression')",
    "dataset": "Description of training dataset",
    "timestamp": "ISO-8601 timestamp of calibration run",
    "notes": "Free-text notes about calibration quality",
}
