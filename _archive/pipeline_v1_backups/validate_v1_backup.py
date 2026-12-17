"""
pipeline.validate: structural validation for ISI datasets.

No dataset enters ISI computation without passing every check here. Checks
are strict: they never fall back silently, interpolate, guess missing values
or downgrade errors to warnings.

Each check returns a ValidationResult with a status (PASS, FAIL or WARNING),
errors, warnings and the details behind the decision.
"""

from __future__ import annotations

from typing import Any

from pipeline.config import (
    AGGREGATE_PARTNER_NAMES,
    AGGREGATE_PARTNER_ISO2,
    MIN_PARTNER_COUNT_MAJOR,
    MIN_PARTNER_COUNT_SMALL,
    MIN_PARTNER_COUNT_ABSOLUTE,
    MAJOR_ECONOMY_ISO2,
    MIN_MAJOR_PARTNERS_PRESENT,
    EXTREME_CONCENTRATION_THRESHOLD,
    MAJOR_REPORTER_ISO2,
)
from pipeline.schema import BilateralDataset, BilateralRecord


class ValidationResult:
    __slots__ = ("check_name", "status", "errors", "warnings", "details")

    def __init__(self, check_name: str):
        self.check_name = check_name
        self.status: str = "PASS"
        self.errors: list[str] = []
        self.warnings: list[str] = []
        self.details: dict[str, Any] = {}

    def fail(self, message: str) -> "ValidationResult":
        self.status = "FAIL"
        self.errors.append(message)
        return self

    def warn(self, message: str) -> "ValidationResult":
        if self.status == "PASS":
            self.status = "WARNING"
        self.warnings.append(message)
        return self

    @property
    def passed(self) -> bool:
        return self.status in ("PASS", "WARNING")

    def to_dict(self) -> dict[str, Any]:
        return {
            "check": self.check_name,
            "status": self.status,
            "errors": self.errors,
            "warnings": self.warnings,
            "details": self.details,
        }


def check_partner_count(dataset: BilateralDataset) -> ValidationResult:
    """Partner count must meet the minimum threshold.

    Major economies (G7 + large):  ≥ 20 partners
    Other economies:               ≥ 10 partners
    Absolute minimum:              ≥ 3 partners

    HHI over fewer than 3 partners is meaningless, and even over 5 it
    captures only the visible part of the distribution.
    """
    result = ValidationResult("partner_count_check")
    n = dataset.n_partners
    result.details = {"n_partners": n, "reporter": dataset.reporter}

    if n < MIN_PARTNER_COUNT_ABSOLUTE:
        return result.fail(
            f"ERROR_INCOMPLETE_DISTRIBUTION: {dataset.reporter} has only "
            f"{n} partners (minimum {MIN_PARTNER_COUNT_ABSOLUTE}). "
            f"Distribution is structurally incomplete."
        )

    threshold = (
        MIN_PARTNER_COUNT_MAJOR
        if dataset.reporter in MAJOR_REPORTER_ISO2
        else MIN_PARTNER_COUNT_SMALL
    )
    result.details["threshold"] = threshold

    if n < threshold:
        return result.fail(
            f"ERROR_INCOMPLETE_DISTRIBUTION: {dataset.reporter} has {n} "
            f"partners (expected ≥{threshold} for "
            f"{'major' if dataset.reporter in MAJOR_REPORTER_ISO2 else 'small'} "
            f"economy). Distribution is truncated."
        )

    return result


def check_aggregate_detection(dataset: BilateralDataset) -> ValidationResult:
    """Reject rows with aggregate or unspecified partners.

    Aggregates like "World", "Other" or "Not Specified" are not bilateral
    partners. Their presence means the distribution is not fully
    disaggregated, which biases concentration measures.
    """
    result = ValidationResult("aggregate_detection")
    found_aggregates: list[dict[str, Any]] = []

    for r in dataset.records:
        is_name_agg = r.partner in AGGREGATE_PARTNER_NAMES
        is_code_agg = r.partner in AGGREGATE_PARTNER_ISO2
        if is_name_agg or is_code_agg:
            found_aggregates.append({
                "partner": r.partner,
                "value": r.value,
                "year": r.year,
                "type": "name_match" if is_name_agg else "code_match",
            })

    result.details["aggregates_found"] = len(found_aggregates)
    result.details["aggregate_records"] = found_aggregates[:20]  # cap detail

    if found_aggregates:
        total_agg_value = sum(a["value"] for a in found_aggregates)
        result.details["aggregate_total_value"] = total_agg_value
        return result.fail(
            f"ERROR_AGGREGATE_IN_DISTRIBUTION: {len(found_aggregates)} "
            f"aggregate/unspecified partner(s) detected "
            f"(total value: {total_agg_value:.2f}). "
            f"Partners: {[a['partner'] for a in found_aggregates[:5]]}"
        )

    return result


def check_sum_integrity(dataset: BilateralDataset) -> ValidationResult:
    """Total value must be positive, with no negative values.

    A zero or negative total means no trade or investment was recorded.
    Individual negative values point to upstream data quality issues.
    """
    result = ValidationResult("sum_integrity_check")

    negatives = [r for r in dataset.records if r.value < 0]
    zeros = [r for r in dataset.records if r.value == 0]
    total = dataset.total_value

    result.details = {
        "total_value": total,
        "n_records": len(dataset.records),
        "n_negative": len(negatives),
        "n_zero": len(zeros),
    }

    if negatives:
        return result.fail(
            f"ERROR_NEGATIVE_VALUES: {len(negatives)} records have negative "
            f"values. Largest negative: {min(r.value for r in negatives):.4f}. "
            f"Raw bilateral data must be non-negative."
        )

    if total <= 0:
        return result.fail(
            f"ERROR_ZERO_TOTAL: Total value is {total:.4f}. "
            f"Cannot compute concentration over a zero-sum distribution."
        )

    return result


def check_dominance(dataset: BilateralDataset) -> ValidationResult:
    """Flag extreme single-partner dominance.

    A partner above EXTREME_CONCENTRATION_THRESHOLD (95%) of total value
    makes the distribution effectively a monopoly. This is a warning, not an
    error: the data is valid, but the HHI is near 1.0 by construction.
    """
    result = ValidationResult("dominance_check")

    if dataset.total_value <= 0:
        result.details = {"skipped": True, "reason": "zero total value"}
        return result

    partner_values: dict[str, float] = {}
    for r in dataset.records:
        partner_values[r.partner] = partner_values.get(r.partner, 0.0) + r.value

    max_partner = max(partner_values.items(), key=lambda x: x[1])
    max_share = max_partner[1] / dataset.total_value

    result.details = {
        "dominant_partner": max_partner[0],
        "dominant_share": round(max_share, 8),
        "dominant_value": round(max_partner[1], 4),
        "total_value": round(dataset.total_value, 4),
    }

    if max_share > EXTREME_CONCENTRATION_THRESHOLD:
        return result.warn(
            f"EXTREME_CONCENTRATION: Partner {max_partner[0]} accounts for "
            f"{max_share:.1%} of total value (threshold: "
            f"{EXTREME_CONCENTRATION_THRESHOLD:.0%}). "
            f"Distribution is effectively monopolistic."
        )

    return result


def check_missing_key_partners(dataset: BilateralDataset) -> ValidationResult:
    """Require at least MIN_MAJOR_PARTNERS_PRESENT major economies as partners.

    Missing US, CN, DE and the like suggests geographically truncated data.
    The reporter itself is excluded from the expected set.
    """
    result = ValidationResult("missing_key_partners_check")

    expected = MAJOR_ECONOMY_ISO2 - {dataset.reporter}
    present = set(dataset.partners) & expected
    missing = expected - present

    result.details = {
        "expected_majors": sorted(expected),
        "present_majors": sorted(present),
        "missing_majors": sorted(missing),
        "n_present": len(present),
        "n_expected": len(expected),
    }

    if len(present) < MIN_MAJOR_PARTNERS_PRESENT:
        return result.fail(
            f"ERROR_MISSING_KEY_PARTNERS: Only {len(present)}/{len(expected)} "
            f"major economies present as partners. "
            f"Missing: {sorted(missing)}. "
            f"Distribution appears geographically truncated."
        )

    if missing:
        return result.warn(
            f"W-MISSING-MAJORS: {len(missing)} major economies missing as "
            f"partners: {sorted(missing)}. "
            f"Present: {sorted(present)}."
        )

    return result


def check_schema_compliance(dataset: BilateralDataset) -> ValidationResult:
    """Every record must conform to the canonical schema.

    Each record needs a reporter and partner (ISO-2), value > 0, a year in
    1990-2030, and a non-empty source and axis. This checks structure only,
    not data quality.
    """
    result = ValidationResult("schema_compliance")
    violations: list[str] = []
    sample_count = 0

    for i, r in enumerate(dataset.records):
        issues = []
        if len(r.reporter) < 2:
            issues.append(f"invalid reporter '{r.reporter}'")
        if len(r.partner) < 2:
            issues.append(f"invalid partner '{r.partner}'")
        if r.value <= 0:
            issues.append(f"non-positive value {r.value}")
        if r.year < 1990 or r.year > 2030:
            issues.append(f"year out of range {r.year}")
        if not r.source:
            issues.append("empty source")
        if not r.axis:
            issues.append("empty axis")
        if issues and sample_count < 20:
            violations.append(f"Record {i}: {'; '.join(issues)}")
            sample_count += 1

    result.details = {"n_violations": len(violations)}

    if violations:
        return result.fail(
            f"ERROR_SCHEMA_VIOLATION: {len(violations)} record(s) fail "
            f"schema compliance. Samples: {violations[:5]}"
        )

    return result


def check_self_trade(dataset: BilateralDataset) -> ValidationResult:
    """Reject self-trade records.

    A country trading with itself is an artifact of data preparation; such
    records inflate the distribution and distort HHI.
    """
    result = ValidationResult("self_trade_check")
    self_trades = [r for r in dataset.records if r.reporter == r.partner]

    result.details = {"n_self_trades": len(self_trades)}

    if self_trades:
        total_self = sum(r.value for r in self_trades)
        return result.fail(
            f"ERROR_SELF_TRADE: {len(self_trades)} record(s) where "
            f"reporter == partner ({dataset.reporter}). "
            f"Total self-trade value: {total_self:.4f}. "
            f"These must be removed before concentration computation."
        )

    return result


def check_duplicate_records(dataset: BilateralDataset) -> ValidationResult:
    """Warn on duplicate reporter-partner-year-product keys.

    Duplicates point to upstream parsing issues and must be aggregated or
    deduplicated explicitly, never silently ignored.
    """
    result = ValidationResult("duplicate_records_check")
    seen: dict[tuple, int] = {}
    duplicates: list[dict[str, Any]] = []

    for r in dataset.records:
        key = (r.reporter, r.partner, r.year, r.product_code or "")
        seen[key] = seen.get(key, 0) + 1

    for key, count in seen.items():
        if count > 1:
            duplicates.append({
                "reporter": key[0],
                "partner": key[1],
                "year": key[2],
                "product_code": key[3],
                "count": count,
            })

    result.details = {"n_duplicate_keys": len(duplicates)}

    if duplicates:
        return result.warn(
            f"W-DUPLICATES: {len(duplicates)} duplicate key(s) detected. "
            f"Samples: {duplicates[:5]}. "
            f"These should be aggregated during staging."
        )

    return result


def check_year_coverage(dataset: BilateralDataset) -> ValidationResult:
    """All records must fall within the dataset's declared year range."""
    result = ValidationResult("year_coverage_check")
    lo, hi = dataset.year_range
    years = set(r.year for r in dataset.records)
    out_of_range = [y for y in years if y < lo or y > hi]

    result.details = {
        "expected_range": [lo, hi],
        "years_found": sorted(years),
        "out_of_range": out_of_range,
    }

    if out_of_range:
        return result.fail(
            f"ERROR_YEAR_OUT_OF_RANGE: Records found for years "
            f"{sorted(out_of_range)}, expected [{lo}, {hi}]."
        )

    return result


ALL_CHECKS = (
    check_schema_compliance,
    check_self_trade,
    check_aggregate_detection,
    check_sum_integrity,
    check_partner_count,
    check_dominance,
    check_missing_key_partners,
    check_duplicate_records,
    check_year_coverage,
)


def validate_dataset(
    dataset: BilateralDataset,
    checks: tuple = ALL_CHECKS,
    hard_fail: bool = True,
) -> list[ValidationResult]:
    """Run all validation checks on a BilateralDataset.

    Args:
        dataset: The dataset to validate.
        checks: Tuple of check functions to run (default: all).
        hard_fail: Unused. Any error sets validation_status to FAIL.

    Returns:
        List of ValidationResult objects.
    """
    dataset.compute_metadata()
    results: list[ValidationResult] = []
    all_errors: list[str] = []
    all_warnings: list[str] = []

    for check_fn in checks:
        vr = check_fn(dataset)
        results.append(vr)
        all_errors.extend(vr.errors)
        all_warnings.extend(vr.warnings)

    if all_errors:
        dataset.validation_status = "FAIL"
        dataset.validation_errors = all_errors
        dataset.validation_warnings = all_warnings
    elif all_warnings:
        dataset.validation_status = "WARNING"
        dataset.validation_errors = []
        dataset.validation_warnings = all_warnings
    else:
        dataset.validation_status = "PASS"
        dataset.validation_errors = []
        dataset.validation_warnings = all_warnings

    return results


def validate_and_report(
    dataset: BilateralDataset,
) -> dict[str, Any]:
    """Validate a dataset and return a structured report.

    This is the primary validation entry point for pipeline consumers.
    """
    results = validate_dataset(dataset)
    return {
        "reporter": dataset.reporter,
        "axis": dataset.axis,
        "source": dataset.source,
        "overall_status": dataset.validation_status,
        "n_records": len(dataset.records),
        "n_partners": dataset.n_partners,
        "total_value": dataset.total_value,
        "data_hash": dataset.data_hash,
        "checks": [vr.to_dict() for vr in results],
        "errors": dataset.validation_errors,
        "warnings": dataset.validation_warnings,
    }
