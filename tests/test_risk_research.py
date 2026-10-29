"""Isolated Director tests; real market bars never enter an engine."""
from contextlib import ExitStack
from copy import deepcopy
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from marketlab import risk_research as research
from marketlab.research_memory import ResearchMemory
from marketlab.research_orchestrator import Store
from marketlab.strategy_registry import StrategyRegistry


class RiskResearchTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="risk-director-tests-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.storage = SimpleNamespace(root=self.root, queue_path=self.root / "queue.sqlite3",
            memory_path=self.root / "memory.sqlite3", verify=lambda: None)
        self.store = Store(self.storage.queue_path)
        self.memory = ResearchMemory(self.storage.memory_path)
        self.registry = StrategyRegistry(self.storage.queue_path)
        plan = self.root / "plan.json"
        plan.write_text('{"fixture": true}')
        self.context = {"source": {"plan_path": str(plan), "plan_sha256": research.sha(plan),
            "result_path": str(plan), "raw_result_sha256": research.sha(plan),
            "data_sha256": {"510300": "synthetic-fixture", "510500": "synthetic-fixture"}},
            "empirical": {"verified_trial_count": 558}, "knowledge_gaps": ["price-only", "no untouched data"]}
        self.selected = self.store.create(research.VOL, {"market_backtests_authorized": 0},
                                          key="already-selected-volatility", max_attempts=1)
        self.receipt = {"passed": True, "synthetic_only": True, "market_backtest_count": 0,
                        "checks": ["fixture receipt not performance"]}

    def run_fixture(self, max_tasks=4, denied=False, failed_vol=False):
        with ExitStack() as stack:
            stack.enter_context(patch.object(research, "analyze_existing", return_value=self.context))
            manager = SimpleNamespace(check=lambda _: {"allowed": not denied})
            stack.enter_context(patch.object(research, "PermissionManager", return_value=manager))
            self.loader = stack.enter_context(patch.object(research.v4, "_load_development_data",
                return_value=({"sh.510300": [{"date": "2019-01-01"}], "sh.510500": [{"date": "2019-01-01"}]},
                              {"sh.510300": {"raw_sha256": "fixture"}, "sh.510500": {"raw_sha256": "fixture"}})))
            from marketlab import volatility_risk, trend_persistence
            stack.enter_context(patch.object(volatility_risk, "verify_prototype", return_value=(
                {**self.receipt, "passed": False} if failed_vol else deepcopy(self.receipt))))
            stack.enter_context(patch.object(trend_persistence, "verify_prototype", return_value=deepcopy(self.receipt)))
            return research.run_risk_research(storage=self.storage, max_tasks=max_tasks)

    def test_runs_selected_then_freeze_then_distinct_trend_and_review(self):
        result = self.run_fixture()
        self.assertEqual(result["executed_now"], 4)
        self.assertEqual(result["historical_trials"], 558)
        self.assertEqual(result["new_market_backtests"], 0)
        self.assertTrue(result["volatility"]["passed"])
        self.assertTrue(result["trend"]["passed"])
        self.assertTrue(result["review"]["passed"])
        self.assertEqual(result["next_executable_task"]["name"], research.TREND_FREEZE)
        self.assertEqual(result["volatility_experiment"]["state"], "BLOCKED_PERMISSION")
        self.assertEqual(result["volatility_experiment"]["requested_engine_calls"], 36)
        self.assertEqual(result["volatility_experiment"]["authorized_engine_calls"], 0)
        self.assertIsNone(result["trend_experiment"])
        self.assertFalse(result["scheduler_deployed"])
        for item in (result["volatility"], result["trend"]):
            strategy = self.registry.get(item["strategy_id"])
            self.assertEqual(strategy["status"], "CANDIDATE")
            self.assertIsNone(strategy["raw_result"])
            self.assertTrue(Path(item["protocol_path"]).is_file())
        protocol = research._artifact(result["volatility_experiment"]["protocol_path"],
                                     result["volatility_experiment"]["protocol_sha256"])
        self.assertEqual(protocol["budget"]["requested_engine_calls"], 36)
        self.assertEqual(protocol["budget"]["authorized_engine_calls"], 0)
        self.assertFalse(protocol["old_budget_reset"])
        self.assertEqual(protocol["excluded"], ["2022", "2023", "2024", "2025"])
        self.assertEqual(self.store.get(self.selected["id"])["attempts"], 1)

    def test_resume_is_finite_and_completed_tasks_are_not_repeated(self):
        self.assertEqual(self.run_fixture()["executed_now"], 4)
        self.assertEqual(self.run_fixture()["executed_now"], 1)
        count = len(self.store.list_tasks())
        records = len(self.memory.history())
        final = self.run_fixture()
        self.assertEqual(final["executed_now"], 0)
        self.assertIsNone(final["next_executable_task"])
        self.assertEqual(len(self.store.list_tasks()), count)
        self.assertEqual(len(self.memory.history()), records)
        self.assertEqual(len(self.store.blockers()), 2)
        self.assertTrue(all(t["attempts"] == 1 for t in self.store.list_tasks()
                            if t["name"] in (research.VOL, research.FREEZE, research.TREND, research.REVIEW, research.TREND_FREEZE)))

    def test_code_upgrade_preserves_frozen_results_without_new_tasks_or_global_stop(self):
        self.run_fixture()
        before = self.store.get(self.selected["id"])
        count = len(self.store.list_tasks())
        changed = {**research._fingerprints(), "backtest.py": "0" * 64}
        with patch.object(research, "_fingerprints", return_value=changed):
            result = self.run_fixture()
            self.assertEqual(result["status"], "FROZEN_VERSION_NOT_REPLAYED")
            self.assertEqual(result["executed_now"], 0)
            self.assertTrue(result["frozen_sources_verified"])
            self.assertEqual(self.run_fixture(), result)
        self.assertEqual(len(self.store.list_tasks()), count)
        self.assertEqual(self.store.get(self.selected["id"]), before)
        pending = next(t for t in self.store.list_tasks() if t["name"] == research.TREND_FREEZE)
        self.assertEqual(pending["execution_state"], "BLOCKED_DATA")

    def test_data_denial_does_not_stop_synthetic_trend(self):
        result = self.run_fixture(denied=True)
        self.assertEqual(self.loader.call_count, 0)
        self.assertTrue(result["volatility"]["passed"])
        self.assertTrue(result["trend"]["passed"])
        self.assertFalse(result["volatility_experiment"]["data_readiness"]["ready"])
        self.assertEqual(result["volatility_experiment"]["status"], "DATA_GAP_AND_AWAITING_AUTHORIZATION")

    def test_failed_risk_verification_does_not_promote_or_stop_independent_trend(self):
        result = self.run_fixture(failed_vol=True)
        self.assertIsNone(result["volatility"])
        self.assertTrue(result["trend"]["passed"])
        self.assertIsNone(result["volatility_experiment"])
        self.assertEqual(len(self.registry.list()), 1)
        self.assertEqual(self.registry.list()[0]["status"], "CANDIDATE")

    def test_tampered_completed_prototype_fails_before_any_replay(self):
        result = self.run_fixture()
        path = Path(result["volatility"]["protocol_path"])
        path.write_bytes(path.read_bytes() + b" ")
        with self.assertRaises(ValueError):
            self.run_fixture(max_tasks=1)
        self.assertEqual(self.store.get(self.selected["id"])["attempts"], 1)

    def test_completed_experiment_tampering_is_not_silently_reused(self):
        result = self.run_fixture()
        path = Path(result["volatility_experiment"]["protocol_path"])
        path.write_bytes(path.read_bytes() + b" ")
        with self.assertRaises(ValueError):
            self.run_fixture(max_tasks=1)
        self.assertEqual(self.store.get(self.selected["id"])["attempts"], 1)

    def test_completed_source_tampering_is_not_silently_reused(self):
        result = self.run_fixture()
        path = Path(result["volatility"]["protocol_path"]).parent / "source" / "backtest.py"
        path.write_bytes(path.read_bytes() + b"\n# tampered fixture\n")
        with self.assertRaises(ValueError):
            self.run_fixture(max_tasks=1)
        self.assertEqual(self.store.get(self.selected["id"])["attempts"], 1)

    def test_director_no_longer_returns_completed_mean_reversion_receipt_forever(self):
        from marketlab import family_research
        with patch.object(family_research, "run_family_research", wraps=family_research.run_family_research):
            with patch.object(research, "run_risk_research", return_value={"continued": True}) as run:
                result = family_research.run_family_research(storage=self.storage)
        self.assertEqual(result, {"continued": True})
        run.assert_called_once_with(data_root=research.v4.DEFAULT_DATA, max_tasks=4, storage=self.storage)

    def test_invalid_task_bound_and_synthetic_performance_claim_rejected(self):
        for value in (0, 9, True, 1.5):
            with self.assertRaises(ValueError):
                research.run_risk_research(max_tasks=value, storage=SimpleNamespace())
        with self.assertRaises(ValueError):
            research._validated({**self.receipt, "market_backtest_count": 1})


if __name__ == "__main__":
    unittest.main()
