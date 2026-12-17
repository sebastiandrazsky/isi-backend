"""
Scenario simulation (scenario-v1) on top of the baseline ISI data.

No I/O and no randomness. Requests use the long-form snake_case axis keys,
mapped to isi.json keys through backend.constants. Composite and
classification use the same functions as the baseline endpoints.

The shift is multiplicative, not additive. For each axis:
    simulated_value = clamp(baseline_value * (1 + adjustment), 0.0, 1.0)
and simulated_composite = mean(simulated_axes). An adjustment of +0.10
means a 10% increase from baseline; the allowed range is [-0.20, +0.20].

Input (validated by Pydantic at the API layer):
    {
        "country": "SE",
        "adjustments": {
            "energy_external_supplier_concentration": -0.15,
            "defense_external_supplier_concentration": 0.10
        }
    }

Output (ScenarioResponse, validated before return):
    {
        "country": "SE",
        "baseline": { "composite": float, "rank": int, "classification": str,
                       "axes": { canonical_key: float } },
        "simulated": { ... same shape ... },
        "delta":     { "composite": float, "rank": int,
                       "axes": { canonical_key: float } },
        "meta": { "version": "scenario-v1", "timestamp": ISO8601, "bounds": { "min": -0.2, "max": 0.2 } }
    }
"""

from __future__ import annotations

import math
import os
import logging
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, Field, field_validator, model_validator

from backend.constants import (  # noqa: E402
    CANONICAL_AXIS_KEYS,
    CANONICAL_TO_ISI_KEY,
    EU27_CODES,
    ISI_AXIS_KEYS,
    ISI_KEY_TO_CANONICAL,
    MAX_ADJUSTMENT,
    NUM_AXES,
    ROUND_PRECISION,
    SCENARIO_VERSION,
    VALID_CANONICAL_KEYS,
)

from backend.methodology import (  # noqa: E402
    classify,
    compute_composite,
    get_classification_thresholds,
    get_default_classification,
)


# Kept for tests that import these names.
_CLASSIFICATION_THRESHOLDS: list[tuple[float, str]] = get_classification_thresholds()
_CLASSIFICATION_DEFAULT: str = get_default_classification()
VALID_CLASSIFICATIONS: frozenset[str] = frozenset(
    [label for _, label in _CLASSIFICATION_THRESHOLDS] + [_CLASSIFICATION_DEFAULT]
)


_logger = logging.getLogger("scenario")

SCENARIO_DEBUG = os.environ.get("SCENARIO_DEBUG", "0") == "1"

if SCENARIO_DEBUG:
    logging.basicConfig(level=logging.DEBUG, format="%(name)s %(message)s")
    _logger.setLevel(logging.DEBUG)


def _trace(msg: str) -> None:
    if SCENARIO_DEBUG:
        _logger.debug(msg)


class ScenarioRequest(BaseModel):
    """Request body for POST /scenario. Omitted adjustments mean no change."""

    country: str = Field(
        ...,
        min_length=2,
        max_length=2,
        description="2-letter ISO country code, uppercase, must be in EU-27",
    )
    adjustments: dict[str, float] = Field(
        default_factory=dict,
        description="Axis adjustments keyed by canonical axis key. "
                    "Values in [-0.20, +0.20]. Missing axes treated as 0.0.",
    )

    @field_validator("country")
    @classmethod
    def _validate_country(cls, v: str) -> str:
        v = v.strip().upper()
        if len(v) != 2 or not v.isalpha():
            raise ValueError(f"'country' must be a 2-letter ISO code. Got: '{v}'.")
        if v not in EU27_CODES:
            raise ValueError(
                f"Country '{v}' is not in the EU-27 dataset. "
                f"Valid: {sorted(EU27_CODES)}"
            )
        return v

    @model_validator(mode="after")
    def _validate_adjustments(self) -> ScenarioRequest:
        cleaned: dict[str, float] = {}
        for key, val in self.adjustments.items():
            if key not in VALID_CANONICAL_KEYS:
                raise ValueError(
                    f"Unknown axis key: '{key}'. "
                    f"Valid keys: {sorted(VALID_CANONICAL_KEYS)}"
                )
            if math.isnan(val) or math.isinf(val):
                raise ValueError(
                    f"Adjustment for '{key}' must be a finite number. Got: {val!r}."
                )
            if not (-MAX_ADJUSTMENT <= val <= MAX_ADJUSTMENT):
                raise ValueError(
                    f"Adjustment for '{key}' must be in "
                    f"[{-MAX_ADJUSTMENT}, {MAX_ADJUSTMENT}]. Got: {val}."
                )
            cleaned[key] = val
        self.adjustments = cleaned
        return self


class AxisScores(BaseModel):
    """All 6 axis scores, always present, always finite floats in [0, 1]."""
    financial_external_supplier_concentration: float
    energy_external_supplier_concentration: float
    technology_semiconductor_external_supplier_concentration: float
    defense_external_supplier_concentration: float
    critical_inputs_raw_materials_external_supplier_concentration: float
    logistics_freight_external_supplier_concentration: float

    @model_validator(mode="after")
    def _no_nan_or_missing(self) -> AxisScores:
        for key in CANONICAL_AXIS_KEYS:
            v = getattr(self, key)
            if v is None or math.isnan(v) or math.isinf(v):
                raise ValueError(f"Axis '{key}' must be a finite float, got {v!r}")
        return self


class AxisDeltas(BaseModel):
    """Per-axis delta (simulated - baseline). Always all 6 keys."""
    financial_external_supplier_concentration: float
    energy_external_supplier_concentration: float
    technology_semiconductor_external_supplier_concentration: float
    defense_external_supplier_concentration: float
    critical_inputs_raw_materials_external_supplier_concentration: float
    logistics_freight_external_supplier_concentration: float


class BaselineBlock(BaseModel):
    composite: float = Field(..., ge=0.0, le=1.0)
    rank: int = Field(..., ge=1)
    classification: str
    axes: AxisScores


class SimulatedBlock(BaseModel):
    composite: float = Field(..., ge=0.0, le=1.0)
    rank: int = Field(..., ge=1)
    classification: str
    axes: AxisScores


class DeltaBlock(BaseModel):
    composite: float
    rank: int
    axes: AxisDeltas


class MetaBlock(BaseModel):
    version: str = SCENARIO_VERSION
    timestamp: str
    bounds: dict[str, float] = Field(
        default_factory=lambda: {"min": -MAX_ADJUSTMENT, "max": MAX_ADJUSTMENT}
    )


class ScenarioResponse(BaseModel):
    """Response body for POST /scenario.

    baseline.axes and simulated.axes always carry all 6 keys, each a
    finite float.
    """
    country: str
    baseline: BaselineBlock
    simulated: SimulatedBlock
    delta: DeltaBlock
    meta: MetaBlock


def clamp(value: float, lo: float, hi: float) -> float:
    """Clamp value to [lo, hi]. NaN and Inf map to lo."""
    if math.isnan(value) or math.isinf(value):
        return lo
    return max(lo, min(hi, value))


def compute_rank(
    country_code: str,
    simulated_composite: float,
    all_baselines: list[dict[str, Any]],
) -> int:
    """Rank among all countries (1 = highest dependency).

    Inserts simulated composite for target country into the sorted
    baseline composites. Ties broken by country code alphabetically.
    """
    composites: list[tuple[float, str]] = []
    for entry in all_baselines:
        code = entry["country"]
        if code == country_code:
            composites.append((simulated_composite, code))
        else:
            composites.append((entry["isi_composite"], code))

    composites.sort(key=lambda x: (-x[0], x[1]))

    for i, (_, code) in enumerate(composites, 1):
        if code == country_code:
            return i

    return len(all_baselines)


def simulate(
    country_code: str,
    adjustments: dict[str, float],
    all_baselines: list[dict[str, Any]],
) -> ScenarioResponse:
    """Run a scenario simulation for one country.

    Args:
        country_code: Uppercase 2-letter ISO code (already validated).
        adjustments: {canonical_key: float}, factors in [-0.20, +0.20].
                     Missing axes default to 0.0.
                     Computation: simulated = clamp(baseline * (1 + adj), 0, 1)
        all_baselines: The countries[] array from isi.json.

    Returns:
        ScenarioResponse, validated by Pydantic.

    Raises:
        ValueError: country_code not found in baseline data.
        RuntimeError: baseline data is corrupt.
    """
    baseline_entry: dict[str, Any] | None = None
    for entry in all_baselines:
        if entry["country"] == country_code:
            baseline_entry = entry
            break

    if baseline_entry is None:
        raise ValueError(f"Country '{country_code}' not found in ISI baseline data.")

    _trace(f"simulate({country_code}) adjustments={adjustments}")

    baseline_isi_axes: dict[str, float] = {}
    simulated_isi_axes: dict[str, float] = {}
    baseline_canonical: dict[str, float] = {}
    simulated_canonical: dict[str, float] = {}
    delta_canonical: dict[str, float] = {}

    for canonical_key in CANONICAL_AXIS_KEYS:
        isi_key = CANONICAL_TO_ISI_KEY[canonical_key]

        raw = baseline_entry.get(isi_key)
        if raw is None or not isinstance(raw, (int, float)):
            raise RuntimeError(
                f"Baseline data corrupt: missing or non-numeric '{isi_key}' for {country_code}."
            )

        baseline_val = clamp(float(raw), 0.0, 1.0)
        adj = adjustments.get(canonical_key, 0.0)
        simulated_val = clamp(baseline_val * (1.0 + adj), 0.0, 1.0)

        _trace(f"  {canonical_key}: baseline={baseline_val:.8f} adj={adj:+.4f} simulated={simulated_val:.8f}")

        baseline_isi_axes[isi_key] = baseline_val
        simulated_isi_axes[isi_key] = simulated_val

        baseline_canonical[canonical_key] = round(baseline_val, ROUND_PRECISION)
        simulated_canonical[canonical_key] = round(simulated_val, ROUND_PRECISION)
        delta_canonical[canonical_key] = round(simulated_val - baseline_val, ROUND_PRECISION)

    baseline_composite = clamp(compute_composite(baseline_isi_axes), 0.0, 1.0)
    simulated_composite = clamp(compute_composite(simulated_isi_axes), 0.0, 1.0)

    _trace(f"  composite: baseline={baseline_composite:.10f} simulated={simulated_composite:.10f}")

    baseline_rank = compute_rank(country_code, baseline_composite, all_baselines)
    simulated_rank = compute_rank(country_code, simulated_composite, all_baselines)

    baseline_classification = classify(baseline_composite)
    simulated_classification = classify(simulated_composite)

    _trace(f"  classification: baseline={baseline_classification} simulated={simulated_classification}")
    _trace(f"  rank: baseline={baseline_rank} simulated={simulated_rank}")

    return ScenarioResponse(
        country=country_code,
        baseline=BaselineBlock(
            composite=round(baseline_composite, ROUND_PRECISION),
            rank=baseline_rank,
            classification=baseline_classification,
            axes=AxisScores(**baseline_canonical),
        ),
        simulated=SimulatedBlock(
            composite=round(simulated_composite, ROUND_PRECISION),
            rank=simulated_rank,
            classification=simulated_classification,
            axes=AxisScores(**simulated_canonical),
        ),
        delta=DeltaBlock(
            composite=round(simulated_composite - baseline_composite, ROUND_PRECISION),
            rank=simulated_rank - baseline_rank,
            axes=AxisDeltas(**delta_canonical),
        ),
        meta=MetaBlock(
            timestamp=datetime.now(UTC).isoformat(),
        ),
    )
