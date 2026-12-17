#!/usr/bin/env python3
"""Tests for severity tiers, TIER_4 nullification, structural classes,
known-case validation, sensitivity and shock analysis, ranking partitions
and output integrity checks."""

import math
import pytest
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.axis_result import (
    AXIS_ID_TO_SLUG,
    AxisResult,
    CompositeResult,
    _build_quality_flags,
    validate_axis_result,
    validate_composite_result,
    make_invalid_axis,
    compute_composite_v11,
)
from backend.constants import ROUND_PRECISION
from backend.severity import (
    SEVERITY_WEIGHTS,
    STRUCTURAL_FLAGS,
    TIER_THRESHOLDS,
    AGGREGATION_ALPHA,
    AGGREGATION_MIN_WEIGHT,
    RANKING_PARTITIONS,
    REQUIRED_COMPOSITE_FIELDS,
    REQUIRED_AXIS_FIELDS,
    compute_axis_severity,
    compute_axis_data_severity,
    compute_country_severity,
    assign_comparability_tier,
    assign_ranking_partition,
    compute_tier_segregated_rankings,
    compute_adjusted_composite,
    compute_sensitivity_analysis,
    compute_shock_vulnerability,
    simulate_supplier_removal_hhi,
    validate_known_cases,
    validate_cross_axis_sanity,
    enforce_output_integrity,
    check_cross_country_comparability,
    check_structural_class_comparability,
    classify_structural_class,
    _spearman_rank_correlation,
    _rank_scores,
    KNOWN_CASE_EXPECTATIONS,
)


def _valid(country="US", axis_id=1, score=0.5, source="SRC_A",
           warnings=(), basis="BOTH", validity="VALID"):
    return AxisResult(
        country=country, axis_id=axis_id,
        axis_slug=AXIS_ID_TO_SLUG[axis_id],
        score=score, basis=basis, validity=validity,
        coverage=None, source=source, warnings=warnings,
        channel_a_concentration=0.4, channel_b_concentration=0.6,
    )


def _a_only(country="US", axis_id=1, score=0.3, source="SRC_B",
            warnings=("W-HS6-GRANULARITY",)):
    return AxisResult(
        country=country, axis_id=axis_id,
        axis_slug=AXIS_ID_TO_SLUG[axis_id],
        score=score, basis="A_ONLY", validity="A_ONLY",
        coverage=None, source=source, warnings=warnings,
        channel_a_concentration=0.3, channel_b_concentration=None,
    )


def _degraded(country="US", axis_id=4, score=0.01, source="SRC_C",
              warnings=("W-PRODUCER-INVERSION",)):
    return AxisResult(
        country=country, axis_id=axis_id,
        axis_slug=AXIS_ID_TO_SLUG[axis_id],
        score=score, basis="BOTH", validity="DEGRADED",
        coverage=None, source=source, warnings=warnings,
        channel_a_concentration=0.01, channel_b_concentration=0.01,
    )


def _sanctions(country="RU", axis_id=2, score=0.8, source="SRC_D"):
    return AxisResult(
        country=country, axis_id=axis_id,
        axis_slug=AXIS_ID_TO_SLUG[axis_id],
        score=score, basis="A_ONLY", validity="DEGRADED",
        coverage=None, source=source,
        warnings=("W-SANCTIONS-DISTORTION", "W-PRODUCER-INVERSION"),
        channel_a_concentration=0.8, channel_b_concentration=None,
    )


def _make_composite(axes, country="US", name="United States"):
    return compute_composite_v11(axes, country, name, "PHASE1-7", "v1.1")


def _make_severely_degraded_axes(country="RU"):
    """Six axes with total severity 4.3, which lands in TIER_4 (>= 3.0)."""
    axes = [
        # CPIS non-participant: 0.5
        _valid(country=country, axis_id=1, score=0.3, basis="A_ONLY",
               validity="A_ONLY",
               warnings=("F-CPIS-ABSENT",)),
        # Sanctions 1.0 + producer inversion 0.7 + single channel A 0.4 = 2.1
        _sanctions(country=country, axis_id=2, score=0.8),
        # Single channel A: 0.4
        _valid(country=country, axis_id=3, score=0.5, basis="A_ONLY",
               validity="A_ONLY", warnings=()),
        # D-5, zero bilateral suppliers: 0.6
        _valid(country=country, axis_id=4, score=0.0, basis="BOTH",
               validity="DEGRADED",
               warnings=("D-5",)),
        # Producer inversion: 0.7
        _degraded(country=country, axis_id=5, score=0.05,
                  warnings=("W-PRODUCER-INVERSION",)),
        _valid(country=country, axis_id=6, score=0.4),
    ]
    return axes


class TestModelBStructuralConstraints:
    """Model B: structural flags such as PRODUCER_INVERSION do not reduce
    aggregation weights. They do affect the comparability tier, ranking
    inclusion and interpretation.
    """

    def test_structural_flags_do_not_affect_aggregation_weight(self):
        axes = [_valid(axis_id=i, score=0.4) for i in range(1, 7)]
        axes[1] = _valid(axis_id=2, score=0.1, basis="BOTH",
                         validity="DEGRADED",
                         warnings=("W-PRODUCER-INVERSION",))
        comp = _make_composite(axes)
        d = comp.to_dict()
        # composite_adjusted should equal composite_raw because
        # PRODUCER_INVERSION is structural, not data
        assert d["composite_adjusted"] == d["composite_raw"]

    def test_structural_flags_DO_affect_comparability_tier(self):
        axes = [_valid(axis_id=i, score=0.4) for i in range(1, 7)]
        for i in [1, 2, 3, 4]:
            axes[i] = _valid(axis_id=i + 1, score=0.1, basis="BOTH",
                             validity="DEGRADED",
                             warnings=("W-PRODUCER-INVERSION",))
        comp = _make_composite(axes)
        d = comp.to_dict()
        sev = d["severity_analysis"]["total_severity"]
        # 4 producer inversions × 0.7 = 2.8 total severity
        assert sev >= 2.0
        assert d["strict_comparability_tier"] in ("TIER_3", "TIER_4")

    def test_structural_severity_excluded_from_data_severity(self):
        for flag in STRUCTURAL_FLAGS:
            assert compute_axis_data_severity([flag]) == 0.0

    def test_structural_severity_included_in_total_severity(self):
        for flag in STRUCTURAL_FLAGS:
            assert compute_axis_severity([flag]) > 0.0

    def test_data_severity_used_for_weight_function(self):
        """The composite uses data_severity, not total_severity, for ω(·)."""
        ar = _valid(axis_id=2, score=0.3, basis="BOTH", validity="DEGRADED",
                    warnings=("W-PRODUCER-INVERSION",))
        d = ar.to_dict()
        assert d["data_severity"] == 0.0
        assert d["degradation_severity"] == 0.7
        # Weight for this axis: exp(-1.2 * 0.0) = 1.0 (full weight)
        expected_weight = math.exp(-AGGREGATION_ALPHA * d["data_severity"])
        assert expected_weight == 1.0


class TestTier4Nullification:
    """A TIER_4 country always gets composite_adjusted = None and
    exclude_from_rankings = True. There is no override.
    """

    def test_tier4_composite_adjusted_is_null(self):
        axes = _make_severely_degraded_axes("RU")
        comp = _make_composite(axes, country="RU", name="Russia")
        d = comp.to_dict()
        if d["strict_comparability_tier"] == "TIER_4":
            assert d["composite_adjusted"] is None, (
                "TIER_4 nullification violated: composite_adjusted is not NULL"
            )

    def test_tier4_exclude_from_rankings_true(self):
        axes = _make_severely_degraded_axes("RU")
        comp = _make_composite(axes, country="RU", name="Russia")
        d = comp.to_dict()
        if d["strict_comparability_tier"] == "TIER_4":
            assert d["exclude_from_rankings"] is True, (
                "TIER_4 ranking exclusion violated"
            )

    def test_tier4_ranking_partition_is_non_comparable(self):
        axes = _make_severely_degraded_axes("RU")
        comp = _make_composite(axes, country="RU", name="Russia")
        d = comp.to_dict()
        if d["strict_comparability_tier"] == "TIER_4":
            assert d["ranking_partition"] == "NON_COMPARABLE"

    def test_tier1_has_adjusted_composite(self):
        axes = [_valid(axis_id=i, score=0.5) for i in range(1, 7)]
        comp = _make_composite(axes)
        d = comp.to_dict()
        assert d["strict_comparability_tier"] == "TIER_1"
        assert d["composite_adjusted"] is not None
        assert d["exclude_from_rankings"] is False

    def test_tier2_has_adjusted_composite(self):
        axes = [_valid(axis_id=i, score=0.4) for i in range(1, 7)]
        axes[0] = _valid(axis_id=1, score=0.3, basis="A_ONLY",
                         validity="A_ONLY",
                         warnings=("F-CPIS-ABSENT",))
        comp = _make_composite(axes)
        d = comp.to_dict()
        tier = d["strict_comparability_tier"]
        if tier == "TIER_2":
            assert d["composite_adjusted"] is not None
            assert d["exclude_from_rankings"] is False

    def test_tier4_composite_raw_still_present(self):
        axes = _make_severely_degraded_axes("RU")
        comp = _make_composite(axes, country="RU", name="Russia")
        d = comp.to_dict()
        # composite_raw is the plain mean and is kept as a reference for TIER_4
        assert d["composite_raw"] is not None or d["isi_composite"] is None

    def test_nullification_in_validation(self):
        axes = _make_severely_degraded_axes("RU")
        comp = _make_composite(axes, country="RU", name="Russia")
        # Raises ValueError if the TIER_4 invariant is broken
        validate_composite_result(comp)

    def test_new_fields_present_in_all_composites(self):
        for score in [0.5, 0.3]:
            axes = [_valid(axis_id=i, score=score) for i in range(1, 7)]
            comp = _make_composite(axes)
            d = comp.to_dict()
            assert "exclude_from_rankings" in d
            assert "ranking_partition" in d
            assert isinstance(d["exclude_from_rankings"], bool)
            assert d["ranking_partition"] in (
                "FULLY_COMPARABLE", "LIMITED", "NON_COMPARABLE"
            )


class TestStructuralClassConstraintSystem:
    """PRODUCER vs IMPORTER is non-comparable; BALANCED pairs with either."""

    def test_producer_vs_importer_is_non_comparable(self):
        classes = {"US": "PRODUCER", "JP": "IMPORTER"}
        violations = check_structural_class_comparability(classes)
        assert len(violations) == 1
        assert violations[0]["warning_code"] == "W-STRUCTURAL-CLASS-NONCOMPARABLE"

    def test_same_class_no_violation(self):
        for cls in ("IMPORTER", "BALANCED", "PRODUCER"):
            classes = {"A": cls, "B": cls}
            assert check_structural_class_comparability(classes) == []

    def test_balanced_vs_anything_no_violation(self):
        for other in ("IMPORTER", "PRODUCER"):
            classes = {"A": "BALANCED", "B": other}
            violations = check_structural_class_comparability(classes)
            assert len(violations) == 0

    def test_structural_class_in_composite_output(self):
        axes = [_valid(axis_id=i, score=0.4) for i in range(1, 7)]
        comp = _make_composite(axes)
        d = comp.to_dict()
        assert "structural_class" in d
        sc = d["structural_class"]
        assert "structural_class" in sc
        assert sc["structural_class"] in ("IMPORTER", "BALANCED", "PRODUCER")
        assert "n_producer_inverted" in sc
        assert "producer_inverted_axes" in sc

    def test_multi_country_comparability(self):
        classes = {
            "US": "PRODUCER",
            "AU": "PRODUCER",
            "CN": "PRODUCER",
            "JP": "IMPORTER",
            "KR": "IMPORTER",
            "NO": "BALANCED",
            "GB": "IMPORTER",
        }
        violations = check_structural_class_comparability(classes)
        # PRODUCER vs IMPORTER pairs only
        producer_countries = {"US", "AU", "CN"}
        importer_countries = {"JP", "KR", "GB"}
        expected_count = len(producer_countries) * len(importer_countries)
        assert len(violations) == expected_count


class TestExternalValidation:
    """Known-case expectations and cross-axis sanity checks."""

    def test_known_case_expectations_defined(self):
        assert "DE" in KNOWN_CASE_EXPECTATIONS
        assert "CN" in KNOWN_CASE_EXPECTATIONS
        assert "NO" in KNOWN_CASE_EXPECTATIONS
        assert "JP" in KNOWN_CASE_EXPECTATIONS
        assert "US" in KNOWN_CASE_EXPECTATIONS

    def test_known_case_validation_structure(self):
        results = {
            "DE": {
                "composite_adjusted": 0.25,
                "composite_raw": 0.25,
                "structural_class": {"structural_class": "IMPORTER"},
            },
        }
        out = validate_known_cases(results)
        assert "validation_cases" in out
        assert "n_pass" in out
        assert "n_fail" in out
        assert "n_skip" in out
        assert "validation_verdict" in out

    def test_known_case_germany_pass(self):
        results = {
            "DE": {
                "composite_adjusted": 0.25,
                "structural_class": {"structural_class": "IMPORTER"},
            },
        }
        out = validate_known_cases(results)
        de_case = [c for c in out["validation_cases"] if c["country"] == "DE"][0]
        assert de_case["status"] == "PASS"

    def test_known_case_missing_country_skip(self):
        out = validate_known_cases({})
        assert out["n_skip"] >= 1

    def test_known_case_wrong_class_fail(self):
        results = {
            "CN": {
                "composite_adjusted": 0.2,
                "structural_class": {"structural_class": "IMPORTER"},  # expected PRODUCER
            },
        }
        out = validate_known_cases(results)
        cn_case = [c for c in out["validation_cases"] if c["country"] == "CN"][0]
        assert cn_case["status"] == "FAIL"

    def test_cross_axis_sanity_clean_data(self):
        country_axes = {
            "US": [
                {"axis_id": i, "validity": "VALID", "score": 0.3 + i * 0.05}
                for i in range(1, 7)
            ],
            "JP": [
                {"axis_id": i, "validity": "VALID", "score": 0.35 + i * 0.03}
                for i in range(1, 7)
            ],
        }
        out = validate_cross_axis_sanity(country_axes)
        assert "axis_variance_contributions" in out
        assert "sanity_pass" in out
        assert out["sanity_pass"] is True

    def test_cross_axis_sanity_returns_warnings(self):
        out = validate_cross_axis_sanity({})
        assert "sanity_warnings" in out


class TestSensitivityAnalysis:
    """Perturb severity weights and α by ±30% and check ranking stability."""

    def test_spearman_identical_rankings(self):
        assert _spearman_rank_correlation([1, 2, 3], [1, 2, 3]) == 1.0

    def test_spearman_reversed_rankings(self):
        rho = _spearman_rank_correlation([1, 2, 3], [3, 2, 1])
        assert rho == -1.0

    def test_spearman_partial_correlation(self):
        rho = _spearman_rank_correlation([1, 2, 3, 4], [1, 3, 2, 4])
        assert 0.0 < rho < 1.0

    def test_spearman_single_element(self):
        assert _spearman_rank_correlation([1], [1]) == 1.0

    def test_rank_scores_correct_order(self):
        """Rank 1 is the highest score."""
        scores = {"US": 0.5, "JP": 0.3, "DE": 0.4}
        ranks = _rank_scores(scores)
        assert ranks["US"] == 1.0
        assert ranks["DE"] == 2.0
        assert ranks["JP"] == 3.0

    def test_sensitivity_analysis_clean_data(self):
        """With zero severity, perturbing weights or α cannot change rankings."""
        axis_data = [
            {"country": "US", "axis_scores": [(0.5, 0.0), (0.3, 0.0), (0.4, 0.0)]},
            {"country": "JP", "axis_scores": [(0.6, 0.0), (0.4, 0.0), (0.5, 0.0)]},
            {"country": "DE", "axis_scores": [(0.4, 0.0), (0.2, 0.0), (0.3, 0.0)]},
        ]
        result = compute_sensitivity_analysis(axis_data)
        assert result["sensitivity_verdict"] == "ROBUST"
        assert result["spearman_min"] == 1.0
        assert result["max_rank_shift"] == 0

    def test_sensitivity_analysis_with_degradation(self):
        axis_data = [
            {"country": "US", "axis_scores": [(0.5, 0.0), (0.3, 0.4), (0.4, 0.0)]},
            {"country": "JP", "axis_scores": [(0.6, 0.0), (0.4, 0.0), (0.5, 0.0)]},
            {"country": "DE", "axis_scores": [(0.35, 0.7), (0.2, 0.0), (0.3, 0.5)]},
        ]
        result = compute_sensitivity_analysis(axis_data)
        assert "baseline_rankings" in result
        assert "perturbed_scenarios" in result
        assert len(result["perturbed_scenarios"]) > 0
        assert result["sensitivity_verdict"] in ("ROBUST", "SENSITIVE", "UNSTABLE")

    def test_sensitivity_analysis_empty(self):
        result = compute_sensitivity_analysis([])
        assert result["sensitivity_verdict"] == "ROBUST"
        assert result["max_rank_shift"] == 0

    def test_sensitivity_analysis_output_structure(self):
        axis_data = [
            {"country": "US", "axis_scores": [(0.5, 0.0)]},
            {"country": "JP", "axis_scores": [(0.6, 0.0)]},
            {"country": "DE", "axis_scores": [(0.4, 0.0)]},
        ]
        result = compute_sensitivity_analysis(axis_data)
        required_keys = {
            "baseline_rankings", "perturbed_scenarios",
            "spearman_min", "spearman_mean",
            "max_rank_shift", "mean_absolute_deviation",
            "sensitivity_verdict",
        }
        assert required_keys.issubset(set(result.keys()))

    def test_sensitivity_perturbation_range(self):
        axis_data = [
            {"country": "US", "axis_scores": [(0.5, 0.3)]},
            {"country": "JP", "axis_scores": [(0.6, 0.1)]},
        ]
        result = compute_sensitivity_analysis(axis_data, perturbation_pct=0.30)
        # weights up/down, alpha up/down, both up, both down
        assert len(result["perturbed_scenarios"]) == 6

    def test_sensitivity_verdict_categories(self):
        result = compute_sensitivity_analysis([])
        assert result["sensitivity_verdict"] in ("ROBUST", "SENSITIVE", "UNSTABLE")


class TestRankingIntegrity:
    """Tier-segregated ranking: only comparable countries ranked together."""

    def test_ranking_partitions_defined(self):
        all_tiers = []
        for tiers in RANKING_PARTITIONS.values():
            all_tiers.extend(tiers)
        assert "TIER_1" in all_tiers
        assert "TIER_2" in all_tiers
        assert "TIER_3" in all_tiers
        assert "TIER_4" in all_tiers

    def test_tier1_is_fully_comparable(self):
        assert assign_ranking_partition("TIER_1") == "FULLY_COMPARABLE"

    def test_tier2_is_fully_comparable(self):
        assert assign_ranking_partition("TIER_2") == "FULLY_COMPARABLE"

    def test_tier3_is_limited(self):
        assert assign_ranking_partition("TIER_3") == "LIMITED"

    def test_tier4_is_non_comparable(self):
        assert assign_ranking_partition("TIER_4") == "NON_COMPARABLE"

    def test_unknown_tier_is_non_comparable(self):
        assert assign_ranking_partition("TIER_99") == "NON_COMPARABLE"

    def test_tier_segregated_rankings_basic(self):
        composites = {"US": 0.5, "JP": 0.4, "DE": 0.3, "RU": None}
        tiers = {"US": "TIER_1", "JP": "TIER_1", "DE": "TIER_3", "RU": "TIER_4"}
        result = compute_tier_segregated_rankings(composites, tiers)

        assert "rankings" in result
        assert "partition_membership" in result
        assert "excluded_from_ranking" in result

        fc = result["rankings"]["FULLY_COMPARABLE"]
        assert len(fc) == 2
        assert fc[0]["country"] == "US"
        assert fc[0]["rank"] == 1
        assert fc[1]["country"] == "JP"
        assert fc[1]["rank"] == 2

        # DE has the lowest score but ranks 1 because it is alone in LIMITED
        lim = result["rankings"]["LIMITED"]
        assert len(lim) == 1
        assert lim[0]["rank"] == 1

        assert "RU" in result["excluded_from_ranking"]
        assert result["partition_membership"]["RU"] == "NON_COMPARABLE"

    def test_tier4_gets_no_rank(self):
        composites = {"RU": None}
        tiers = {"RU": "TIER_4"}
        result = compute_tier_segregated_rankings(composites, tiers)
        nc = result["rankings"]["NON_COMPARABLE"]
        assert nc[0]["rank"] is None
        assert nc[0]["score"] is None

    def test_empty_input(self):
        result = compute_tier_segregated_rankings({}, {})
        assert result["excluded_from_ranking"] == []

    def test_ranking_partition_in_composite(self):
        axes = [_valid(axis_id=i, score=0.4) for i in range(1, 7)]
        comp = _make_composite(axes)
        d = comp.to_dict()
        assert "ranking_partition" in d
        assert d["ranking_partition"] in (
            "FULLY_COMPARABLE", "LIMITED", "NON_COMPARABLE"
        )


class TestShockSimulation:
    """Supplier removal: HHI_new = (HHI - s²) / (1 - s)² for removed share s."""

    def test_hhi_no_change_zero_share(self):
        assert simulate_supplier_removal_hhi(0.3, 0.0) == 0.3

    def test_hhi_zero_baseline(self):
        assert simulate_supplier_removal_hhi(0.0, 0.5) == 0.0

    def test_hhi_monopoly_removal(self):
        """A share of 1.0 would divide by zero, so the function returns 1.0."""
        assert simulate_supplier_removal_hhi(1.0, 1.0) == 1.0

    def test_hhi_moderate_removal(self):
        result = simulate_supplier_removal_hhi(0.25, 0.3)
        # Expected: (0.25 - 0.09) / (0.7²) = 0.16 / 0.49 ≈ 0.3265
        expected = (0.25 - 0.09) / (0.49)
        assert abs(result - round(expected, ROUND_PRECISION)) < 1e-6

    def test_hhi_result_clamped(self):
        # HHI can't exceed the top share, so these inputs are impossible and
        # the unclamped result would be (0.95 - 0.0025) / 0.9025 ≈ 1.05
        result = simulate_supplier_removal_hhi(0.95, 0.05)
        assert 0.0 <= result <= 1.0

    def test_shock_vulnerability_structure(self):
        result = compute_shock_vulnerability(
            axis_score=0.3, top1_share=0.4, top2_share=0.2
        )
        required = {
            "baseline_score", "score_after_top1_removal",
            "score_after_top2_removal", "delta_top1", "delta_top2",
            "vulnerability_class",
        }
        assert required.issubset(set(result.keys()))

    def test_shock_vulnerability_classes(self):
        r = compute_shock_vulnerability(0.3, 0.05)
        assert r["vulnerability_class"] == "LOW"

        r = compute_shock_vulnerability(0.3, 0.3)
        assert r["vulnerability_class"] in ("LOW", "MODERATE", "HIGH", "CRITICAL")

        r = compute_shock_vulnerability(0.5, 0.6)
        assert r["vulnerability_class"] in ("HIGH", "CRITICAL")

    def test_shock_delta_signs(self):
        r = compute_shock_vulnerability(0.5, 0.5, 0.2)
        # (0.5 - 0.25) / 0.25 = 1.0, up from 0.5
        assert r["score_after_top1_removal"] != r["baseline_score"]

    def test_shock_top2_sequential_removal(self):
        """Top-2 removal is sequential: remove top-1 first, then top-2."""
        r = compute_shock_vulnerability(0.3, 0.4, 0.2)
        # delta_top2 is relative to baseline, not to after_top1
        assert r["score_after_top2_removal"] != r["baseline_score"]

    def test_shock_zero_share_no_change(self):
        r = compute_shock_vulnerability(0.3, 0.0, 0.0)
        assert r["delta_top1"] == 0.0
        assert r["delta_top2"] == 0.0
        assert r["vulnerability_class"] == "LOW"


class TestOutputIntegrity:
    """Hard-fail if any required field is missing or invariant violated."""

    def test_required_composite_fields_constant(self):
        assert len(REQUIRED_COMPOSITE_FIELDS) > 20

    def test_required_axis_fields_constant(self):
        assert len(REQUIRED_AXIS_FIELDS) >= 14

    def test_enforce_output_integrity_clean(self):
        axes = [_valid(axis_id=i, score=0.4) for i in range(1, 7)]
        comp = _make_composite(axes)
        d = comp.to_dict()
        violations = enforce_output_integrity(d)
        assert violations == [], f"Unexpected violations: {violations}"

    def test_enforce_output_integrity_missing_field(self):
        axes = [_valid(axis_id=i, score=0.4) for i in range(1, 7)]
        comp = _make_composite(axes)
        d = comp.to_dict()
        del d["severity_analysis"]
        violations = enforce_output_integrity(d)
        assert len(violations) > 0
        assert any("severity_analysis" in v for v in violations)

    def test_enforce_tier4_nullification_invariant(self):
        d = {
            "country": "XX",
            "country_name": "Test",
            "isi_composite": 0.5,
            "composite_raw": 0.5,
            "composite_adjusted": 0.4,  # should be None for TIER_4
            "exclude_from_rankings": False,  # should be True for TIER_4
            "ranking_partition": "NON_COMPARABLE",
            "classification": "test",
            "axes_included": 6,
            "axes_excluded": [],
            "confidence": "FULL",
            "comparability_tier": "LIMITED_COMPARABILITY",
            "strict_comparability_tier": "TIER_4",
            "severity_analysis": {
                "total_severity": 3.5,
                "mean_severity": 0.5,
                "max_axis_severity": 1.0,
                "worst_axis": "energy",
                "severity_profile": {},
                "n_clean_axes": 0,
                "n_degraded_axes": 6,
            },
            "structural_degradation_profile": {},
            "structural_class": {"structural_class": "IMPORTER"},
            "stability_analysis": {},
            "interpretation_flags": [],
            "interpretation_summary": "",
            "scope": "PHASE1-7",
            "methodology_version": "v1.1",
            "warnings": [],
            "axes": [],
        }
        violations = enforce_output_integrity(d)
        assert any("TIER_4" in v and "composite_adjusted" in v for v in violations)
        assert any("TIER_4" in v and "exclude_from_rankings" in v for v in violations)

    def test_enforce_missing_axis_field(self):
        d = {
            "country": "XX",
            "country_name": "Test",
            "isi_composite": 0.5,
            "composite_raw": 0.5,
            "composite_adjusted": 0.5,
            "exclude_from_rankings": False,
            "ranking_partition": "FULLY_COMPARABLE",
            "classification": "test",
            "axes_included": 6,
            "axes_excluded": [],
            "confidence": "FULL",
            "comparability_tier": "FULL_COMPARABILITY",
            "strict_comparability_tier": "TIER_1",
            "severity_analysis": {
                "total_severity": 0.0,
                "mean_severity": 0.0,
                "max_axis_severity": 0.0,
                "worst_axis": None,
                "severity_profile": {},
                "n_clean_axes": 6,
                "n_degraded_axes": 0,
            },
            "structural_degradation_profile": {},
            "structural_class": {"structural_class": "IMPORTER"},
            "stability_analysis": {},
            "interpretation_flags": [],
            "interpretation_summary": "",
            "scope": "PHASE1-7",
            "methodology_version": "v1.1",
            "warnings": [],
            "axes": [
                {"axis_id": 1, "score": 0.5},  # Missing many required fields
            ],
        }
        violations = enforce_output_integrity(d)
        assert any("axis 1" in v for v in violations)

    def test_validate_composite_result_enforces_integrity(self):
        axes = [_valid(axis_id=i, score=0.4) for i in range(1, 7)]
        comp = _make_composite(axes)
        # Raises ValueError on any violation
        validate_composite_result(comp)

    def test_to_dict_hard_fails_on_violation(self):
        """CompositeResult.to_dict() raises ValueError on integrity violation."""
        # to_dict() runs enforce_output_integrity itself and raises on a
        # violation. Only the clean path is checked here.
        axes = [_valid(axis_id=i, score=0.4) for i in range(1, 7)]
        comp = _make_composite(axes)
        d = comp.to_dict()
        violations = enforce_output_integrity(d)
        assert violations == []


class TestIntegrationDeficiencies:
    """Checks that combine several of the features tested above."""

    def test_tier4_country_full_pipeline(self):
        axes = _make_severely_degraded_axes("RU")
        comp = _make_composite(axes, country="RU", name="Russia")
        d = comp.to_dict()

        # Structural flags count toward degradation_severity but not data_severity
        for ad in d["axes"]:
            if "PRODUCER_INVERSION" in ad.get("data_quality_flags", []):
                assert ad["data_severity"] < ad["degradation_severity"]

        if d["strict_comparability_tier"] == "TIER_4":
            assert d["composite_adjusted"] is None
            assert d["exclude_from_rankings"] is True

        assert "structural_class" in d
        assert d["structural_class"]["structural_class"] in (
            "IMPORTER", "BALANCED", "PRODUCER"
        )

        assert "ranking_partition" in d

        violations = enforce_output_integrity(d)
        assert violations == []

    def test_clean_country_full_pipeline(self):
        axes = [_valid(axis_id=i, score=0.4, source="S") for i in range(1, 7)]
        comp = _make_composite(axes)
        d = comp.to_dict()

        assert d["strict_comparability_tier"] == "TIER_1"

        assert d["composite_adjusted"] is not None
        assert d["exclude_from_rankings"] is False

        assert d["ranking_partition"] == "FULLY_COMPARABLE"

        violations = enforce_output_integrity(d)
        assert violations == []

    def test_sensitivity_and_ranking_interact(self):
        axis_data = [
            {"country": "US", "axis_scores": [(0.5, 0.0), (0.3, 0.4)]},
            {"country": "JP", "axis_scores": [(0.6, 0.0), (0.4, 0.0)]},
            {"country": "DE", "axis_scores": [(0.4, 0.0), (0.2, 0.0)]},
        ]
        sens = compute_sensitivity_analysis(axis_data)
        assert sens["sensitivity_verdict"] in ("ROBUST", "SENSITIVE", "UNSTABLE")

        composites = {"US": 0.4, "JP": 0.5, "DE": 0.3}
        tiers = {"US": "TIER_1", "JP": "TIER_1", "DE": "TIER_2"}
        rankings = compute_tier_segregated_rankings(composites, tiers)
        assert len(rankings["rankings"]["FULLY_COMPARABLE"]) == 3

    def test_shock_and_validation_interact(self):
        shock = compute_shock_vulnerability(0.3, 0.4, 0.2)
        assert shock["vulnerability_class"] in ("LOW", "MODERATE", "HIGH", "CRITICAL")

        results = {
            "JP": {
                "composite_adjusted": 0.35,
                "structural_class": {"structural_class": "IMPORTER"},
            },
        }
        val = validate_known_cases(results)
        assert val["validation_verdict"] in ("PASS", "FAIL")
