"""Structural and economic validation for ISI bilateral datasets.

A dataset must pass these checks before it enters ISI computation. Missing
values are never interpolated or guessed, and errors are never downgraded
to warnings.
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
    SOURCE_PARTNER_COUNT_OVERRIDE,
    COVERAGE_TOP10_MIN,
    COVERAGE_TOP10_MAX,
    AGGREGATE_MASS_FAIL_THRESHOLD,
    SANITY_MIN_TOTAL_VALUE,
    EXPECTED_TRADE_PARTNERS,
)
from pipeline.schema import BilateralDataset, BilateralRecord
from pipeline.status import ValidationStatus


class ValidationResult:
    __slots__ = ("check_name", "status", "errors", "warnings", "details")

    def __init__(self, check_name: str):
        self.check_name = check_name
        self.status: str = ValidationStatus.PASS
        self.errors: list[str] = []
        self.warnings: list[str] = []
        self.details: dict[str, Any] = {}

    def fail(self, message: str) -> "ValidationResult":
        self.status = ValidationStatus.FAIL
        self.errors.append(message)
        return self

    def warn(self, message: str) -> "ValidationResult":
        if self.status == ValidationStatus.PASS:
            self.status = ValidationStatus.WARNING
        self.warnings.append(message)
        return self

    @property
    def passed(self) -> bool:
        return self.status in (ValidationStatus.PASS, ValidationStatus.WARNING)

    def to_dict(self) -> dict[str, Any]:
        return {
            "check": self.check_name,
            "status": self.status,
            "errors": self.errors,
            "warnings": self.warnings,
            "details": self.details,
        }


def check_schema_compliance(dataset: BilateralDataset) -> ValidationResult:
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
    result = ValidationResult("self_trade_check")
    self_trades = [r for r in dataset.records if r.reporter == r.partner]

    result.details = {"n_self_trades": len(self_trades)}

    if self_trades:
        total_self = sum(r.value for r in self_trades)
        return result.fail(
            f"ERROR_SELF_TRADE: {len(self_trades)} record(s) where "
            f"reporter == partner ({dataset.reporter}). "
            f"Total self-trade value: {total_self:.4f}."
        )

    return result


def check_aggregate_detection(dataset: BilateralDataset) -> ValidationResult:
    """Fail if any partner is an aggregate or unspecified area.

    The error reports the aggregates' share of total value and becomes
    ERROR_AGGREGATE_MASS when that share exceeds AGGREGATE_MASS_FAIL_THRESHOLD.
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
    result.details["aggregate_records"] = found_aggregates[:20]

    if found_aggregates:
        total_agg_value = sum(a["value"] for a in found_aggregates)
        total_dataset_value = dataset.total_value
        agg_share = (
            total_agg_value / total_dataset_value
            if total_dataset_value > 0
            else 1.0
        )
        result.details["aggregate_total_value"] = total_agg_value
        result.details["aggregate_share"] = round(agg_share, 6)

        if agg_share > AGGREGATE_MASS_FAIL_THRESHOLD:
            return result.fail(
                f"ERROR_AGGREGATE_MASS: {len(found_aggregates)} aggregate partner(s) "
                f"account for {agg_share:.1%} of total value "
                f"(threshold: {AGGREGATE_MASS_FAIL_THRESHOLD:.0%}). "
                f"Distribution is structurally unreliable."
            )

        return result.fail(
            f"ERROR_AGGREGATE_IN_DISTRIBUTION: {len(found_aggregates)} "
            f"aggregate/unspecified partner(s) detected "
            f"(total value: {total_agg_value:.2f}, share: {agg_share:.1%}). "
            f"Partners: {[a['partner'] for a in found_aggregates[:5]]}"
        )

    return result


def check_sum_integrity(dataset: BilateralDataset) -> ValidationResult:
    """Fail on any negative value or a non-positive total."""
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
            f"values. Largest negative: {min(r.value for r in negatives):.4f}."
        )

    if total <= 0:
        return result.fail(
            f"ERROR_ZERO_TOTAL: Total value is {total:.4f}. "
            f"Cannot compute concentration over a zero-sum distribution."
        )

    return result


def check_partner_count(dataset: BilateralDataset) -> ValidationResult:
    """Fail if the reporter has fewer partners than its minimum.

    Sources in SOURCE_PARTNER_COUNT_OVERRIDE use their own threshold instead
    of the generic one, because some have few reporting countries (BIS LBS
    has about 30 worldwide).
    """
    result = ValidationResult("partner_count_check")
    n = dataset.n_partners
    source = dataset.source
    result.details = {
        "n_partners": n,
        "reporter": dataset.reporter,
        "source": source,
    }

    if n < MIN_PARTNER_COUNT_ABSOLUTE:
        return result.fail(
            f"ERROR_INCOMPLETE_DISTRIBUTION: {dataset.reporter} has only "
            f"{n} partners (minimum {MIN_PARTNER_COUNT_ABSOLUTE}). "
            f"Distribution is structurally incomplete."
        )

    if source in SOURCE_PARTNER_COUNT_OVERRIDE:
        override = SOURCE_PARTNER_COUNT_OVERRIDE[source]
        result.details["threshold"] = override
        result.details["threshold_type"] = "source_override"

        if n < override:
            return result.fail(
                f"ERROR_INCOMPLETE_DISTRIBUTION: {dataset.reporter} has {n} "
                f"partners from {source} (expected ≥{override}). "
                f"Distribution is truncated."
            )

        return result

    threshold = (
        MIN_PARTNER_COUNT_MAJOR
        if dataset.reporter in MAJOR_REPORTER_ISO2
        else MIN_PARTNER_COUNT_SMALL
    )
    result.details["threshold"] = threshold
    result.details["threshold_type"] = (
        "major_economy" if dataset.reporter in MAJOR_REPORTER_ISO2 else "small_economy"
    )

    if n < threshold:
        return result.fail(
            f"ERROR_INCOMPLETE_DISTRIBUTION: {dataset.reporter} has {n} "
            f"partners (expected ≥{threshold} for "
            f"{'major' if dataset.reporter in MAJOR_REPORTER_ISO2 else 'small'} "
            f"economy). Distribution is truncated."
        )

    return result


def check_dominance(dataset: BilateralDataset) -> ValidationResult:
    """Warn when one partner's share exceeds EXTREME_CONCENTRATION_THRESHOLD."""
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
    """Fail if fewer than MIN_MAJOR_PARTNERS_PRESENT major economies are partners.

    Warn if any major economy is missing.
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


def check_duplicate_records(dataset: BilateralDataset) -> ValidationResult:
    """Warn on repeated (reporter, partner, year, product_code) keys."""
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
            f"Samples: {duplicates[:5]}."
        )

    return result


def check_year_coverage(dataset: BilateralDataset) -> ValidationResult:
    """Fail if any record's year is outside dataset.year_range."""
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


def check_economic_sanity(dataset: BilateralDataset) -> ValidationResult:
    """Catch data that parsed cleanly but is economically implausible.

    Examples: total trade of $500, or the US missing from Japan's import
    partners. Fails if the total is below SANITY_MIN_TOTAL_VALUE for the
    source, or if a major reporter has none of the source's
    EXPECTED_TRADE_PARTNERS. Warns if only some of them are missing.
    """
    result = ValidationResult("economic_sanity_check")
    source = dataset.source
    total = dataset.total_value

    result.details = {
        "source": source,
        "total_value": total,
        "reporter": dataset.reporter,
        "n_partners": dataset.n_partners,
    }

    min_total = SANITY_MIN_TOTAL_VALUE.get(source, 0)
    if total < min_total:
        return result.fail(
            f"ERROR_IMPLAUSIBLE_TOTAL: {dataset.reporter}/{dataset.axis} "
            f"total value {total:.2f} is below minimum {min_total:.2f} "
            f"for source {source}. Data may be truncated or misaligned."
        )

    if dataset.reporter in MAJOR_REPORTER_ISO2:
        expected = EXPECTED_TRADE_PARTNERS.get(source, frozenset())
        expected_check = expected - {dataset.reporter}
        if expected_check:
            present_partners = set(dataset.partners)
            missing = expected_check - present_partners
            result.details["expected_partners"] = sorted(expected_check)
            result.details["missing_expected"] = sorted(missing)

            if missing and len(missing) == len(expected_check):
                return result.fail(
                    f"ERROR_MISSING_EXPECTED_PARTNERS: NONE of the expected "
                    f"partners {sorted(expected_check)} appear for "
                    f"{dataset.reporter} in {source}. "
                    f"Data is likely geographically truncated or misfiltered."
                )
            elif missing:
                result.warn(
                    f"W-MISSING-EXPECTED: {sorted(missing)} not found as "
                    f"partners for {dataset.reporter} in {source}."
                )

    return result


def check_coverage_ratio(dataset: BilateralDataset) -> ValidationResult:
    """Warn when the top-10 partner share is implausible.

    A share below COVERAGE_TOP10_MIN suggests many small junk partners
    diluting the distribution. Ten or fewer partners covering
    COVERAGE_TOP10_MAX or more suggests truncation.
    """
    result = ValidationResult("coverage_ratio_check")

    if dataset.total_value <= 0 or not dataset.records:
        result.details = {"skipped": True}
        return result

    partner_values: dict[str, float] = {}
    for r in dataset.records:
        partner_values[r.partner] = partner_values.get(r.partner, 0.0) + r.value

    sorted_partners = sorted(partner_values.items(), key=lambda x: -x[1])
    top_10 = sorted_partners[:10]
    top_10_value = sum(v for _, v in top_10)
    top_10_share = top_10_value / dataset.total_value

    result.details = {
        "top_10_share": round(top_10_share, 6),
        "top_10_value": round(top_10_value, 2),
        "total_value": round(dataset.total_value, 2),
        "n_partners": dataset.n_partners,
        "top_10_partners": [p for p, _ in top_10],
    }

    if top_10_share < COVERAGE_TOP10_MIN:
        return result.warn(
            f"W-LOW-COVERAGE: Top-10 partners capture only {top_10_share:.1%} "
            f"of total value (expected ≥{COVERAGE_TOP10_MIN:.0%}). "
            f"Distribution may be excessively fragmented."
        )

    if dataset.n_partners <= 10 and top_10_share >= COVERAGE_TOP10_MAX:
        return result.warn(
            f"W-TRUNCATED-DISTRIBUTION: Only {dataset.n_partners} partners "
            f"and top-10 capture {top_10_share:.1%}. "
            f"Distribution may be artificially truncated."
        )

    return result


def check_defense_plausibility(dataset: BilateralDataset) -> ValidationResult:
    """Annotate defense-axis concentration with SIPRI scope context.

    Arms transfers are sparse: most countries import major conventional
    weapons from 2 to 6 suppliers, often with one dominant. So this check
    never fails. It warns when the top supplier exceeds 90%, when there are
    3 or fewer suppliers, and when records use USD_MN instead of SIPRI TIV.
    Other axes pass unchecked.
    """
    result = ValidationResult("defense_plausibility_check")

    if dataset.axis != "defense":
        result.details = {"skipped": True, "reason": "not defense axis"}
        return result

    result.details = {
        "axis": dataset.axis,
        "source": dataset.source,
        "n_partners": dataset.n_partners,
        "total_value": round(dataset.total_value, 4),
    }

    if dataset.total_value <= 0 or not dataset.records:
        result.details["skipped"] = True
        result.details["reason"] = "no data"
        return result

    partner_values: dict[str, float] = {}
    for r in dataset.records:
        partner_values[r.partner] = partner_values.get(r.partner, 0.0) + r.value

    sorted_partners = sorted(partner_values.items(), key=lambda x: -x[1])
    top_partner, top_value = sorted_partners[0]
    top_share = top_value / dataset.total_value

    result.details["dominant_partner"] = top_partner
    result.details["dominant_share"] = round(top_share, 6)
    result.details["partner_count"] = len(partner_values)

    units = set(r.unit for r in dataset.records)
    result.details["value_units"] = sorted(units)
    if "USD_MN" in units:
        result.warn(
            "W-DEFENSE-UNIT-MISMATCH: Defense records contain unit='USD_MN' "
            "but SIPRI uses Trend Indicator Values (TIV), not monetary units. "
            "Verify unit labeling in ingestion module."
        )

    if top_share > 0.90:
        result.warn(
            f"W-DEFENSE-CONCENTRATION: {dataset.reporter} imports "
            f"{top_share:.1%} of major conventional weapons (TIV) from "
            f"{top_partner}. This is WITHIN NORMAL RANGE for SIPRI data — "
            f"arms markets are structurally concentrated. However, this "
            f"concentration reflects only major weapons platforms tracked "
            f"by SIPRI (aircraft, ships, armoured vehicles, missiles, etc.). "
            f"It does NOT represent total defense supply chain dependency. "
            f"Small arms, ammunition, services, cyber, and dual-use "
            f"technology are excluded from SIPRI scope."
        )

    if len(partner_values) <= 3:
        result.warn(
            f"W-DEFENSE-SPARSE: {dataset.reporter} has only "
            f"{len(partner_values)} defense supplier(s) in SIPRI data. "
            f"This is structurally normal for arms transfers — most "
            f"countries have 2-6 major weapons suppliers. Low partner count "
            f"does NOT indicate data quality failure; it reflects the "
            f"inherent sparsity of major conventional weapons markets."
        )

    return result


# Reference values for major SIPRI importers. They are plausibility anchors,
# not hard constraints: a result outside them is flagged for human review.
_SIPRI_PLAUSIBILITY: dict[str, dict[str, Any]] = {
    "JP": {"expected_top": "US", "min_partners": 3, "min_total_tiv": 100},
    "DE": {"expected_top": None, "min_partners": 5, "min_total_tiv": 100},
    "US": {"expected_top": None, "min_partners": 8, "min_total_tiv": 100},
    "GB": {"expected_top": "US", "min_partners": 4, "min_total_tiv": 100},
    "FR": {"expected_top": None, "min_partners": 4, "min_total_tiv": 50},
    "PL": {"expected_top": None, "min_partners": 5, "min_total_tiv": 100},
}


def check_output_plausibility(dataset: BilateralDataset) -> ValidationResult:
    """Warn on outputs that look plausible but may be wrong.

    The aim is to surface suspicious outputs for human review, not to force
    them to match expectations. For SIPRI reporters in _SIPRI_PLAUSIBILITY
    it warns on an unexpected top partner, too few partners or a low total.
    For any source it warns when more than five records all fall in one
    year of a range spanning three or more years.
    """
    result = ValidationResult("output_plausibility_check")

    reporter = dataset.reporter
    result.details = {
        "reporter": reporter,
        "axis": dataset.axis,
        "source": dataset.source,
    }

    if not dataset.records or dataset.total_value <= 0:
        return result

    partner_values: dict[str, float] = {}
    for r in dataset.records:
        partner_values[r.partner] = partner_values.get(r.partner, 0.0) + r.value

    sorted_partners = sorted(partner_values.items(), key=lambda x: -x[1])
    top_partner = sorted_partners[0][0] if sorted_partners else None

    year_counts: dict[int, int] = {}
    for r in dataset.records:
        year_counts[r.year] = year_counts.get(r.year, 0) + 1

    result.details["top_partner"] = top_partner
    result.details["n_years_with_data"] = len(year_counts)

    if dataset.source == "sipri" and reporter in _SIPRI_PLAUSIBILITY:
        ref = _SIPRI_PLAUSIBILITY[reporter]

        if ref["expected_top"] and top_partner != ref["expected_top"]:
            result.warn(
                f"W-PLAUSIBILITY-TOP: {reporter} expected top partner "
                f"'{ref['expected_top']}' but got '{top_partner}'. "
                f"This may indicate a data or mapping issue."
            )

        if dataset.n_partners < ref["min_partners"]:
            result.warn(
                f"W-PLAUSIBILITY-SPARSE: {reporter} has {dataset.n_partners} "
                f"partners (expected ≥{ref['min_partners']}). "
                f"Output may be truncated."
            )

        if dataset.total_value < ref["min_total_tiv"]:
            result.warn(
                f"W-PLAUSIBILITY-LOW-TOTAL: {reporter} total={dataset.total_value:.2f} "
                f"(expected ≥{ref['min_total_tiv']}). "
                f"Output may be incomplete."
            )

    if len(year_counts) == 1 and len(dataset.records) > 5:
        only_year = list(year_counts.keys())[0]
        lo, hi = dataset.year_range
        if hi - lo >= 2:
            result.warn(
                f"W-PLAUSIBILITY-SINGLE-YEAR: All {len(dataset.records)} records "
                f"are in year {only_year} despite range [{lo}, {hi}]. "
                f"Data may be temporally truncated."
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
    check_economic_sanity,
    check_coverage_ratio,
    check_defense_plausibility,
    check_output_plausibility,
)


def validate_dataset(
    dataset: BilateralDataset,
    checks: tuple = ALL_CHECKS,
    hard_fail: bool = True,
) -> list[ValidationResult]:
    """Run the checks and set the dataset's validation status, errors and warnings.

    Args:
        dataset: Dataset to validate. Its metadata is recomputed first.
        checks: Check functions to run (default: all).
        hard_fail: Unused. Every check always runs.

    Returns:
        One ValidationResult per check.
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
        dataset.validation_status = ValidationStatus.FAIL
        dataset.validation_errors = all_errors
        dataset.validation_warnings = all_warnings
    elif all_warnings:
        dataset.validation_status = ValidationStatus.WARNING
        dataset.validation_errors = []
        dataset.validation_warnings = all_warnings
    else:
        dataset.validation_status = ValidationStatus.PASS
        dataset.validation_errors = []
        dataset.validation_warnings = all_warnings

    return results


def validate_and_report(
    dataset: BilateralDataset,
) -> dict[str, Any]:
    """Validate a dataset and return a JSON-ready report.

    This is the main validation entry point for pipeline callers.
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
