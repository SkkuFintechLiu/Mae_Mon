from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from marketlab.research_continuation import (
    analyze_review, execute_review, prepare_review, review_key,
)
from marketlab.research_memory import ResearchMemory
from marketlab.research_orchestrator import Store
from marketlab.strategy_optimization_v4 import _candidate_specs, SCOPE


class ResearchContinuationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name).resolve()
        self.validation = patch("marketlab.research_continuation._validate_state_path",
                                side_effect=lambda path: path.resolve())
        self.validation.start()
        self.addCleanup(self.validation.stop)
        self.specs = _candidate_specs()
        self.plan = {"schema_version": 4, "scope": SCOPE, "candidates": self.specs,
                     "windows": {"development": ["2018-01-01", "2021-12-31"],
                                 "excluded": ["2022", "2023", "2024-2025"]},
                     "selection": {"eligibility": "frozen gates"},
                     "code_fingerprints": {"optimizer_sha256": "frozen"},
                     "data_sha256": {"sh.510300": "metadata-only"}}
        plan_raw = json.dumps(self.plan).encode()
        (self.state / "plan.json").write_bytes(plan_raw)
        self.plan_hash = hashlib.sha256(plan_raw).hexdigest()
        self.result_path = self.state / "experiments" / self.plan_hash[:16] / "raw_result.json"
        self.result_path.parent.mkdir(parents=True)
        self.result = {"plan_sha256": self.plan_hash,
                       "candidates": [{**item, "acceptance": "baseline_reference" if index == 0 else "rejected",
                                       "failure_reasons": [] if index == 0 else ["worse baseline mean return"]}
                                      for index, item in enumerate(self.specs)],
                       "baseline": self.specs[0], "selected_candidate_id": self.specs[0]["candidate_id"],
                       "selection_reason": "No candidate passed; retain baseline",
                       "data_evidence": {"sh.510300": {"parsed_window": SCOPE["windows"][0]}}}
        self.result["baseline_candidate_id"] = self.specs[0]["candidate_id"]
        self.result["baseline"] = self.result["candidates"][0]
        self.result["selected"] = self.result["candidates"][0]
        self.result_path.write_text(json.dumps(self.result))
        self.memory = ResearchMemory(self.state / "memory.sqlite3")
        self.memory.remember("strategy", "frozen-old", {
            "source": "prior-v4", "claim": "preserve", "status": "rejected"})
        self.store = Store(self.state / "queue.sqlite3")
        self.old_task = self.store.create("strategy_optimization_v4", {"plan_sha256": self.plan_hash}, key="old-v4")

    def test_artifact_only_reads_each_plan_and_result_once(self):
        reads = []
        original = Path.read_bytes

        def tracked(path):
            reads.append(path)
            self.assertNotEqual(path.suffix, ".csv")
            return original(path)

        with patch.object(Path, "read_bytes", tracked), patch(
                "marketlab.strategy_optimization_v4.run_search", side_effect=AssertionError("no search")):
            payload = prepare_review(self.state)
            result = execute_review(self.state, payload)
        self.assertEqual(reads.count(self.state / "plan.json"), 1)
        self.assertEqual(reads.count(self.result_path), 1)
        self.assertTrue(payload["permission"]["allowed"])
        self.assertFalse(result["window_assessment"]["independent_new_window_verified"])
        self.assertEqual(result["window_assessment"]["outside_development_grant_windows"], [])
        self.assertFalse(result["optimization_performed"])
        self.assertFalse(result["market_data_read"])
        self.assertEqual(result["execution"], {"operations": ["method_review"], "evidence_kind": "method_review"})

    def test_failure_counts_hypothesis_overlap_and_prerequisites_are_actual(self):
        result = analyze_review(prepare_review(self.state))
        analysis = result["analysis"]
        self.assertEqual(analysis["failure_reason_counts"], {"worse baseline mean return": 71})
        self.assertEqual(analysis["acceptance_counts"], {"baseline_reference": 1, "rejected": 71})
        hypothesis = analysis["new_hypothesis"]
        self.assertEqual(hypothesis["overlap"]["denominator"], 72)
        self.assertEqual(hypothesis["overlap"]["exact_parameter_overlap_rate"], 0)
        self.assertEqual(hypothesis["overlap"]["same_structure_overlap_rate"], 0)
        self.assertGreater(hypothesis["overlap"]["shared_nonstructure_parameter_matches"], 0)
        self.assertIn("2024-2025", " ".join(hypothesis["strict_preconditions"]))
        self.assertIn("tolerance", " ".join(hypothesis["strict_preconditions"]))
        self.assertTrue(result["cannot_validate"])
        self.assertFalse(result["independent_evaluation"])

    def test_append_only_idempotent_memory_and_registry_untouched(self):
        payload = prepare_review(self.state)
        result = execute_review(self.state, payload)
        self.assertEqual(execute_review(self.state, payload), result)
        history = self.memory.history()
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["task_id"], review_key(payload))
        self.assertTrue(review_key(payload).startswith("execution-reliability:"))
        self.assertEqual(len(self.memory.recall()), 2)
        self.assertEqual(self.memory.recall("strategy")[0]["signature"], "frozen-old")
        self.assertEqual(self.store.get(self.old_task["id"]), self.old_task)
        self.assertEqual(len(self.store.list_tasks()), 1)
        with closing(sqlite3.connect(self.state / "memory.sqlite3")) as db, db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM research WHERE task_id=?",
                                        (review_key(payload),)).fetchone()[0], 1)

    def test_mismatched_or_incomplete_result_rejected_before_memory_write(self):
        self.result["plan_sha256"] = "wrong"
        self.result_path.write_text(json.dumps(self.result))
        with self.assertRaisesRegex(ValueError, "frozen V4 plan"):
            prepare_review(self.state)
        self.result["plan_sha256"] = self.plan_hash
        self.result["candidates"].pop()
        self.result_path.write_text(json.dumps(self.result))
        with self.assertRaisesRegex(ValueError, "complete frozen"):
            prepare_review(self.state)
        self.assertEqual(self.memory.history(), [])

    def test_candidate_parameter_tampering_rejected(self):
        self.result["candidates"][1]["parameters"] = {"structure": "tampered"}
        self.result_path.write_text(json.dumps(self.result))
        with self.assertRaisesRegex(ValueError, "differs from frozen plan"):
            prepare_review(self.state)

    def test_denied_market_authorization_cannot_be_claimed_as_optimization(self):
        from marketlab.research_continuation import DEFAULT_GRANT
        from unittest.mock import Mock
        manager = Mock(grant_path=DEFAULT_GRANT)
        manager.check.return_value = {"allowed": False, "reason": "task_kind_not_authorized"}
        result = execute_review(self.state, prepare_review(self.state, manager=manager))
        self.assertFalse(result["permission"]["allowed"])
        self.assertFalse(result["optimization_performed"])
        self.assertEqual(result["evidence_kind"], "method_review")

    def test_missing_pending_or_invalid_market_policy_does_not_block_artifact_review(self):
        from marketlab.research_continuation import DEFAULT_CONSENT, DEFAULT_GRANT
        from marketlab.research_permissions import PermissionManager
        pending = self.state / "pending-consent.json"
        consent = json.loads(DEFAULT_CONSENT.read_bytes())
        pending.write_text(json.dumps({**consent, "status": "pending"}))
        malformed = self.state / "malformed-grant.json"
        malformed.write_text("{invalid JSON")
        missing = self.state / "missing-policy.json"
        for grant, consent_path, error_type in (
                (DEFAULT_GRANT, missing, "ValueError"),
                (DEFAULT_GRANT, pending, "ValueError"),
                (missing, DEFAULT_CONSENT, "FileNotFoundError"),
                (malformed, DEFAULT_CONSENT, "JSONDecodeError")):
            with self.subTest(grant=grant, consent=consent_path):
                manager = PermissionManager(grant, consent_path)
                result = execute_review(self.state, prepare_review(self.state, manager=manager))
                self.assertFalse(result["permission"]["allowed"])
                self.assertEqual(result["permission"]["original_exception"]["type"], error_type)
                self.assertEqual(result["window_assessment"]["grant_windows"], [])
                self.assertEqual(result["window_assessment"]["authorized_windows"], [])
                self.assertFalse(result["window_assessment"]["independent_new_window_verified"])
                self.assertFalse(result["market_data_read"])
                self.assertFalse(result["optimization_performed"])
                self.assertEqual(result["analysis"]["failure_reason_counts"],
                                 {"worse baseline mean return": 71})

    def test_result_baseline_and_selected_must_bind_to_frozen_candidates(self):
        original = json.dumps(self.result)
        for field, value in (("baseline_candidate_id", self.specs[1]["candidate_id"]),
                             ("selected_candidate_id", "not-a-frozen-candidate"),
                             ("baseline", self.specs[1]), ("selected", self.specs[1])):
            with self.subTest(field=field):
                result = json.loads(original)
                result[field] = value
                self.result_path.write_text(json.dumps(result))
                with self.assertRaisesRegex(ValueError, "baseline or selected candidate binding"):
                    prepare_review(self.state)
        self.assertEqual(self.memory.history(), [])

    def test_missing_existing_memory_is_not_silently_created(self):
        empty = self.state / "missing"
        empty.mkdir()
        with self.assertRaisesRegex(ValueError, "existing V4"):
            prepare_review(empty)
        with self.assertRaisesRegex(ValueError, "existing V4"):
            execute_review(empty, {})
        self.assertEqual(list(empty.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
