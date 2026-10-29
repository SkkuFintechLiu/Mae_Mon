from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from marketlab.strategy_registry import StrategyRegistry
from marketlab.strategy_optimization_v4 import _candidate_specs

FROZEN_STATE = Path(__file__).resolve().parents[1] / "runs/autonomous_strategy_optimization_v4_20261025"


def encoded(value):
    return json.dumps(value, sort_keys=True).encode()


class StrategyRegistryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.registry = StrategyRegistry(self.root / "registry.sqlite3")
        specs = _candidate_specs()
        self.plan = {"schema_version": 4, "candidates": specs,
                     "code_fingerprints": {"optimizer_sha256": "synthetic-frozen-optimizer-version",
                                           **{key: hashlib.sha256((Path(__file__).resolve().parents[1] / "marketlab" / filename).read_bytes()).hexdigest()
                                              for key, filename in (("backtest_sha256", "backtest.py"),
                                                                    ("source_adapter_sha256", "local_etf_research.py"))}},
                     "data_sha256": {"test-symbol": "synthetic-data"},
                     "scope": {"symbols": ["test-symbol"]}, "windows": {"independent_oos_evidence": False},
                     "search": {"costs": {"commission_rate": 0.0003}}}
        self.plan_path = self.root / "plan.json"
        self.plan_path.write_bytes(encoded(self.plan))
        self.plan_hash = hashlib.sha256(self.plan_path.read_bytes()).hexdigest()
        candidates = [{**item, "acceptance": "baseline_reference" if index == 0 else "rejected",
                       "failure_reasons": [] if index == 0 else ["synthetic gate failure"],
                       "folds": [], "selected": index == 0}
                      for index, item in enumerate(specs)]
        self.result = {"plan_sha256": self.plan_hash, "candidates": candidates,
                       "baseline_candidate_id": specs[0]["candidate_id"], "baseline": candidates[0],
                       "selected_candidate_id": specs[0]["candidate_id"], "selected": candidates[0],
                       "eligible_candidate_ids": [], "code_fingerprints": self.plan["code_fingerprints"],
                       "evaluation_window_type": "synthetic development fixture; not OOS"}
        self.result_path = self.root / "raw_result.json"
        self.result_path.write_bytes(encoded(self.result))
        self.result_hash = hashlib.sha256(self.result_path.read_bytes()).hexdigest()
        self.memory_path = self.root / "original-memory.sqlite3"
        with closing(sqlite3.connect(self.memory_path)) as db, db:
            db.execute("CREATE TABLE research(task_id TEXT PRIMARY KEY, kind TEXT, record TEXT)")
            for candidate in candidates:
                record = {"plan_sha256": self.plan_hash, "raw_result_sha256": self.result_hash,
                          "result": candidate, "parameters": candidate["parameters"],
                          "code_fingerprints": self.plan["code_fingerprints"],
                          "data_fingerprints": self.plan["data_sha256"], "data_version": "synthetic-fixture-only",
                          "design": {"plan_sha256": self.plan_hash, **{key: candidate[key] for key in
                                     ("candidate_id", "parent_candidate_id", "risk_contract", "evaluation_contract")}}}
                db.execute("INSERT INTO research VALUES (?,?,?)", (
                    self.plan_hash[:16] + ":" + candidate["candidate_id"],
                    "strategy_optimization_v4", json.dumps(record)))
        self.baseline = specs[0]["candidate_id"]

    def recover(self, memory=True):
        return self.registry.recover(self.plan_path, self.result_path, self.memory_path if memory else None)

    def receipt(self, strategy_id):
        candidate = next((item for item in self.result["candidates"] if item["candidate_id"] == strategy_id), self.result["baseline"])
        return {"operation": "frozen_candidate_reproduction", "strategy_id": strategy_id,
                "code_fingerprints": {**self.plan["code_fingerprints"], "optimizer_sha256": hashlib.sha256(
                    (Path(__file__).resolve().parents[1] / "marketlab/strategy_optimization_v4.py").read_bytes()).hexdigest()},
                "frozen_code_fingerprints": self.plan["code_fingerprints"],
                "data_fingerprints": self.plan["data_sha256"],
                "plan_sha256": self.plan_hash, "raw_result_sha256": self.result_hash,
                "execution": {"performed": True, "evidence_kind": "real_historical_backtest",
                              "backtest_count": 6, "new_search": False, "registry_loaded": True},
                "matches_frozen_result": True, "gate_reproduced": True,
                "reproduced": candidate,
                "frozen_gate": {"acceptance": candidate["acceptance"], "failure_reasons": candidate["failure_reasons"]}}

    def test_exact_72_including_baseline_verified_provenance_and_no_original_writes(self):
        before = {path: hashlib.sha256(path.read_bytes()).hexdigest()
                  for path in (self.plan_path, self.result_path, self.memory_path)}
        summary = self.recover()
        self.assertEqual((summary["count"], summary["baseline"], summary["rejected"], summary["eligible"]), (72, 1, 71, 0))
        self.assertEqual(summary["memory_verified"], 72)
        rows = self.registry.list()
        self.assertEqual(len(rows), 72)
        self.assertEqual(sum(row["status"] == "BASELINE" for row in rows), 1)
        baseline = self.registry.get(self.baseline)
        with closing(self.registry._connect()) as db:
            registered_at = db.execute("SELECT created_at FROM strategy_registry WHERE candidate_id=?", (self.baseline,)).fetchone()[0]
        self.assertEqual((baseline["registered_at"], baseline["created_at"], baseline["created_at_basis"]),
                         (registered_at, registered_at, "registry_registration_not_original_experiment_time"))
        self.assertEqual(baseline["raw_result"], self.result["baseline"])
        self.assertEqual(baseline["frozen_spec"], self.plan["candidates"][0])
        self.assertEqual(baseline["provenance"]["plan_sha256"], self.plan_hash)
        self.assertEqual(baseline["provenance"]["raw_result_sha256"], self.result_hash)
        self.assertEqual(baseline["provenance"]["data_sha256"], self.plan["data_sha256"])
        self.assertEqual(baseline["provenance"]["memory_association"], "verified")
        for path, digest in before.items():
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), digest)
        self.assertEqual(self.recover()["inserted"], 0)

    def test_missing_memory_and_metrics_are_explicit_unavailable_not_invented(self):
        summary = self.recover(memory=False)
        self.assertEqual(summary["memory_verified"], 0)
        row = self.registry.get(self.baseline)
        self.assertIsNone(row["data_version"])
        self.assertIsNone(row["critic"])
        self.assertIsNone(row["independent_validation"])
        self.assertIsNone(row["metrics"]["mean_fold_return"])
        self.assertIsNone(row["provenance"]["memory_record_sha256"])
        self.assertIn("memory_association", row["unavailable"])
        self.assertIn("mean_fold_return", row["unavailable"])
        self.assertIn("cost.total_cost", row["unavailable"])
        self.assertEqual(row["provenance"]["memory_association"], "unavailable")

    def test_missing_requested_memory_does_not_create_original_database(self):
        missing = self.root / "missing.sqlite3"
        summary = self.registry.recover(self.plan_path, self.result_path, missing)
        self.assertEqual(summary["memory_verified"], 0)
        self.assertFalse(missing.exists())

    def test_memory_hash_or_candidate_mismatch_rejects_atomic_recovery(self):
        with closing(sqlite3.connect(self.memory_path)) as db, db:
            task_id, raw = db.execute("SELECT task_id,record FROM research ORDER BY rowid DESC LIMIT 1").fetchone()
            record = json.loads(raw)
            record["raw_result_sha256"] = "different-result"
            db.execute("UPDATE research SET record=? WHERE task_id=?", (json.dumps(record), task_id))
        with self.assertRaisesRegex(ValueError, "Memory evidence"):
            self.recover()
        self.assertEqual(self.registry.list(), [])

    def test_bad_plan_result_association_and_73_candidate_error(self):
        self.result["plan_sha256"] = "wrong"
        self.result_path.write_bytes(encoded(self.result))
        with self.assertRaisesRegex(ValueError, "plan hash"):
            self.recover(False)
        self.result["plan_sha256"] = self.plan_hash
        self.result["candidates"].append(self.result["baseline"])
        self.result_path.write_bytes(encoded(self.result))
        with self.assertRaisesRegex(ValueError, "exactly 72"):
            self.recover(False)
        self.assertEqual(self.registry.list(), [])

    def test_frozen_spec_tamper_or_eligibility_upgrade_is_rejected(self):
        self.result["candidates"][1]["risk_contract"] = {"max_exposure_fraction": 99}
        self.result_path.write_bytes(encoded(self.result))
        with self.assertRaisesRegex(ValueError, "specification differs"):
            self.recover(False)
        self.result["candidates"][1]["risk_contract"] = self.plan["candidates"][1]["risk_contract"]
        self.result["candidates"][1]["acceptance"] = "eligible"
        self.result_path.write_bytes(encoded(self.result))
        with self.assertRaisesRegex(ValueError, "71 REJECTED"):
            self.recover(False)
        self.assertEqual(self.registry.list(), [])

    def test_provenance_is_immutable_and_reproduction_history_is_idempotent(self):
        self.recover()
        before = self.registry.get(self.baseline)
        evidence = self.receipt(self.baseline)
        self.assertTrue(self.registry.record_reproduction(self.baseline, evidence, key="receipt-1")["inserted"])
        self.assertFalse(self.registry.record_reproduction(self.baseline, evidence, key="receipt-1")["inserted"])
        with self.assertRaisesRegex(ValueError, "different evidence"):
            self.registry.record_reproduction(self.baseline, {**evidence, "state": "changed"}, key="receipt-1")
        after = self.registry.get(self.baseline)
        history = after.pop("reproduction_history")
        before.pop("reproduction_history")
        self.assertEqual(after, before)
        self.assertEqual(len(history), 1)
        self.assertEqual(after["status"], "BASELINE")
        self.result["candidates"][-1]["failure_reasons"] = ["changed evidence"]
        self.result_path.write_bytes(encoded(self.result))
        with self.assertRaisesRegex(ValueError, "immutable strategy provenance"):
            self.recover(False)
        self.assertEqual(len(self.registry.list()), 72)

    def test_readonly_status_has_no_ddl_or_writes_and_foreign_keys_enabled(self):
        self.recover()
        before = self.registry.path.read_bytes()
        readonly = StrategyRegistry(self.registry.path, readonly=True)
        self.assertEqual(len(readonly.list()), 72)
        self.assertEqual(readonly.get(self.baseline)["strategy_id"], self.baseline)
        self.assertEqual(readonly.get(self.baseline)["parent_strategy_id"], None)
        self.assertEqual(readonly.path.read_bytes(), before)
        with self.assertRaisesRegex(ValueError, "read-only"):
            readonly.record_reproduction(self.baseline, self.receipt(self.baseline))
        with closing(self.registry._connect(write=True)) as db:
            self.assertEqual(db.execute("PRAGMA foreign_keys").fetchone()[0], 1)

    def test_register_new_candidate_and_append_gated_states_preserves_frozen(self):
        self.recover()
        baseline = self.registry.get(self.baseline)
        candidate = {"strategy_id": "new-structure", "parent_strategy_id": self.baseline,
                     "hypothesis": "untested causal event confirmation", "parameters": {"structure": "retest"},
                     "risk_contract": baseline["risk_contract"], "evaluation_contract": baseline["evaluation_contract"],
                     "provenance": baseline["provenance"]}
        registered = self.registry.register(candidate)
        self.assertEqual(registered["status"], "CANDIDATE")
        self.assertIsNone(registered["raw_result"])
        receipt = {**self.receipt("new-structure"), "operation": "candidate_evaluation",
                   "frozen_gate": {"accepted": False}}
        with self.assertRaisesRegex(ValueError, "passing preregistered gate"):
            self.registry.transition("new-structure", "RESEARCH_ACCEPTED", receipt, key="fail")
        receipt["frozen_gate"] = {"accepted": True}
        accepted = self.registry.transition("new-structure", "RESEARCH_ACCEPTED", receipt, key="accept")
        self.assertEqual(accepted["status"], "RESEARCH_ACCEPTED")
        pending = self.registry.transition("new-structure", "VALIDATION_PENDING", receipt, key="pending")
        self.assertEqual(pending["frozen_status"], "CANDIDATE")
        self.assertEqual(pending["status"], "VALIDATION_PENDING")
        self.assertEqual(len(pending["status_history"]), 2)
        self.assertEqual(self.registry.transition("new-structure", "VALIDATION_PENDING", receipt, key="pending"), pending)
        self.assertIsNone(pending["independent_validation"])
        for strategy_id in (self.baseline, self.plan["candidates"][1]["candidate_id"]):
            with self.assertRaisesRegex(ValueError, "preserved"):
                self.registry.transition(strategy_id, "RESEARCH_ACCEPTED", self.receipt(strategy_id), key=strategy_id)

    def test_unperformed_or_wrong_fingerprint_receipt_is_not_reproduction_evidence(self):
        self.recover()
        receipt = self.receipt(self.baseline)
        for invalid in ({"status": "matched"}, {**receipt, "code_fingerprints": {}},
                        {**receipt, "data_fingerprints": {"wrong": "digest"}},
                        {**receipt, "execution": {**receipt["execution"], "performed": False}}):
            with self.assertRaisesRegex(ValueError, "receipt required"):
                self.registry.record_reproduction(self.baseline, invalid)
        self.assertEqual(self.registry.get(self.baseline)["reproduction_history"], [])

    def test_current_optimizer_receipt_is_distinct_but_engine_and_metrics_must_match(self):
        self.recover()
        receipt = self.receipt(self.baseline)
        self.assertNotEqual(receipt["code_fingerprints"]["optimizer_sha256"],
                            receipt["frozen_code_fingerprints"]["optimizer_sha256"])
        self.assertTrue(self.registry.record_reproduction(self.baseline, receipt)["inserted"])
        wrong_engine = {**receipt, "code_fingerprints": {**receipt["code_fingerprints"], "backtest_sha256": "changed"}}
        with self.assertRaisesRegex(ValueError, "engine/data provenance"):
            self.registry.record_reproduction(self.baseline, wrong_engine)
        for invalid in ({**receipt, "reproduced": {"candidate_id": self.baseline}},
                        {**receipt, "reproduced": {**receipt["reproduced"], "folds": [{"fake": 1}]}},
                        {**receipt, "frozen_gate": {"acceptance": "eligible", "failure_reasons": []}}):
            with self.assertRaisesRegex(ValueError, "matched result and reproduced gate"):
                self.registry.record_reproduction(self.baseline, invalid)

    def test_legacy_receipt_uses_only_hash_bound_trusted_engine_snapshot(self):
        from types import SimpleNamespace
        self.recover()
        receipt = self.receipt(self.baseline)
        library_path = Path(__file__).resolve().parents[1] / "marketlab/backtest.py"
        original_engine = library_path.read_bytes()
        frozen_hash = receipt["frozen_code_fingerprints"]["backtest_sha256"]
        snapshot = self.root / "history/artifacts/mechanism_research/engine_source" / frozen_hash / "backtest.py"
        snapshot.parent.mkdir(parents=True)
        snapshot.write_bytes(original_engine)
        newer_engine = b"# synthetic newer optional-signal library, not executed\n"
        original_read = Path.read_bytes

        def read_bytes(path):
            return newer_engine if path == library_path else original_read(path)

        archived = {**receipt, "execution": {**receipt["execution"], "engine_snapshot_path": str(snapshot)},
                    "code_fingerprints": {**receipt["code_fingerprints"],
                                          "library_backtest_sha256": hashlib.sha256(newer_engine).hexdigest()}}
        with patch("marketlab.strategy_registry.StorageManager", return_value=SimpleNamespace(root=self.root)), patch.object(Path, "read_bytes", read_bytes):
            with self.assertRaisesRegex(ValueError, "engine/data provenance"):
                self.registry.record_reproduction(self.baseline, receipt)
            self.assertTrue(self.registry.record_reproduction(self.baseline, archived, key="archived-engine")["inserted"])
            outside = self.root / "arbitrary-backtest.py"
            outside.write_bytes(original_engine)
            with self.assertRaisesRegex(ValueError, "untrusted frozen backtest"):
                self.registry.record_reproduction(self.baseline, {**archived, "execution": {**archived["execution"], "engine_snapshot_path": str(outside)}})
            snapshot.write_bytes(b"# corrupt archive\n")
            with self.assertRaisesRegex(ValueError, "untrusted frozen backtest"):
                self.registry.record_reproduction(self.baseline, archived)
        self.assertEqual(len(self.registry.get(self.baseline)["reproduction_history"]), 1)
        self.assertEqual(self.registry.get(self.baseline)["status"], "BASELINE")

    def mechanism_fixture(self, status="INCONCLUSIVE"):
        self.recover()
        from marketlab.research_mechanisms import SPECS
        baseline = self.registry.get(self.baseline)
        scope = {"symbols": ["sh.510300", "sh.510500"], "windows": [["2018-01-01", "2021-12-31"]]}
        folds = [[f"{year}-01-01", f"{year}-12-31"] for year in (2019, 2020, 2021)]
        proposal = {"candidates": [{**spec, "risk_contract": baseline["risk_contract"],
                                     "evaluation_contract": baseline["evaluation_contract"]} for spec in SPECS],
                    "scenarios": [{"id": "primary"}, {"id": "cost_stress"}, {"id": "entry_delay_stress"}],
                    "data_sha256": self.plan["data_sha256"], "data": {"scope": scope},
                    "windows": {"development_folds": folds}}
        proposal_path = self.root / "synthetic-proposal.json"
        proposal_path.write_bytes(encoded(proposal))
        protocol_hash = hashlib.sha256(proposal_path.read_bytes()).hexdigest()
        ids = ["synthetic-mechanism:" + spec["name"] for spec in SPECS]
        for candidate_id, spec in zip(ids, proposal["candidates"]):
            self.registry.register({"strategy_id": candidate_id, "parent_strategy_id": self.baseline,
                                    "hypothesis": "synthetic test, not market performance",
                                    "parameters": {**spec["parameters"], "structure": spec["name"]},
                                    "risk_contract": spec["risk_contract"], "evaluation_contract": spec["evaluation_contract"],
                                    "provenance": {**baseline["provenance"], "plan_sha256": protocol_hash,
                                                   "raw_result_role": "parent_failure_evidence_only_not_new_candidate_performance"}})
        auth = "mechanism-pilot-4453584d086f5f27-approved-20261025"
        fingerprints = {key: hashlib.sha256((Path(__file__).resolve().parents[1] / "marketlab" / filename).read_bytes()).hexdigest()
                        for key, filename in (("optimizer_sha256", "strategy_optimization_v4.py"),
                                              ("backtest_sha256", "backtest.py"),
                                              ("mechanism_sha256", "research_mechanisms.py"),
                                              ("source_adapter_sha256", "local_etf_research.py"))}
        plan = {"protocol_sha256": protocol_hash, "proposal_path": str(proposal_path),
                "strategy_ids": [self.baseline, *ids], "candidate_ids": ids,
                "code_fingerprints": fingerprints, "data_sha256": self.plan["data_sha256"],
                "scope": scope, "scenarios": proposal["scenarios"], "folds": folds,
                "budget": {"max_backtests": 72, "max_seconds": 1800}, "authorization_id": auth,
                "signal_state_reset_at_fold_start": True}
        plan_path = self.root / "synthetic-execution-plan.json"
        plan_path.write_bytes(encoded(plan))
        plan_hash = hashlib.sha256(plan_path.read_bytes()).hexdigest()
        self.mechanism_cells = []
        for sid, mechanism in zip(plan["strategy_ids"], ["breakout_only", *(spec["name"] for spec in SPECS)]):
            for scenario in proposal["scenarios"]:
                for symbol in scope["symbols"]:
                    for first, last in folds:
                        metrics = {"symbol": symbol, "fold": first[:4], "validation_window": [first, last],
                                   "price_return": 0, "max_drawdown": 0, "sharpe": None, "round_trips": 0,
                                   "total_cost": 0, "total_commission": 0, "total_slippage": 0, "gross_turnover": 0,
                                   "benchmark_price_return": 0, "return_basis": "price_only", "equity_observations": 200}
                        cell = {"effect_key": f"{sid}:{scenario['id']}:{symbol}:{first[:4]}",
                                "strategy_id": sid, "mechanism": mechanism, "scenario": scenario["id"],
                                "symbol": symbol, "fold": first[:4], "metrics": metrics, "trades": [],
                                "execution": {"performed": True, "engine": "marketlab.backtest.run_backtest"},
                                "plan_sha256": plan_hash, "code_fingerprints": fingerprints,
                                "data_fingerprints": plan["data_sha256"]}
                        self.mechanism_cells.append(cell)
        self.mechanism_raw = {"protocol_sha256": protocol_hash, "plan_sha256": plan_hash,
                              "authorization_id": auth, "candidate_count": 3, "backtest_count": 72,
                              "cells": self.mechanism_cells,
                              "evaluations": {sid: {"status": status, "accepted": status == "VALIDATION_PENDING",
                                                    "reasons": [] if status == "VALIDATION_PENDING" else ["synthetic sample fixture"],
                                                    "scenarios": {scenario["id"]: {"synthetic_fixture_only": True}
                                                                  for scenario in proposal["scenarios"]}} for sid in ids}}
        self.mechanism_result_path = self.root / "synthetic-mechanism-result.json"
        self.mechanism_result_path.write_bytes(encoded(self.mechanism_raw))
        self.mechanism_receipt = {"operation": "mechanism_development_evaluation", "strategy_id": ids[0],
                                  "task_id": "synthetic-pilot-task", "effect_keys": [cell["effect_key"] for cell in self.mechanism_cells if cell["strategy_id"] == ids[0]],
                                  "execution_plan_path": str(plan_path), "plan_sha256": plan_hash,
                                  "raw_result_path": str(self.mechanism_result_path),
                                  "raw_result_sha256": hashlib.sha256(self.mechanism_result_path.read_bytes()).hexdigest(),
                                  "authorization_id": auth, "code_fingerprints": fingerprints,
                                  "data_fingerprints": plan["data_sha256"],
                                  "execution": {"performed": True, "evidence_kind": "real_historical_backtest",
                                                "backtest_count": 18, "new_search": True, "registry_loaded": True},
                                  "evaluation": self.mechanism_raw["evaluations"][ids[0]]}
        self.mechanism_key = "mechanism-evaluation:" + plan_hash + ":" + ids[0]
        grant = {"authorization_id": auth, "status": "granted", "operation": "mechanism_development_pilot",
                 "protocol_sha256": protocol_hash, "scope": scope,
                 "resource_budget": {"max_attempts": 1, "max_backtests": 72, "max_candidates": 3, "max_seconds": 1800},
                 "independent_validation": False, "v4_budget_reset": False}
        with closing(self.registry._connect(write=True)) as db, db:
            db.execute("CREATE TABLE authorization_ledger(authorization_id TEXT PRIMARY KEY,document TEXT,revoked_reason TEXT)")
            db.execute("CREATE TABLE research_tasks(id TEXT PRIMARY KEY,payload TEXT)")
            db.execute("CREATE TABLE execution_effects(task_id TEXT,effect_key TEXT,state TEXT,result TEXT,PRIMARY KEY(task_id,effect_key))")
            db.execute("INSERT INTO authorization_ledger VALUES (?,?,NULL)", (auth, json.dumps(grant)))
            db.execute("INSERT INTO research_tasks VALUES (?,?)", ("synthetic-pilot-task", json.dumps({"plan_sha256": plan_hash, "protocol_sha256": protocol_hash, "authorization_id": auth})))
            for cell in self.mechanism_cells:
                db.execute("INSERT INTO execution_effects VALUES (?,?,'done',?)", ("synthetic-pilot-task", cell["effect_key"], json.dumps({k: v for k, v in cell.items() if k != "effect_key"})))
        return ids[0]

    def rewrite_mechanism_result(self):
        self.mechanism_result_path.write_bytes(encoded(self.mechanism_raw))
        self.mechanism_receipt["raw_result_sha256"] = hashlib.sha256(self.mechanism_result_path.read_bytes()).hexdigest()

    def test_mechanism_journal_append_keeps_inconclusive_candidate_and_is_idempotent(self):
        sid = self.mechanism_fixture()
        before = self.registry.get(sid)
        with patch("marketlab.strategy_optimization_v4.run_search", side_effect=AssertionError("no search")):
            result = self.registry.record_mechanism_evaluation(sid, self.mechanism_receipt, key=self.mechanism_key)
        self.assertEqual(result["status"], "CANDIDATE")
        self.assertFalse(self.registry.record_mechanism_evaluation(sid, self.mechanism_receipt, key=self.mechanism_key)["inserted"])
        after = self.registry.get(sid)
        self.assertEqual(after["raw_result"], before["raw_result"])
        self.assertIsNone(after["raw_result"])
        self.assertEqual(after["provenance"], before["provenance"])
        self.assertEqual(after["status_history"][0]["evidence"]["evaluation"]["status"], "INCONCLUSIVE")
        self.assertEqual(len(after["reproduction_history"]), 1)
        self.assertEqual(self.registry.get(self.baseline)["status"], "BASELINE")
        self.assertEqual(sum(s["status"] == "REJECTED" for s in self.registry.list()), 71)
        with self.assertRaisesRegex(ValueError, "registered new CANDIDATE"):
            self.registry.record_mechanism_evaluation(self.baseline, self.mechanism_receipt, key=self.mechanism_key)

    def test_mechanism_rejected_and_passing_gate_have_only_development_states(self):
        sid = self.mechanism_fixture(status="VALIDATION_PENDING")
        result = self.registry.record_mechanism_evaluation(sid, self.mechanism_receipt, key=self.mechanism_key)
        self.assertEqual(result["status"], "VALIDATION_PENDING")
        self.assertIsNone(self.registry.get(sid)["independent_validation"])
        self.assertEqual(self.registry.get(sid)["frozen_status"], "CANDIDATE")

    def test_mechanism_missing_unfinished_or_wrong_journal_never_creates_receipt(self):
        sid = self.mechanism_fixture(status="REJECTED")
        effect_key = self.mechanism_receipt["effect_keys"][0]
        with closing(self.registry._connect(write=True)) as db, db:
            db.execute("UPDATE execution_effects SET state='prepared' WHERE effect_key=?", (effect_key,))
        with self.assertRaisesRegex(ValueError, "completed engine journal"):
            self.registry.record_mechanism_evaluation(sid, self.mechanism_receipt, key=self.mechanism_key)
        with closing(self.registry._connect(write=True)) as db, db:
            db.execute("UPDATE execution_effects SET state='done',result='{}' WHERE effect_key=?", (effect_key,))
        with self.assertRaisesRegex(ValueError, "completed engine journal"):
            self.registry.record_mechanism_evaluation(sid, self.mechanism_receipt, key=self.mechanism_key)
        self.assertEqual(self.registry.get(sid)["reproduction_history"], [])
        self.assertEqual(self.registry.get(sid)["status_history"], [])

    def test_mechanism_artifact_hash_authorization_and_exact_cellkeys_are_required(self):
        sid = self.mechanism_fixture()
        bad_hash = {**self.mechanism_receipt, "raw_result_sha256": "wrong"}
        with self.assertRaisesRegex(ValueError, "artifact hash"):
            self.registry.record_mechanism_evaluation(sid, bad_hash, key=self.mechanism_key)
        wrong_keys = {**self.mechanism_receipt, "effect_keys": self.mechanism_receipt["effect_keys"][:-1]}
        with self.assertRaisesRegex(ValueError, "18-cell"):
            self.registry.record_mechanism_evaluation(sid, wrong_keys, key=self.mechanism_key)
        with closing(self.registry._connect(write=True)) as db, db:
            db.execute("UPDATE authorization_ledger SET revoked_reason='test revocation'")
        with self.assertRaisesRegex(ValueError, "missing or revoked"):
            self.registry.record_mechanism_evaluation(sid, self.mechanism_receipt, key=self.mechanism_key)
        self.assertEqual(self.registry.get(sid)["reproduction_history"], [])

    def test_peer_engine_failure_is_isolated_but_target_requires_all18_real_cells(self):
        sid = self.mechanism_fixture(status="REJECTED")
        peer = next(cell for cell in self.mechanism_cells if cell["strategy_id"] not in {self.baseline, sid})
        peer.update(execution={"performed": False, "engine": "marketlab.backtest.run_backtest"},
                    metrics=None, trades=[], error={"type": "RuntimeError", "message": "synthetic peer failure"})
        self.rewrite_mechanism_result()
        with closing(self.registry._connect(write=True)) as db, db:
            db.execute("UPDATE execution_effects SET result=? WHERE effect_key=?", (json.dumps({k: v for k, v in peer.items() if k != "effect_key"}), peer["effect_key"]))
        result = self.registry.record_mechanism_evaluation(sid, self.mechanism_receipt, key=self.mechanism_key)
        self.assertEqual(result["status"], "REJECTED")
        target = next(cell for cell in self.mechanism_cells if cell["strategy_id"] == sid)
        target.update(execution={"performed": False, "engine": "marketlab.backtest.run_backtest"},
                      metrics=None, trades=[], error={"type": "RuntimeError", "message": "synthetic target failure"})
        self.rewrite_mechanism_result()
        with closing(self.registry._connect(write=True)) as db, db:
            db.execute("UPDATE execution_effects SET result=? WHERE effect_key=?", (json.dumps({k: v for k, v in target.items() if k != "effect_key"}), target["effect_key"]))
        with self.assertRaisesRegex(ValueError, "18 performed cells"):
            self.registry.record_mechanism_evaluation(sid, self.mechanism_receipt, key=self.mechanism_key)
        self.assertEqual(len(self.registry.get(sid)["reproduction_history"]), 1)

    def test_unknown_candidate_and_nonfinite_receipt_do_not_create_history(self):
        self.assertIsNone(self.registry.get("unknown"))
        with self.assertRaisesRegex(ValueError, "unknown"):
            self.registry.record_reproduction("unknown", {"receipt": True})
        with self.assertRaises(ValueError):
            self.registry.record_reproduction("unknown", {"metric": float("nan")})

    @unittest.skipUnless((FROZEN_STATE / "plan.json").is_file(), "local frozen V4 evidence unavailable")
    def test_real_frozen_artifacts_and_memory_are_hash_associated_readonly(self):
        plan = FROZEN_STATE / "plan.json"
        result = FROZEN_STATE / "experiments/616a590c28948137/raw_result.json"
        memory = FROZEN_STATE / "memory.sqlite3"
        before = hashlib.sha256(memory.read_bytes()).hexdigest()
        with patch("marketlab.strategy_optimization_v4.run_search", side_effect=AssertionError("no search")):
            summary = self.registry.recover(plan, result, memory)
        self.assertEqual(summary["plan_sha256"], "616a590c2894813767288a4be297d177d3dc9296e4d71185c2b7a865473312c3")
        self.assertEqual(summary["raw_result_sha256"], "47b3ddd0c487231a6d630aab1d2ad2f3a118ca5b59ba451729fd4d582c9ad01d")
        self.assertEqual(summary["memory_verified"], 72)
        self.assertEqual(hashlib.sha256(memory.read_bytes()).hexdigest(), before)
        self.assertEqual(self.registry.get(self.baseline)["status"], "BASELINE")
        self.assertEqual(sum(row["status"] == "REJECTED" for row in self.registry.list()), 71)


if __name__ == "__main__":
    unittest.main()
