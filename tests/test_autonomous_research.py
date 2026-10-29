import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from marketlab.autonomous_research import ResearchDirector
from marketlab.research_tasks import validation_regime_diagnosis
from marketlab.research_orchestrator import Store


class DirectorTests(unittest.TestCase):
    def test_next_task_follows_record_not_revealed_test(self):
        official = {"kind": "official_event_review", "recommendations": ["retain_510500_test_block"]}
        self.assertEqual(ResearchDirector.next_kind([official]), "validation_regime_diagnosis")
        first = {"kind": "validation_regime_diagnosis", "recommendations": ["validation_cost_sensitivity"]}
        self.assertEqual(ResearchDirector.next_kind([official, first]), "validation_cost_sensitivity")
        self.assertIsNone(ResearchDirector.next_kind([official, first, {"kind": "validation_cost_sensitivity"}]))
        rejected = {"kind": "validation_regime_diagnosis", "recommendations": ["review_regime_hypothesis"]}
        self.assertIsNone(ResearchDirector.next_kind([official, rejected]))

    def test_diagnosis_does_not_schedule_cost_when_breakout_evidence_absent(self):
        baseline = {"entry_lookback": 20, "exit_lookback": 10, "max_holding_days": 20}
        report = {"result": {"baseline": baseline, "candidates": [{"config": baseline,
                  "validation": {"per_symbol": {symbol: {"price_return": 0, "benchmark_price_return": 0,
                                                    "round_trips": 0} for symbol in ("sh.510300", "sh.510500")}}}]}}
        bars = {symbol: [{"close": 1}] * 230 for symbol in ("sh.510300", "sh.510500")}
        with patch("marketlab.research_tasks._inputs", return_value=(report, bars, {})), \
             patch("marketlab.research_tasks._common", side_effect=lambda *args, **kwargs: kwargs):
            record = validation_regime_diagnosis(None, None, {})
        self.assertFalse(record["evaluation"]["passed"])
        self.assertNotIn("validation_cost_sensitivity", record["recommendations"])

    def test_transient_failure_recovers_after_reopen_without_duplicate_completion(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "tasks.sqlite3"
            queue = Store(path)
            task = queue.create("diagnosis", {"x": 7}, key="retry-test", max_attempts=2, retry_safe=True)
            first = queue.run_one({"diagnosis": lambda *_: (_ for _ in ()).throw(OSError("transient read"))})
            self.assertEqual(first["status"], "ready")
            reopened = Store(path)
            second = reopened.run_one({"diagnosis": lambda _, payload, checkpoint: {"value": payload["x"]}})
            self.assertEqual(second["status"], "completed")
            self.assertEqual(reopened.get(task["id"])["attempts"], 2)
            self.assertEqual([event["action"] for event in reopened.events(task["id"])].count("completed"), 1)
            self.assertEqual(reopened.run_one({"diagnosis": lambda *_: None}), None)


if __name__ == "__main__":
    unittest.main()
