"""Deterministic hashes of ISI snapshot computations.

Hash inputs are plain key=value text that includes every value affecting
the computation, so a mismatched hash can be debugged by diffing inputs.
"""

from __future__ import annotations

import hashlib

from backend.constants import ROUND_PRECISION


def canonical_float(value: float) -> str:
    """Format a rounded float as a canonical string for hashing.

    Fixed-point with exactly ROUND_PRECISION decimals: no scientific
    notation, trailing zeros kept, locale-independent.

    Examples (ROUND_PRECISION=8):
        canonical_float(0.5)        → "0.50000000"
        canonical_float(0.11646504) → "0.11646504"
        canonical_float(1.0)        → "1.00000000"
        canonical_float(0.0)        → "0.00000000"

    canonical_float(round(x, ROUND_PRECISION)) gives the same output on
    CPython 3.10 to 3.14. Float formatting there is correctly rounded by the
    same dtoa code, and a double holds 15 or more significant digits, so an
    8-decimal value in [0, 1] formats back to the same digits.
    """
    return f"{value:.{ROUND_PRECISION}f}"


def compute_country_hash(
    country_code: str,
    year: int,
    methodology_version: str,
    axis_scores: dict[str, float],
    composite: float,
    data_window: str,
    methodology_params: dict,
) -> str:
    """Compute the SHA-256 hash of a country's snapshot computation.

    All floats must already be rounded to ROUND_PRECISION.

    Args:
        country_code: 2-letter ISO code (e.g., "SE").
        year: Reference year (e.g., 2024).
        methodology_version: Registry version (e.g., "v1.0").
        axis_scores: {axis_slug: rounded_score}.
        composite: Rounded composite score.
        data_window: Data reference window string (e.g., "2022–2024").
        methodology_params: Full methodology entry from registry.

    Returns:
        SHA-256 hex digest (64 characters).

    The hash input is UTF-8 text, one key=value field per line with a final
    newline. Axis keys are sorted alphabetically and thresholds by descending
    value, so the result does not depend on input order.
    """
    axis_slugs = sorted(axis_scores.keys())

    parts = [
        f"country={country_code}",
        f"year={year}",
        f"methodology={methodology_version}",
        f"data_window={data_window}",
    ]

    for slug in axis_slugs:
        parts.append(f"axis.{slug}={canonical_float(axis_scores[slug])}")

    parts.append(f"composite={canonical_float(composite)}")
    parts.append(f"aggregation_rule={methodology_params['aggregation_rule']}")

    weights = methodology_params["axis_weights"]
    for slug in axis_slugs:
        parts.append(f"weight.{slug}={canonical_float(weights[slug])}")

    thresholds = methodology_params["classification_thresholds"]
    for threshold_entry in sorted(thresholds, key=lambda t: -t[0]):
        parts.append(f"threshold={canonical_float(threshold_entry[0])}:{threshold_entry[1]}")

    parts.append(f"default_classification={methodology_params['default_classification']}")

    hash_input = "\n".join(parts) + "\n"
    return hashlib.sha256(hash_input.encode("utf-8")).hexdigest()


def compute_snapshot_hash(country_hashes: dict[str, str]) -> str:
    """Compute the snapshot-level hash from all per-country hashes.

    Args:
        country_hashes: {country_code: hex_hash}. Must not be empty.

    Returns:
        SHA-256 hex digest of "code=hash" lines in alphabetical country order.
    """
    if not country_hashes:
        raise ValueError("country_hashes is empty")

    parts = []
    for code in sorted(country_hashes.keys()):
        parts.append(f"{code}={country_hashes[code]}")

    hash_input = "\n".join(parts) + "\n"
    return hashlib.sha256(hash_input.encode("utf-8")).hexdigest()
