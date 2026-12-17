"""
Tests that the epistemic arbiter is wired into the production export
pipeline and that its verdicts bind the output.
"""

from __future__ import annotations

import ast
import unittest
from pathlib import Path
from typing import Any

from backend.epistemic_arbiter import (
    ArbiterStatus,
    adjudicate,
    validate_output_against_arbiter,
    ARBITER_STATUS_ORDER,
)
from backend.publishability import (
    PublishabilityStatus,
    assess_publishability,
)
from backend.truth_resolver import resolve_truth, TruthStatus
from backend.enforcement_matrix import apply_enforcement


BACKEND_DIR = Path(__file__).resolve().parent.parent / "backend"


class TestArbiterImportedByExport(unittest.TestCase):
    def test_arbiter_imported(self):
        source = (BACKEND_DIR / "export_snapshot.py").read_text()
        self.assertIn("epistemic_arbiter", source)

    def test_arbiter_import_is_adjudicate(self):
        source = (BACKEND_DIR / "export_snapshot.py").read_text()
        self.assertIn("adjudicate", source)

    def test_publishability_imported(self):
        source = (BACKEND_DIR / "export_snapshot.py").read_text()
        self.assertIn("publishability", source)

    def test_arbiter_import_via_ast(self):
        """Require a real import statement, not just a mention of the module name."""
        source = (BACKEND_DIR / "export_snapshot.py").read_text()
        tree = ast.parse(source)
        found = False
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                if node.module and "epistemic_arbiter" in node.module:
                    found = True
                    break
        self.assertTrue(
            found,
            "export_snapshot.py does not have an actual import from epistemic_arbiter"
        )


class TestArbiterVerdictInOutput(unittest.TestCase):
    """arbiter_verdict must appear in build_country_json return dict."""

    def test_arbiter_verdict_key_in_source(self):
        source = (BACKEND_DIR / "export_snapshot.py").read_text()
        self.assertIn('"arbiter_verdict"', source)

    def test_publishability_key_in_source(self):
        source = (BACKEND_DIR / "export_snapshot.py").read_text()
        self.assertIn('"publishability"', source)

    def test_arbiter_verdict_fields_complete(self):
        verdict = adjudicate(country="DE")
        required_fields = {
            "country", "final_epistemic_status", "final_confidence_cap",
            "final_publishability", "final_allowed_claims",
            "final_forbidden_claims", "final_required_warnings",
            "final_bounds", "binding_constraints", "arbiter_reasoning",
            "fault_scope", "scoped_publishability",
            "n_inputs_evaluated", "n_reasons", "n_warnings",
            "n_forbidden_claims", "n_allowed_claims",
            "n_binding_constraints", "honesty_note",
        }
        missing = required_fields - set(verdict.keys())
        self.assertEqual(
            missing, set(),
            f"Arbiter verdict missing fields: {sorted(missing)}"
        )


class TestSafeModeDerivesFromArbiter(unittest.TestCase):
    """Safe mode must be driven by arbiter verdict, not duplicated logic."""

    def test_safe_mode_mentions_arbiter(self):
        source = (BACKEND_DIR / "export_snapshot.py").read_text()
        safe_mode_idx = source.find("safe_mode_ranking_hidden = False")
        self.assertGreater(safe_mode_idx, 0, "safe mode section not found")
        safe_mode_section = source[safe_mode_idx:safe_mode_idx + 2000]
        self.assertIn("arbiter", safe_mode_section.lower())

    def test_arbiter_forbidden_claims_drive_ranking_hidden(self):
        verdict = adjudicate(
            country="DE",
            governance={"governance_tier": "NON_COMPARABLE", "ranking_eligible": False},
        )
        self.assertIn("ranking", verdict["final_forbidden_claims"])

    def test_arbiter_blocked_generates_warning(self):
        verdict = adjudicate(
            country="DE",
            runtime_status={
                "pipeline_status": "FAILED",
                "failed_layers": ["governance"],
                "degraded_layers": [],
            },
        )
        self.assertEqual(verdict["final_epistemic_status"], ArbiterStatus.BLOCKED)


class TestArbiterMonotonicity(unittest.TestCase):
    """Arbiter verdict must be at least as restrictive as truth resolution."""

    def _build_enforcement_state(self, **overrides: Any) -> dict[str, Any]:
        state = {
            "governance": {"governance_tier": "FULLY_COMPARABLE", "ranking_eligible": True,
                           "cross_country_comparable": True},
            "decision_usability": {"decision_usability_class": "FULL_USABILITY"},
            "construct_enforcement": {"composite_producible": True, "n_valid": 6, "n_degraded": 0, "n_invalid": 0},
            "external_validation": {"overall_alignment": "ALIGNED"},
            "failure_visibility": {"trust_level": "FULL_TRUST"},
            "reality_conflicts": {"has_critical": False, "n_conflicts": 0},
            "invariant_assessment": {"has_critical": False, "n_violations": 0},
            "alignment_sensitivity": {"stability_class": "STABLE"},
        }
        state.update(overrides)
        return state

    def test_healthy_pipeline_arbiter_is_valid(self):
        """Healthy pipeline: VALID, FLAGGED or RESTRICTED, never SUPPRESSED or BLOCKED."""
        state = self._build_enforcement_state()
        enforcement = apply_enforcement(state)
        truth = resolve_truth(state, enforcement)

        verdict = adjudicate(
            country="DE",
            truth_resolution=truth,
            governance=state["governance"],
            runtime_status={
                "pipeline_status": "HEALTHY",
                "degraded_layers": [],
                "failed_layers": [],
            },
        )
        self.assertIn(
            verdict["final_epistemic_status"],
            {ArbiterStatus.VALID, ArbiterStatus.RESTRICTED, ArbiterStatus.FLAGGED},
        )

    def test_blocked_truth_means_blocked_arbiter(self):
        truth = {
            "truth_status": TruthStatus.INVALID,
            "export_blocked": True,
            "final_governance_tier": "NON_COMPARABLE",
            "final_ranking_eligible": False,
            "final_cross_country_comparable": False,
            "final_composite_suppressed": True,
        }
        verdict = adjudicate(country="DE", truth_resolution=truth)
        self.assertEqual(verdict["final_epistemic_status"], ArbiterStatus.BLOCKED)

    def test_non_comparable_truth_suppresses_arbiter(self):
        verdict = adjudicate(
            country="DE",
            governance={"governance_tier": "NON_COMPARABLE", "ranking_eligible": False},
        )
        self.assertIn(
            verdict["final_epistemic_status"],
            {ArbiterStatus.SUPPRESSED, ArbiterStatus.BLOCKED},
        )

    def test_arbiter_never_weaker_than_truth(self):
        truth = {
            "truth_status": TruthStatus.DEGRADED,
            "n_conflicts": 3,
            "export_blocked": False,
            "final_governance_tier": "LOW_CONFIDENCE",
            "final_ranking_eligible": False,
        }
        verdict = adjudicate(country="DE", truth_resolution=truth)
        self.assertGreaterEqual(
            ARBITER_STATUS_ORDER.get(verdict["final_epistemic_status"], 0),
            ARBITER_STATUS_ORDER.get(ArbiterStatus.RESTRICTED, 1),
        )

    def test_critical_reality_conflict_suppresses(self):
        verdict = adjudicate(
            country="DE",
            reality_conflicts={"has_critical": True, "n_conflicts": 2},
        )
        self.assertIn(
            verdict["final_epistemic_status"],
            {ArbiterStatus.SUPPRESSED, ArbiterStatus.BLOCKED},
        )

    def test_no_trust_failure_visibility_suppresses(self):
        verdict = adjudicate(
            country="DE",
            failure_visibility={"trust_level": "NO_TRUST"},
        )
        self.assertIn(
            verdict["final_epistemic_status"],
            {ArbiterStatus.SUPPRESSED, ArbiterStatus.BLOCKED},
        )

    def test_invariant_violation_blocks(self):
        verdict = adjudicate(
            country="DE",
            invariant_report={"passed": False, "n_violations": 2, "violation_ids": ["INV-001", "INV-002"]},
        )
        self.assertEqual(verdict["final_epistemic_status"], ArbiterStatus.BLOCKED)


class TestAntiLaundering(unittest.TestCase):
    """Forbidden claims must not leak through output validation."""

    def test_ranking_forbidden_catches_ranking_in_output(self):
        verdict = adjudicate(
            country="DE",
            governance={"governance_tier": "NON_COMPARABLE", "ranking_eligible": False},
        )
        self.assertIn("ranking", verdict["final_forbidden_claims"])

        output = {"ranking_eligible": True, "rank": 5}
        validation = validate_output_against_arbiter(output, verdict)
        self.assertFalse(validation["passed"])
        self.assertGreater(validation["n_violations"], 0)

    def test_comparison_forbidden_catches_comparable_output(self):
        verdict = adjudicate(
            country="DE",
            governance={"governance_tier": "NON_COMPARABLE", "ranking_eligible": False},
        )
        self.assertIn("comparison", verdict["final_forbidden_claims"])

        output = {"cross_country_comparable": True}
        validation = validate_output_against_arbiter(output, verdict)
        self.assertFalse(validation["passed"])

    def test_clean_output_passes_validation(self):
        verdict = adjudicate(country="DE")
        output = {"warnings": []}
        validation = validate_output_against_arbiter(output, verdict)
        self.assertTrue(validation["passed"])

    def test_blocked_output_with_published_flag_fails(self):
        verdict = adjudicate(
            country="DE",
            runtime_status={
                "pipeline_status": "FAILED",
                "failed_layers": ["governance"],
                "degraded_layers": [],
            },
        )
        self.assertEqual(verdict["final_epistemic_status"], ArbiterStatus.BLOCKED)

        output = {"is_published": True}
        validation = validate_output_against_arbiter(output, verdict)
        self.assertFalse(validation["passed"])

    def test_confidence_cap_exceeded_fails(self):
        verdict = adjudicate(
            country="DE",
            governance={"governance_tier": "LOW_CONFIDENCE", "ranking_eligible": False},
        )
        cap = verdict["final_confidence_cap"]
        self.assertLess(cap, 1.0)

        output = {"confidence": 0.99}
        validation = validate_output_against_arbiter(output, verdict)
        self.assertFalse(validation["passed"])


class TestArbiterAdversarial(unittest.TestCase):
    """Adversarial inputs must not crash or weaken the arbiter."""

    def test_all_none_inputs(self):
        """No inputs means no evidence to restrict, so the verdict is VALID."""
        verdict = adjudicate(country="DE")
        self.assertEqual(verdict["final_epistemic_status"], ArbiterStatus.VALID)
        self.assertEqual(verdict["n_inputs_evaluated"], 0)

    def test_all_hostile_inputs(self):
        verdict = adjudicate(
            country="DE",
            runtime_status={
                "pipeline_status": "FAILED",
                "failed_layers": ["everything"],
                "degraded_layers": ["also_everything"],
            },
            truth_resolution={
                "truth_status": "INVALID",
                "export_blocked": True,
                "final_governance_tier": "NON_COMPARABLE",
                "final_ranking_eligible": False,
            },
            governance={"governance_tier": "NON_COMPARABLE", "ranking_eligible": False},
            failure_visibility={"trust_level": "NO_TRUST"},
            invariant_report={"passed": False, "n_violations": 10, "violation_ids": ["X"]},
            reality_conflicts={"has_critical": True, "n_conflicts": 5},
            publishability_result={"publishability_status": "NOT_PUBLISHABLE"},
        )
        self.assertEqual(verdict["final_epistemic_status"], ArbiterStatus.BLOCKED)
        self.assertEqual(verdict["final_publishability"], "NOT_PUBLISHABLE")
        self.assertEqual(verdict["final_confidence_cap"], 0.0)
        self.assertGreater(len(verdict["final_forbidden_claims"]), 0)

    def test_empty_dicts_dont_crash(self):
        verdict = adjudicate(
            country="DE",
            runtime_status={},
            truth_resolution={},
            governance={},
            failure_visibility={},
            invariant_report={},
            reality_conflicts={},
        )
        self.assertIn(
            verdict["final_epistemic_status"], 
            set(ARBITER_STATUS_ORDER.keys()),
        )

    def test_garbage_governance_tier(self):
        """Unknown governance tier should not crash."""
        verdict = adjudicate(
            country="DE",
            governance={"governance_tier": "ABSOLUTELY_BOGUS", "ranking_eligible": True},
        )
        self.assertIn(verdict["final_epistemic_status"], set(ARBITER_STATUS_ORDER.keys()))

    def test_all_27_countries_produce_valid_verdicts(self):
        from backend.constants import EU27_CODES
        for country in sorted(EU27_CODES):
            verdict = adjudicate(country=country)
            self.assertIn(
                verdict["final_epistemic_status"],
                set(ARBITER_STATUS_ORDER.keys()),
                f"Country {country} produced invalid arbiter status"
            )
            self.assertEqual(verdict["country"], country)

    def test_confidence_cap_never_negative(self):
        for gov_tier in ["FULLY_COMPARABLE", "LOW_CONFIDENCE", "NON_COMPARABLE"]:
            for trust in ["FULL_TRUST", "LOW_TRUST", "NO_TRUST"]:
                verdict = adjudicate(
                    country="DE",
                    governance={"governance_tier": gov_tier, "ranking_eligible": False},
                    failure_visibility={"trust_level": trust},
                )
                self.assertGreaterEqual(
                    verdict["final_confidence_cap"], 0.0,
                    f"Negative confidence cap for tier={gov_tier}, trust={trust}"
                )

    def test_confidence_cap_never_above_one(self):
        verdict = adjudicate(country="DE")
        self.assertLessEqual(verdict["final_confidence_cap"], 1.0)


class TestPublishabilityWiring(unittest.TestCase):
    def test_publishability_imported_by_export(self):
        source = (BACKEND_DIR / "export_snapshot.py").read_text()
        tree = ast.parse(source)
        found = False
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                if node.module and "publishability" in node.module:
                    found = True
                    break
        self.assertTrue(found, "export_snapshot.py does not import publishability")

    def test_publishability_key_in_country_json(self):
        source = (BACKEND_DIR / "export_snapshot.py").read_text()
        self.assertIn('"publishability":', source)

    def test_blocked_truth_means_not_publishable(self):
        result = assess_publishability(
            country="DE",
            truth_result={"truth_status": "INVALID", "export_blocked": True},
        )
        self.assertEqual(result["publishability_status"], PublishabilityStatus.NOT_PUBLISHABLE)

    def test_non_comparable_means_not_publishable(self):
        result = assess_publishability(
            country="DE",
            truth_result={
                "truth_status": "VALID",
                "export_blocked": False,
                "final_governance_tier": "NON_COMPARABLE",
            },
        )
        self.assertEqual(result["publishability_status"], PublishabilityStatus.NOT_PUBLISHABLE)

    def test_clean_input_is_publishable(self):
        result = assess_publishability(country="DE")
        self.assertEqual(result["publishability_status"], PublishabilityStatus.PUBLISHABLE)

    def test_degraded_truth_requires_caveats(self):
        result = assess_publishability(
            country="DE",
            truth_result={
                "truth_status": "DEGRADED",
                "n_conflicts": 2,
                "export_blocked": False,
                "final_governance_tier": "FULLY_COMPARABLE",
            },
        )
        self.assertEqual(
            result["publishability_status"],
            PublishabilityStatus.PUBLISHABLE_WITH_CAVEATS,
        )


class TestAuthorityCoherence(unittest.TestCase):
    """There must be no contradictions between truth, arbiter, and safe_mode."""

    def test_arbiter_publishability_consistent_with_status(self):
        # VALID: publishable
        v1 = adjudicate(country="DE")
        self.assertEqual(v1["final_publishability"], "PUBLISHABLE")

        # BLOCKED: not publishable
        v2 = adjudicate(
            country="DE",
            runtime_status={"pipeline_status": "FAILED", "failed_layers": ["x"], "degraded_layers": []},
        )
        self.assertEqual(v2["final_publishability"], "NOT_PUBLISHABLE")

        # SUPPRESSED: not publishable
        v3 = adjudicate(
            country="DE",
            governance={"governance_tier": "NON_COMPARABLE", "ranking_eligible": False},
        )
        self.assertEqual(v3["final_publishability"], "NOT_PUBLISHABLE")

    def test_forbidden_claims_subset_of_known_claims(self):
        known_claims = {
            "ranking", "comparison", "policy_claim", "composite",
            "country_ordering", "publication",
        }
        verdict = adjudicate(
            country="DE",
            governance={"governance_tier": "NON_COMPARABLE", "ranking_eligible": False},
            truth_resolution={"truth_status": "INVALID", "export_blocked": True},
        )
        for claim in verdict["final_forbidden_claims"]:
            self.assertIn(
                claim, known_claims,
                f"Unknown forbidden claim: {claim}"
            )

    def test_allowed_and_forbidden_never_overlap(self):
        for gov_tier in ["FULLY_COMPARABLE", "LOW_CONFIDENCE", "NON_COMPARABLE"]:
            verdict = adjudicate(
                country="DE",
                governance={"governance_tier": gov_tier, "ranking_eligible": gov_tier == "FULLY_COMPARABLE"},
            )
            allowed = set(verdict["final_allowed_claims"])
            forbidden = set(verdict["final_forbidden_claims"])
            overlap = allowed & forbidden
            self.assertEqual(
                overlap, set(),
                f"Claims both allowed AND forbidden for tier={gov_tier}: {overlap}"
            )

    def test_n_inputs_matches_non_none_count(self):
        verdict = adjudicate(
            country="DE",
            runtime_status={"pipeline_status": "HEALTHY", "degraded_layers": [], "failed_layers": []},
            governance={"governance_tier": "FULLY_COMPARABLE", "ranking_eligible": True},
            reality_conflicts={"has_critical": False, "n_conflicts": 0},
        )
        self.assertEqual(verdict["n_inputs_evaluated"], 3)

    def test_honesty_note_always_present(self):
        verdict = adjudicate(country="DE")
        self.assertIn("honesty_note", verdict)
        self.assertGreater(len(verdict["honesty_note"]), 0)

    def test_arbiter_verdict_is_final(self):
        """Every output field is present even when inputs are degraded."""
        verdict = adjudicate(
            country="DE",
            runtime_status={"pipeline_status": "DEGRADED", "degraded_layers": ["x"], "failed_layers": []},
            governance={"governance_tier": "LOW_CONFIDENCE", "ranking_eligible": False},
        )
        self.assertIn("final_epistemic_status", verdict)
        self.assertIn("final_confidence_cap", verdict)
        self.assertIn("final_publishability", verdict)
        self.assertIn("final_allowed_claims", verdict)
        self.assertIn("final_forbidden_claims", verdict)
        self.assertIn("final_required_warnings", verdict)
        self.assertIn("binding_constraints", verdict)
        self.assertIn("arbiter_reasoning", verdict)
        self.assertIn("fault_scope", verdict)
        self.assertIn("scoped_publishability", verdict)


class TestMultiInputInteraction(unittest.TestCase):
    def test_degraded_plus_low_confidence_stacks(self):
        verdict = adjudicate(
            country="DE",
            runtime_status={"pipeline_status": "DEGRADED", "degraded_layers": ["x"], "failed_layers": []},
            governance={"governance_tier": "LOW_CONFIDENCE", "ranking_eligible": False},
        )
        self.assertGreaterEqual(
            ARBITER_STATUS_ORDER.get(verdict["final_epistemic_status"], 0),
            ARBITER_STATUS_ORDER[ArbiterStatus.RESTRICTED],
        )

    def test_multiple_weak_signals_accumulate(self):
        verdict = adjudicate(
            country="DE",
            runtime_status={"pipeline_status": "DEGRADED", "degraded_layers": ["x"], "failed_layers": []},
            reality_conflicts={"has_critical": False, "n_conflicts": 3},
            failure_visibility={"trust_level": "GUARDED_TRUST"},
        )
        self.assertGreaterEqual(
            ARBITER_STATUS_ORDER.get(verdict["final_epistemic_status"], 0),
            ARBITER_STATUS_ORDER[ArbiterStatus.FLAGGED],
        )

    def test_one_block_overrides_all_valid(self):
        verdict = adjudicate(
            country="DE",
            runtime_status={"pipeline_status": "HEALTHY", "degraded_layers": [], "failed_layers": []},
            governance={"governance_tier": "FULLY_COMPARABLE", "ranking_eligible": True},
            # A failed invariant check alone is enough to block.
            invariant_report={"passed": False, "n_violations": 1, "violation_ids": ["X"]},
        )
        self.assertEqual(verdict["final_epistemic_status"], ArbiterStatus.BLOCKED)


class TestExportPipelineIntegrity(unittest.TestCase):
    def test_authority_chain_order_in_export(self):
        """export_snapshot.py must call enforcement, truth, publishability and the arbiter in that order."""
        source = (BACKEND_DIR / "export_snapshot.py").read_text()
        enforcement_pos = source.find("apply_enforcement")
        truth_pos = source.find("resolve_truth")
        publishability_pos = source.find("_compute_publishability")
        arbiter_pos = source.find("_compute_arbiter_verdict")

        self.assertGreater(enforcement_pos, 0, "apply_enforcement not found")
        self.assertGreater(truth_pos, 0, "resolve_truth not found")
        self.assertGreater(publishability_pos, 0, "_compute_publishability not found")
        self.assertGreater(arbiter_pos, 0, "_compute_arbiter_verdict not found")

        self.assertLess(
            enforcement_pos, truth_pos,
            "enforcement must come before truth_resolver"
        )
        self.assertLess(
            truth_pos, publishability_pos,
            "truth_resolver must come before publishability"
        )
        self.assertLess(
            publishability_pos, arbiter_pos,
            "publishability must come before arbiter"
        )

    def test_no_parallel_authority_systems(self):
        source = (BACKEND_DIR / "export_snapshot.py").read_text()
        # Safe mode should read arbiter_status rather than derive its own verdict.
        self.assertIn("arbiter_verdict", source)
        self.assertIn("arbiter_status", source)

    def test_compute_arbiter_verdict_helper_exists(self):
        source = (BACKEND_DIR / "export_snapshot.py").read_text()
        self.assertIn("def _compute_arbiter_verdict(", source)

    def test_compute_publishability_helper_exists(self):
        source = (BACKEND_DIR / "export_snapshot.py").read_text()
        self.assertIn("def _compute_publishability(", source)


if __name__ == "__main__":
    unittest.main()
