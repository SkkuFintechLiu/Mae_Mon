"""Synthetic dictionaries only: no market files, authorization writes or Registry access."""
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import unittest
from unittest.mock import patch

from marketlab.optimization_policy import (BOUND_NAMES, POLICY_CONTRACT, SOURCE_RAW_RESULT_SHA256,
                                          check_gates, validate_policy)


class OptimizationPolicyTests(unittest.TestCase):
    def setUp(self):
        self.policy = {**deepcopy(POLICY_CONTRACT), "confirmed_by_user": True, "confirmed_at": None}
        self.authorization = {"optimization": True}
        self.consent = {"schema_version": 1, "status": "granted", "provider": "baostock",
                        "symbols": ["sh.510300", "sh.510500"], "local_raw_storage": True,
                        "redistribution": False, "external_model_processing": False,
                        "permitted_purposes": ["local_historical_research", "derived_historical_use"],
                        "derived_historical_use": True, "data_start": "2018-01-01", "data_end": "2021-12-31",
                        "retention_until": "2099-01-01", "license_or_permission_reference": "synthetic operator assertion"}
        self.document = {"hypotheses": [{"name": name, "source_raw_result_sha256": SOURCE_RAW_RESULT_SHA256,
                                         "evaluation_contract": {"minimum_round_trips_per_fold": 1}}
                                        for name in BOUND_NAMES]}
        encoded = json.dumps(self.document, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
        frozen = hashlib.sha256(encoded.encode()).hexdigest()
        patcher = patch("marketlab.optimization_policy.FROZEN_HYPOTHESES_SHA256", frozen)
        patcher.start()
        self.addCleanup(patcher.stop)

    def gates(self, **changes):
        return check_gates(changes.get("policy", self.policy), changes.get("authorization", self.authorization),
                           changes.get("consent", self.consent))

    def test_validation_never_authorizes_and_returns_independent_ordered_copies(self):
        self.policy["confirmed_by_user"] = False
        before = deepcopy((self.policy, self.document))
        bound = validate_policy(self.policy, self.document)
        self.assertEqual([item["name"] for item in bound], list(BOUND_NAMES))
        self.assertEqual((self.policy, self.document), before)
        bound[0]["evaluation_contract"]["minimum_round_trips_per_fold"] = 0
        self.assertEqual(self.document["hypotheses"][0]["evaluation_contract"]["minimum_round_trips_per_fold"], 1)
        self.assertFalse(self.gates()["allowed"])
        self.assertIn("policy_not_confirmed", self.gates()["blockers"])

    def test_exact_bindings_and_order_are_required(self):
        for bindings in (list(reversed(self.policy["bound_hypotheses"])),
                         [self.policy["bound_hypotheses"][0]] * 2,
                         self.policy["bound_hypotheses"] + [self.policy["bound_hypotheses"][0]],
                         [{"name": BOUND_NAMES[0], "source_raw_result_sha256": "0" * 64}, self.policy["bound_hypotheses"][1]]):
            changed = {**self.policy, "bound_hypotheses": bindings}
            with self.assertRaises(ValueError):
                validate_policy(changed, self.document)

    def test_complete_hypothesis_content_is_frozen_not_just_name_and_source(self):
        changed = deepcopy(self.document)
        changed["hypotheses"][0]["evaluation_contract"]["minimum_round_trips_per_fold"] = 0
        with self.assertRaisesRegex(ValueError, "full frozen preregistration"):
            validate_policy(self.policy, changed)

    def test_budget_caps_prior_trials_and_no_retry_cannot_be_relaxed(self):
        changes = [("cells_per_hypothesis", 19), ("cells_per_hypothesis", True),
                   ("max_new_hypotheses_per_cycle", 3), ("no_grid_no_retry_no_retune", 1),
                   ("prior_trials_counted", {"frozen_backtests": 0, "reset": False}),
                   ("prior_trials_counted", {"frozen_backtests": 504, "reset": True})]
        for key, value in changes:
            changed = deepcopy(self.policy)
            changed["budget_rule"][key] = value
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                validate_policy(changed, self.document)

    def test_status_actions_human_required_and_stops_are_fixed(self):
        for key, value in (("max_auto_status", "VALIDATED"), ("auto_actions", ["run_any_grid"]),
                           ("human_required", []), ("stop_conditions", []), ("version", True)):
            with self.subTest(key=key), self.assertRaises(ValueError):
                validate_policy({**self.policy, key: value}, self.document)

    def test_confirmation_requires_literal_true_not_truthy_values(self):
        for value in (False, 1, "true", None):
            decision = self.gates(policy={**self.policy, "confirmed_by_user": value})
            self.assertFalse(decision["allowed"])
            self.assertIn("policy_not_confirmed", decision["blockers"])
        self.assertTrue(self.gates()["allowed"])

    def test_confirmation_timestamp_is_audited_not_an_extra_gate(self):
        for timestamp in (None, "2099-12-31T23:59:59Z", "unchanged-user-value"):
            policy = {**self.policy, "confirmed_at": timestamp}
            before = deepcopy(policy)
            self.assertTrue(self.gates(policy=policy)["allowed"])
            self.assertEqual(policy, before)

    def test_global_authorization_must_be_explicit_and_not_recycled_from_v4(self):
        for authorization in ({}, {"optimization": False}, {"optimization": 1}, {"optimization": "true"},
                              {"optimization": True, "allowed_tasks": ["strategy_optimization_v4"]},
                              {"optimization": True, "status": "revoked"},
                              {"optimization": True, "revoked": True},
                              {"optimization": True, "valid_until": "2020-01-01"}):
            with self.subTest(authorization=authorization):
                self.assertFalse(self.gates(authorization=authorization)["allowed"])

    def test_consent_provider_symbols_status_and_strict_permission_flags(self):
        for key, value in (("status", "pending"), ("provider", "other"), ("schema_version", True),
                           ("symbols", ["sh.510300"]), ("symbols", ["sh.510300", "sh.510300"]),
                           ("local_raw_storage", 1), ("optimization", False), ("derived_historical_use", False),
                           ("derived_historical_use", 1), ("redistribution", True), ("external_model_processing", 1),
                           ("license_or_permission_reference", "")):
            with self.subTest(key=key):
                self.assertFalse(self.gates(consent={**self.consent, key: value})["allowed"])

    def test_local_research_purpose_is_required_even_when_derived_flag_is_true(self):
        for purposes in ([], ["derived_historical_use"], ["local_historical_research"] * 2, "local_historical_research"):
            self.assertFalse(self.gates(consent={**self.consent, "permitted_purposes": purposes})["allowed"])

    def test_local_only_research_can_proceed_without_a_performance_claim(self):
        consent = {**self.consent, "permitted_purposes": ["local_historical_research"]}
        decision = self.gates(consent=consent)
        self.assertTrue(decision["allowed"])
        self.assertFalse(decision["performance_use_permitted"])

    def test_performance_right_requires_both_literal_permission_and_matching_purpose(self):
        self.assertTrue(self.gates()["performance_use_permitted"])
        for consent in ({**self.consent, "permitted_purposes": ["local_historical_research"]},
                        {**self.consent, "permitted_purposes": ["local_historical_research", "source_reconciliation"]}):
            decision = self.gates(consent=consent)
            self.assertTrue(decision["allowed"])
            self.assertFalse(decision["performance_use_permitted"])
        reconciliation = {**self.consent, "source_reconciliation": True,
                          "permitted_purposes": ["local_historical_research", "source_reconciliation"]}
        self.assertTrue(self.gates(consent=reconciliation)["performance_use_permitted"])

    def test_development_date_coverage_and_real_calendar_validation(self):
        for key, value in (("data_start", "2018-01-02"), ("data_end", "2020-12-31"),
                           ("data_start", "2018-02-30"), ("data_start", "20180101"),
                           ("data_start", "2018-1-01"), ("data_end", None),
                           ("retention_until", "2099-02-30")):
            with self.subTest(key=key, value=value):
                self.assertFalse(self.gates(consent={**self.consent, key: value})["allowed"])

    def test_retention_cutoff_is_exclusive_utc_today(self):
        today = datetime.now(timezone.utc).date().isoformat()
        decision = self.gates(consent={**self.consent, "retention_until": today})
        self.assertFalse(decision["allowed"])
        self.assertIn("data_consent_retention_expired", decision["blockers"])

    def test_gate_checks_do_not_read_files_or_mutate_declarations(self):
        before = deepcopy((self.policy, self.authorization, self.consent))
        with patch("builtins.open", side_effect=AssertionError("pure checks must not open files")):
            self.assertTrue(self.gates()["allowed"])
            validate_policy(self.policy, self.document)
        self.assertEqual((self.policy, self.authorization, self.consent), before)


if __name__ == "__main__":
    unittest.main()
