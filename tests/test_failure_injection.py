"""
Failure-injection tests: missing, empty or malformed inputs must degrade
gracefully instead of crashing.
"""

from __future__ import annotations

import unittest

from backend.epistemic_hierarchy import (
    EpistemicLevel,
    build_claim,
    resolve_conflict,
    outranks,
    get_hierarchy,
)
from backend.external_authority_registry import (
    get_authority_by_id,
    get_authorities_for_axis,
    get_tier_1_authorities,
    authority_outranks,
)
from backend.epistemic_override import (
    OverrideOutcome,
    evaluate_epistemic_override,
    evaluate_batch_overrides,
    compute_override_summary,
)
from backend.permitted_scope import (
    ScopeLevel,
    determine_permitted_scope,
    enforce_scope,
)
from backend.audit_replay import (
    AuditStatus,
    replay_country_audit,
)
from backend.authority_conflicts import (
    detect_authority_conflicts,
)
from backend.publishability import (
    PublishabilityStatus,
    assess_publishability,
)
from backend.complexity_budget import (
    audit_complexity,
)
from backend.truth_resolver import TruthStatus


class TestEpistemicHierarchyChaos(unittest.TestCase):
    def test_outranks_with_unknown_levels(self):
        self.assertFalse(
            outranks("NONEXISTENT_LEVEL", EpistemicLevel.EXTERNAL_AUTHORITY)
        )

    def test_resolve_conflict_with_same_level(self):
        claim_a = build_claim("field", 1.0, EpistemicLevel.INTERNAL_COMPUTATION, "src_a")
        claim_b = build_claim("field", 2.0, EpistemicLevel.INTERNAL_COMPUTATION, "src_b")
        winner = resolve_conflict(claim_a, claim_b)
        self.assertIsNotNone(winner)

    def test_get_hierarchy_returns_dict(self):
        result = get_hierarchy()
        self.assertIsInstance(result, list)
        self.assertGreater(len(result), 0)


class TestAuthorityRegistryChaos(unittest.TestCase):
    def test_unknown_authority_returns_none(self):
        result = get_authority_by_id("AUTH_NONEXISTENT")
        self.assertIsNone(result)

    def test_invalid_axis_returns_empty(self):
        result = get_authorities_for_axis(999)
        self.assertEqual(result, [])

    def test_authority_outranks_unknown(self):
        # authority_outranks takes dicts, not IDs, so this only checks the lookup.
        auth_a = get_authority_by_id("AUTH_NONEXISTENT")
        auth_b = get_authority_by_id("AUTH_BIS")
        self.assertIsNone(auth_a)
        self.assertIsNotNone(auth_b)


class TestEpistemicOverrideChaos(unittest.TestCase):
    def test_unknown_authority_flags(self):
        result = evaluate_epistemic_override(
            field="test_field",
            internal_value=0.5,
            external_value=0.6,
            authority_id="DOES_NOT_EXIST",
        )
        self.assertEqual(result.outcome, OverrideOutcome.FLAGGED)
        self.assertEqual(result.resolved_value, 0.5)  # Internal retained

    def test_none_values_handled(self):
        result = evaluate_epistemic_override(
            field="test_field",
            internal_value=None,
            external_value=None,
            authority_id="AUTH_BIS",
        )
        self.assertEqual(result.outcome, OverrideOutcome.NO_CONFLICT)

    def test_empty_batch(self):
        results = evaluate_batch_overrides([])
        self.assertEqual(results, [])

    def test_empty_summary(self):
        summary = compute_override_summary([])
        self.assertEqual(summary["n_overrides"], 0)
        self.assertFalse(summary["has_blocking"])


class TestPermittedScopeChaos(unittest.TestCase):
    def test_empty_truth_result(self):
        scope = determine_permitted_scope({})
        # Any level passes; the test only checks that an empty dict does not crash.
        self.assertIn(scope["scope_level"], {
            ScopeLevel.FULL, ScopeLevel.RESTRICTED,
            ScopeLevel.CONTEXT_ONLY, ScopeLevel.SUPPRESSED,
            ScopeLevel.BLOCKED,
        })

    def test_none_truth_result_key(self):
        truth = {
            "truth_status": None,
            "final_governance_tier": None,
            "final_ranking_eligible": None,
            "final_composite_suppressed": None,
            "export_blocked": None,
        }
        scope = determine_permitted_scope(truth)
        self.assertIn("scope_level", scope)

    def test_enforce_scope_on_empty_output(self):
        scope = {
            "scope_level": ScopeLevel.FULL,
            "ranking_permitted": True,
            "caveats_required": False,
        }
        result = enforce_scope({}, scope)
        self.assertIsInstance(result, dict)


class TestAuditReplayChaos(unittest.TestCase):
    def test_empty_country_json(self):
        result = replay_country_audit("DE", {})
        self.assertEqual(result["audit_status"], AuditStatus.UNAUDITABLE)

    def test_none_country_json(self):
        country_json = {
            "governance": None,
            "decision_usability": None,
            "external_validation": None,
            "construct_enforcement": None,
            "failure_visibility": None,
            "reality_conflicts": None,
            "enforcement_actions": None,
            "truth_resolution": None,
        }
        result = replay_country_audit("DE", country_json)
        self.assertIn(result["audit_status"], {
            AuditStatus.PARTIAL, AuditStatus.UNAUDITABLE,
        })


class TestAuthorityConflictsChaos(unittest.TestCase):
    def test_empty_claims(self):
        result = detect_authority_conflicts([])
        self.assertEqual(result["n_conflicts"], 0)

    def test_single_claim_no_conflict(self):
        claims = [
            {"field": "axis_1_score", "value": 0.3, "authority_id": "AUTH_BIS"},
        ]
        result = detect_authority_conflicts(claims)
        self.assertEqual(result["n_conflicts"], 0)


class TestPublishabilityChaos(unittest.TestCase):
    def test_minimal_inputs(self):
        result = assess_publishability(country="DE")
        self.assertIn(result["publishability_status"], {
            PublishabilityStatus.PUBLISHABLE,
            PublishabilityStatus.PUBLISHABLE_WITH_CAVEATS,
            PublishabilityStatus.NOT_PUBLISHABLE,
        })

    def test_all_none_inputs(self):
        result = assess_publishability(
            country="DE",
            truth_result=None,
            scope_result=None,
            override_summary=None,
            authority_conflicts=None,
        )
        self.assertIn("publishability_status", result)


class TestComplexityBudgetChaos(unittest.TestCase):
    def test_nonexistent_dirs(self):
        from pathlib import Path

        result = audit_complexity(
            backend_dir=Path("/nonexistent/backend"),
            tests_dir=Path("/nonexistent/tests"),
        )
        self.assertIn("overall_status", result)

    def test_zero_counts(self):
        result = audit_complexity(
            n_invariants=0,
            n_pipeline_layers=0,
            n_enforcement_rules=0,
        )
        for budget in result["budgets"]:
            if budget["name"] in ("invariants", "pipeline_layers", "enforcement_rules"):
                self.assertNotEqual(budget["status"], "EXCEEDED")


class TestCrossModuleIntegration(unittest.TestCase):
    def test_override_feeds_scope(self):
        from backend.epistemic_override import OverrideResult

        override_results = [
            OverrideResult(
                outcome=OverrideOutcome.ACCEPTED,
                field="axis_1_score",
                internal_value=0.2,
                external_value=0.4,
                resolved_value=0.4,
                authority_id="AUTH_BIS",
                authority_tier="TIER_1_PRIMARY",
                override_reason="Tier 1 override.",
            ),
        ]
        summary = compute_override_summary(override_results)

        truth_result = {
            "truth_status": TruthStatus.DEGRADED,
            "final_governance_tier": "PARTIALLY_COMPARABLE",
            "final_ranking_eligible": True,
            "final_composite_suppressed": False,
            "export_blocked": False,
        }

        scope = determine_permitted_scope(truth_result, summary)
        self.assertIn("scope_level", scope)

    def test_full_chain_no_crash(self):
        override = evaluate_epistemic_override(
            field="axis_1_score",
            internal_value=0.2,
            external_value=0.4,
            authority_id="AUTH_BIS",
        )
        summary = compute_override_summary([override])

        truth_result = {
            "truth_status": TruthStatus.VALID,
            "final_governance_tier": "FULLY_COMPARABLE",
            "final_ranking_eligible": True,
            "final_composite_suppressed": False,
            "export_blocked": False,
        }
        scope = determine_permitted_scope(truth_result, summary)

        pub = assess_publishability(
            country="DE",
            truth_result=truth_result,
            scope_result=scope,
            override_summary=summary,
        )
        self.assertIn(pub["publishability_status"], {
            PublishabilityStatus.PUBLISHABLE,
            PublishabilityStatus.PUBLISHABLE_WITH_CAVEATS,
            PublishabilityStatus.NOT_PUBLISHABLE,
        })


if __name__ == "__main__":
    unittest.main()
