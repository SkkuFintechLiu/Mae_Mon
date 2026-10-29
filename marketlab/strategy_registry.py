"""Immutable strategy snapshots recovered from real frozen artifacts, plus append-only reproductions."""
from __future__ import annotations

from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3

from .storage import StorageManager, connect_database, database_path


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _data_hashes(value):
    # Frozen V4 plan uses 510300; its Memory uses sh.510300 for the same bytes.
    if not isinstance(value, dict) or any(not isinstance(key, str) for key in value):
        raise ValueError("data fingerprint mapping required")
    normalized = {key.removeprefix("sh."): digest for key, digest in value.items()}
    if len(normalized) != len(value):
        raise ValueError("ambiguous data fingerprint symbol aliases")
    return normalized


BASELINE, CANDIDATE, REJECTED = "BASELINE", "CANDIDATE", "REJECTED"
RESEARCH_ACCEPTED, VALIDATION_PENDING, RETIRED = "RESEARCH_ACCEPTED", "VALIDATION_PENDING", "RETIRED"
DEVELOPMENT_SUPPORT = "DEVELOPMENT_SUPPORT"
STATUSES = {BASELINE, CANDIDATE, REJECTED, RESEARCH_ACCEPTED, VALIDATION_PENDING, RETIRED, DEVELOPMENT_SUPPORT}


class StrategyRegistry:
    def __init__(self, path=None, *, readonly=False):
        self.path = database_path(path if path is not None else StorageManager().queue_path)
        self.readonly = readonly
        with closing(self._connect(write=not readonly)) as db, db:
            if not readonly:
                db.execute("CREATE TABLE IF NOT EXISTS strategy_registry (candidate_id TEXT PRIMARY KEY, record TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)")
                db.execute("CREATE TABLE IF NOT EXISTS strategy_reproductions (idempotency_key TEXT PRIMARY KEY, candidate_id TEXT NOT NULL REFERENCES strategy_registry(candidate_id), evidence TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)")
                db.execute("CREATE TABLE IF NOT EXISTS strategy_status_events (idempotency_key TEXT PRIMARY KEY, candidate_id TEXT NOT NULL REFERENCES strategy_registry(candidate_id), status TEXT NOT NULL, evidence TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)")

    def _connect(self, *, write=False):
        if write and self.readonly:
            raise ValueError("read-only Strategy Registry")
        db = connect_database(self.path, mode=None if write else "ro")
        db.execute("PRAGMA foreign_keys=ON")
        return db

    def recover(self, plan_path, result_path, memory_path=None):
        plan_path, result_path = Path(plan_path).resolve(), Path(result_path).resolve()
        plan_raw, result_raw = plan_path.read_bytes(), result_path.read_bytes()
        plan_hash, result_hash = _sha(plan_raw), _sha(result_raw)
        plan, result = json.loads(plan_raw), json.loads(result_raw)
        if plan.get("schema_version") != 4 or result.get("plan_sha256") != plan_hash:
            raise ValueError("result is not bound to the frozen V4 plan hash")
        specs, candidates = plan["candidates"], result["candidates"]
        by_id = {item["candidate_id"]: item for item in specs}
        if (len(specs) != 72 or len(by_id) != 72 or len(candidates) != 72
                or {item["candidate_id"] for item in candidates} != set(by_id)):
            raise ValueError("V4 recovery requires exactly 72 candidates including baseline, not 73")
        baseline_id = result.get("baseline_candidate_id")
        if baseline_id != "c75dc29bd2a4730c" or result.get("eligible_candidate_ids") != []:
            raise ValueError("unexpected frozen V4 baseline or eligibility")
        results = {item["candidate_id"]: item for item in candidates}
        if (result.get("baseline") != results[baseline_id]
                or result.get("selected_candidate_id") != baseline_id
                or result.get("selected") != results[baseline_id]):
            raise ValueError("frozen baseline/selected result binding mismatch")
        if result.get("code_fingerprints") != plan["code_fingerprints"]:
            raise ValueError("plan and result code fingerprints differ")
        memory_path = Path(memory_path).resolve() if memory_path is not None else None
        memory_rows = {}
        if memory_path is not None and memory_path.is_file():
            with closing(sqlite3.connect(memory_path.as_uri() + "?mode=ro", uri=True)) as db:
                memory_rows = {task_id: (kind, raw) for task_id, kind, raw in db.execute(
                    "SELECT task_id,kind,record FROM research WHERE kind='strategy_optimization_v4'")}
        records = []
        for item in candidates:
            candidate_id = item["candidate_id"]
            spec = by_id[candidate_id]
            encoded_parameters = (json.dumps(spec["parameters"], ensure_ascii=False,
                                            sort_keys=True, indent=2, allow_nan=False) + "\n").encode()
            if _sha(encoded_parameters)[:16] != candidate_id or any(
                    item.get(key) != value for key, value in spec.items()):
                raise ValueError("candidate identity or frozen specification differs")
            expected = "baseline_reference" if candidate_id == baseline_id else "rejected"
            if item.get("acceptance") != expected:
                raise ValueError("frozen recovery must contain one BASELINE and 71 REJECTED")
            task_id = plan_hash[:16] + ":" + candidate_id
            memory = memory_rows.get(task_id)
            memory_record = None
            if memory:
                kind, raw = memory
                memory_record = json.loads(raw)
                if (memory_record.get("plan_sha256") != plan_hash
                        or memory_record.get("raw_result_sha256") != result_hash
                        or memory_record.get("result") != item
                        or memory_record.get("parameters") != spec["parameters"]
                        or memory_record.get("code_fingerprints") != plan["code_fingerprints"]
                        or _data_hashes(memory_record.get("data_fingerprints", {})) != _data_hashes(plan["data_sha256"])
                        or memory_record.get("design", {}).get("plan_sha256") != plan_hash
                        or any(memory_record.get("design", {}).get(key) != spec.get(key) for key in
                               ("candidate_id", "parent_candidate_id", "risk_contract", "evaluation_contract"))):
                    raise ValueError("Memory evidence does not match artifact hashes and candidate")
            metrics = {key: item.get(key) for key in (
                "mean_fold_return", "median_fold_return", "median_fold_sharpe", "worst_fold_drawdown",
                "fold_return_dispersion", "neighbor_sensitivity", "round_trips", "turnover", "complexity")}
            unavailable = [key for key, value in metrics.items() if value is None]
            unavailable += ["independent_validation", "critic"]
            if memory_record is None:
                unavailable += ["memory_association", "data_version"]
            records.append({
                "candidate_id": candidate_id, "strategy_id": candidate_id,
                "status": BASELINE if candidate_id == baseline_id else REJECTED,
                "parent_strategy_id": spec.get("parent_candidate_id"),
                "hypothesis": spec.get("hypothesis"), "parameters": spec["parameters"],
                "risk_contract": spec.get("risk_contract"), "evaluation_contract": spec.get("evaluation_contract"),
                "parent_candidate_id": spec.get("parent_candidate_id"), "mutation": spec.get("mutation"),
                "metrics": metrics, "folds": item.get("folds"),
                "cost": {key: item.get(key) for key in ("total_cost", "total_commission", "total_slippage")},
                "cost_model": plan.get("search", {}).get("costs"),
                "critic": None, "rejection_reasons": item.get("failure_reasons"),
                "independent_validation": None,
                "evaluation_window_type": result.get("evaluation_window_type"),
                "data_version": memory_record.get("data_version") if memory_record else None,
                "data_fingerprints": plan.get("data_sha256"), "code_fingerprints": plan["code_fingerprints"],
                "plan_scope": plan.get("scope"), "windows": plan.get("windows"),
                "provenance": {"plan_path": str(plan_path), "plan_sha256": plan_hash,
                               "result_path": str(result_path), "raw_result_sha256": result_hash,
                               "code_fingerprints": plan["code_fingerprints"],
                               "data_sha256": plan.get("data_sha256"),
                               "memory_path": str(memory_path) if memory_path is not None else None,
                               "memory_task_id": task_id if memory_record else None,
                               "memory_record_sha256": _sha(raw.encode()) if memory_record else None,
                               "memory_association": "verified" if memory_record else "unavailable"},
                "unavailable": unavailable, "frozen_spec": spec, "raw_result": item,
                "memory_record": memory_record,
            })
            missing = [key for key, value in records[-1].items() if value is None]
            missing += ["cost." + key for key, value in records[-1]["cost"].items() if value is None]
            records[-1]["unavailable"] = sorted(set(unavailable + missing))
        inserted = 0
        with closing(self._connect(write=True)) as db, db:
            for record in records:
                body = _json(record)
                old = db.execute("SELECT record FROM strategy_registry WHERE candidate_id=?",
                                 (record["candidate_id"],)).fetchone()
                if old and old[0] != body:
                    raise ValueError("immutable strategy provenance already exists with different evidence")
                if old is None:
                    db.execute("INSERT INTO strategy_registry(candidate_id,record) VALUES (?,?)",
                               (record["candidate_id"], body))
                    inserted += 1
        return {"count": 72, "baseline": 1, "rejected": 71, "eligible": 0,
                "inserted": inserted, "reused": 72 - inserted,
                "memory_verified": sum(record["memory_record"] is not None for record in records),
                "plan_sha256": plan_hash, "raw_result_sha256": result_hash}

    def get(self, candidate_id):
        with closing(self._connect()) as db:
            row = db.execute("SELECT record,created_at FROM strategy_registry WHERE candidate_id=?", (candidate_id,)).fetchone()
            if row is None:
                return None
            history = [{"key": key, "evidence": json.loads(raw), "created_at": created}
                       for key, raw, created in db.execute(
                           "SELECT idempotency_key,evidence,created_at FROM strategy_reproductions WHERE candidate_id=? ORDER BY rowid",
                           (candidate_id,))]
            events = [{"key": key, "status": status, "evidence": json.loads(raw), "created_at": created}
                      for key, status, raw, created in db.execute(
                          "SELECT idempotency_key,status,evidence,created_at FROM strategy_status_events WHERE candidate_id=? ORDER BY rowid",
                          (candidate_id,))]
        record = json.loads(row[0])
        return {**record, "registered_at": row[1], "created_at": row[1],
                "created_at_basis": "registry_registration_not_original_experiment_time",
                "frozen_status": record["status"],
                "status": events[-1]["status"] if events else record["status"],
                "status_history": events, "reproduction_history": history}

    def list(self):
        with closing(self._connect()) as db:
            ids = [row[0] for row in db.execute("SELECT candidate_id FROM strategy_registry ORDER BY rowid")]
        return [self.get(candidate_id) for candidate_id in ids]

    def diagnostics(self, strategy_id):
        """Read analysis attachments separately from backtest receipts and frozen states."""
        with closing(self._connect()) as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='execution_evidence'").fetchone():
                return []
            rows = db.execute("SELECT evidence_id,record FROM execution_evidence WHERE evidence_id LIKE 'strategy-diagnostic:%' ORDER BY rowid").fetchall()
        return [{"key": key, **json.loads(raw)} for key, raw in rows
                if json.loads(raw).get("strategy_id") == strategy_id]

    def record_diagnostic(self, strategy_id, evidence):
        """Attach hash-bound, zero-backtest diagnostics without changing strategy acceptance."""
        from .research_orchestrator import Store
        if self.readonly or self.get(strategy_id) is None:
            raise ValueError("writable Registry and registered strategy required")
        if (not isinstance(evidence, dict) or evidence.get("strategy_id") != strategy_id
                or evidence.get("operation") != "trade_mechanism_diagnostic"
                or type(evidence.get("backtest_count")) is not int or evidence["backtest_count"] != 0
                or evidence.get("new_search") is not False):
            raise ValueError("zero-backtest diagnostic attachment required")
        path = Path(evidence["artifact_path"])
        raw = path.read_bytes()
        if _sha(raw) != evidence.get("artifact_sha256"):
            raise ValueError("diagnostic artifact hash mismatch")
        artifact = json.loads(raw)
        if (artifact.get("backtest_count") != 0 or artifact.get("new_search") is not False
                or strategy_id not in artifact.get("strategy_ids", [])
                or artifact.get("source_raw_result_sha256") != evidence.get("source_raw_result_sha256")):
            raise ValueError("diagnostic artifact scope mismatch")
        source_raw = Path(artifact["source_raw_result_path"]).read_bytes()
        if (_sha(source_raw) != evidence["source_raw_result_sha256"]
                or strategy_id not in {cell["strategy_id"] for cell in json.loads(source_raw)["cells"]}):
            raise ValueError("diagnostic source is not a matching frozen strategy result")
        key = "strategy-diagnostic:" + strategy_id + ":" + evidence["artifact_sha256"]
        Store(self.path).save_evidence(key, evidence)
        return key

    def optimization_history(self, strategy_id):
        """Policy-run audits are not historical reproductions or independent validation."""
        with closing(self._connect()) as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='execution_evidence'").fetchone():
                return []
            rows = db.execute("SELECT evidence_id,record FROM execution_evidence WHERE evidence_id LIKE 'strategy-optimization:%' ORDER BY rowid").fetchall()
        return [{"key": key, **json.loads(raw)} for key, raw in rows if json.loads(raw).get("strategy_id") == strategy_id]

    def record_policy_optimization(self, strategy_id, receipt):
        """Attach a denied invocation or journal-backed bounded development evaluation."""
        from .research_orchestrator import Store
        strategy = self.get(strategy_id)
        if self.readonly or strategy is None or strategy["frozen_status"] != CANDIDATE:
            raise ValueError("policy optimization requires a registered new candidate")
        if (receipt.get("operation") != "policy_optimization" or strategy_id not in receipt.get("strategy_ids", [])
                or receipt.get("preregistration_sha256") != strategy["provenance"]["plan_sha256"]
                or receipt.get("source_raw_result_sha256") != strategy["provenance"]["raw_result_sha256"]
                or receipt.get("old_budget_reset") is not False or receipt.get("independent_validation") is not False):
            raise ValueError("policy receipt does not match registered frozen hypothesis")
        status = receipt.get("status")
        evaluation = None
        if receipt.get("execution", {}).get("performed") is True:
            def artifact(path, expected):
                raw = Path(path).read_bytes()
                if _sha(raw) != expected:
                    raise ValueError("policy execution artifact hash mismatch")
                return json.loads(raw)
            plan = artifact(receipt["execution_plan_path"], receipt["execution_plan_sha256"])
            raw = artifact(receipt["raw_result_path"], receipt["raw_result_sha256"])
            evaluation = raw["evaluation"]
            if (receipt.get("actual_new_backtests") != 18 or plan.get("max_backtests") != 18
                    or plan.get("max_attempts") != 1 or plan.get("confirmed_by_user") is not True
                    or plan.get("gates", {}).get("allowed") is not True or plan.get("hypothesis") != strategy["hypothesis"]
                    or raw.get("strategy_id") != strategy_id or raw.get("plan_sha256") != receipt["execution_plan_sha256"]
                    or receipt.get("evaluation") != evaluation or evaluation.get("status") != status
                    or status not in {"DEVELOPMENT_SUPPORT", "REJECTED", "INCONCLUSIVE", "INVALID"}
                    or raw.get("max_auto_status") != "DEVELOPMENT_SUPPORT"):
                raise ValueError("policy scope, budget or development verdict mismatch")
            expected = {(s, y, x) for s in ("sh.510300", "sh.510500") for y in ("2019", "2020", "2021")
                        for x in ("primary", "cost_stress", "entry_delay_stress")}
            cells = raw["cells"]
            if len(cells) != 18 or {(c["symbol"], c["fold"], c["scenario"]) for c in cells} != expected:
                raise ValueError("exact18 registered policy cells required")
            with closing(self._connect()) as db:
                journal = db.execute("SELECT effect_key,state,result FROM execution_effects WHERE task_id=?", (receipt["task_id"],)).fetchall()
                task = db.execute("SELECT payload,max_attempts,attempts,execution_state FROM research_tasks WHERE id=?", (receipt["task_id"],)).fetchone()
            if (task is None or task[1:] != (1, 1, "COMPLETED_VERIFIED") or json.loads(task[0]).get("plan_sha256") != receipt["execution_plan_sha256"]
                    or len(journal) != 18 or {key for key, _, _ in journal} != {c["effect_key"] for c in cells}):
                raise ValueError("policy task/journal does not match the18-cell plan")
            by_key = {c["effect_key"]: c for c in cells}
            for key, state, body in journal:
                cell = by_key[key]
                if (state != "done" or json.loads(body) != {k: v for k, v in cell.items() if k != "effect_key"}
                        or cell.get("ledger_complete") is not True or not isinstance(cell.get("trade_ledger"), list)
                        or not isinstance(cell.get("signal_ledger"), list)):
                    raise ValueError("policy result lacks actual matching journal/trade ledger")
        elif status == "BLOCKED_PERMISSION":
            if receipt.get("actual_new_backtests") != 0 or receipt.get("market_data_read") is not False:
                raise ValueError("denied policy invocation must have zero market effects")
        elif status != "FAILED_TECHNICAL" or not receipt.get("task_id"):
            raise ValueError("unknown policy execution state")
        body = {"strategy_id": strategy_id, **receipt}
        key = "strategy-optimization:" + strategy_id + ":" + _sha(_json(body).encode())
        Store(self.path).save_evidence(key, body)
        if evaluation is not None:
            state = status if status in {"REJECTED", "DEVELOPMENT_SUPPORT"} else CANDIDATE
            with closing(self._connect(write=True)) as db, db:
                prior = db.execute("SELECT candidate_id,status,evidence FROM strategy_status_events WHERE idempotency_key=?", (key,)).fetchone()
                encoded = _json(body)
                if prior and prior != (strategy_id, state, encoded):
                    raise ValueError("immutable policy status event differs")
                if prior is None:
                    db.execute("INSERT INTO strategy_status_events(idempotency_key,candidate_id,status,evidence) VALUES (?,?,?,?)", (key, strategy_id, state, encoded))
        return key

    def family_evaluations(self, strategy_id):
        """Family development results stay separate from frozen reproductions and acceptance."""
        from .research_orchestrator import Store
        with closing(self._connect()) as db:
            rows = db.execute("SELECT record FROM execution_evidence WHERE evidence_id LIKE 'strategy-family-evaluation:%' ORDER BY rowid").fetchall()
        return [json.loads(raw) for (raw,) in rows if json.loads(raw).get("strategy_id") == strategy_id]

    def record_family_evaluation(self, strategy_id, receipt):
        """Accept only the approved fixed-family experiment's completed18-cell journal."""
        from .family_backtest import PROTOCOL_SHA256, STRATEGY_ID, evaluate_cells
        from .research_orchestrator import Store
        strategy = self.get(strategy_id)
        if self.readonly or strategy_id != STRATEGY_ID or strategy is None or strategy["frozen_status"] != CANDIDATE:
            raise ValueError("registered writable family candidate required")
        if (not isinstance(receipt, dict) or receipt.get("operation") != "family_development_evaluation"
                or receipt.get("strategy_id") != strategy_id or receipt.get("protocol_sha256") != PROTOCOL_SHA256
                or strategy["provenance"]["plan_sha256"] != PROTOCOL_SHA256
                or receipt.get("backtest_count") != 18 or receipt.get("ledger_complete") is not True
                or receipt.get("old_budget_reset") is not False or receipt.get("independent_validation") is not False):
            raise ValueError("family execution identity or scope mismatch")
        def artifact(path, expected):
            path = Path(path)
            if not path.is_absolute() or path.is_symlink() or _sha(path.read_bytes()) != expected:
                raise ValueError("family artifact hash/path mismatch")
            return json.loads(path.read_bytes())
        protocol = artifact(strategy["provenance"]["plan_path"], PROTOCOL_SHA256)
        plan = artifact(receipt["execution_plan_path"], receipt["plan_sha256"])
        raw = artifact(receipt["raw_result_path"], receipt["raw_result_sha256"])
        if (plan["protocol_sha256"] != PROTOCOL_SHA256 or plan["spec"] != strategy["parameters"]
                or raw["plan_sha256"] != receipt["plan_sha256"] or raw["protocol_sha256"] != PROTOCOL_SHA256
                or raw["strategy_id"] != strategy_id or raw["task_id"] != receipt["task_id"]
                or raw["backtest_count"] != 18 or raw["independent_validation"] is not False
                or receipt["data_sha256"] != strategy["provenance"]["data_sha256"]
                or plan["data_sha256"] != receipt["data_sha256"] or plan["code_fingerprints"] != receipt["code_fingerprints"]
                or protocol["family"]["evaluation_contract"] != strategy["evaluation_contract"]):
            raise ValueError("family plan, data or registered contracts mismatch")
        with closing(self._connect()) as db:
            task = db.execute("SELECT attempts,max_attempts,execution_state,payload FROM research_tasks WHERE id=?", (receipt["task_id"],)).fetchone()
            effects = db.execute("SELECT effect_key,state,result FROM execution_effects WHERE task_id=?", (receipt["task_id"],)).fetchall()
            grant = db.execute("SELECT document FROM authorization_ledger WHERE authorization_id=?", (receipt["authorization_id"],)).fetchone()
        if (task is None or task[:3] != (1, 1, "COMPLETED_VERIFIED")
                or json.loads(task[3]).get("protocol_sha256") != PROTOCOL_SHA256 or len(effects) != 18 or grant is None):
            raise ValueError("completed family task and separate grant required")
        approval = json.loads(grant[0])
        if (approval.get("max_backtests") != 18 or approval.get("task_id") != receipt["task_id"]
                or approval.get("protocol_sha256") != PROTOCOL_SHA256 or approval.get("no_grid_no_retry_no_retune") is not True):
            raise ValueError("family approval is not bound to this finite batch")
        by_key = {c["effect_key"]: c for c in raw["cells"]}
        if len(by_key) != 18 or {k for k, _, _ in effects} != set(by_key):
            raise ValueError("family cell journal keys disagree")
        for key, state, body in effects:
            if state != "done" or json.loads(body) != {k: v for k, v in by_key[key].items() if k != "effect_key"}:
                raise ValueError("family result is not backed by matching done journal entries")
        expected = evaluate_cells(raw["cells"])
        if raw["evaluation"] != expected or receipt["evaluation"] != expected or receipt["status"] != expected["status"]:
            raise ValueError("family frozen gate verdict mismatch")
        key = "strategy-family-evaluation:" + strategy_id + ":" + receipt["plan_sha256"]
        Store(self.path).save_evidence(key, receipt)
        state = expected["status"] if expected["status"] in {REJECTED, DEVELOPMENT_SUPPORT} else CANDIDATE
        with closing(self._connect(write=True)) as db, db:
            old = db.execute("SELECT candidate_id,status,evidence FROM strategy_status_events WHERE idempotency_key=?", (key,)).fetchone()
            body = _json(receipt)
            if old and old != (strategy_id, state, body):
                raise ValueError("immutable family verdict already exists")
            if old is None:
                db.execute("INSERT INTO strategy_status_events(idempotency_key,candidate_id,status,evidence) VALUES (?,?,?,?)", (key, strategy_id, state, body))
        return key

    def record_reproduction(self, candidate_id, evidence, *, key=None):
        """Record a caller's receipt without overwriting or promoting the frozen result."""
        self._validate_receipt(candidate_id, evidence)
        body = _json(evidence)
        key = key or "reproduction:" + _sha((candidate_id + body).encode())
        if not isinstance(key, str) or not key.strip():
            raise ValueError("nonempty reproduction key required")
        with closing(self._connect(write=True)) as db, db:
            if not db.execute("SELECT 1 FROM strategy_registry WHERE candidate_id=?", (candidate_id,)).fetchone():
                raise ValueError("unknown strategy candidate")
            old = db.execute("SELECT candidate_id,evidence FROM strategy_reproductions WHERE idempotency_key=?", (key,)).fetchone()
            if old and old != (candidate_id, body):
                raise ValueError("immutable reproduction key already has different evidence")
            if old is None:
                db.execute("INSERT INTO strategy_reproductions(idempotency_key,candidate_id,evidence) VALUES (?,?,?)",
                           (key, candidate_id, body))
        return {"key": key, "candidate_id": candidate_id, "inserted": old is None}

    def _validate_receipt(self, strategy_id, evidence):
        strategy = self.get(strategy_id)
        if strategy is None:
            raise ValueError("unknown strategy candidate")
        if not isinstance(evidence, dict):
            raise ValueError("actual strategy execution receipt required")
        execution = evidence.get("execution", {})
        provenance = strategy["provenance"]
        backtest_hash = _sha(Path(__file__).with_name("backtest.py").read_bytes())
        snapshot = execution.get("engine_snapshot_path")
        if snapshot is not None:
            frozen_hash = provenance["code_fingerprints"].get("backtest_sha256")
            trusted = StorageManager().root / "history/artifacts/mechanism_research/engine_source" / str(frozen_hash) / "backtest.py"
            if (evidence.get("operation") != "frozen_candidate_reproduction" or not isinstance(snapshot, str)
                    or Path(snapshot) != trusted or trusted.resolve() != trusted
                    or _sha(trusted.read_bytes()) != frozen_hash):
                raise ValueError("untrusted frozen backtest engine snapshot")
            backtest_hash = frozen_hash
        if (evidence.get("operation") not in {"frozen_candidate_reproduction", "candidate_evaluation"}
                or evidence.get("strategy_id") != strategy_id
                or execution.get("performed") is not True
                or execution.get("evidence_kind") != "real_historical_backtest"
                or type(execution.get("backtest_count")) is not int or execution["backtest_count"] < 1
                or not isinstance(evidence.get("reproduced"), dict)
                or not isinstance(evidence.get("code_fingerprints"), dict)
                or evidence.get("frozen_code_fingerprints") != provenance["code_fingerprints"]
                or any(evidence["code_fingerprints"].get(key) != _sha(Path(__file__).with_name(filename).read_bytes())
                       for key, filename in (("optimizer_sha256", "strategy_optimization_v4.py"),
                                             ("source_adapter_sha256", "local_etf_research.py")))
                or evidence["code_fingerprints"].get("backtest_sha256") != backtest_hash
                or ("library_backtest_sha256" in evidence["code_fingerprints"] and
                    evidence["code_fingerprints"]["library_backtest_sha256"] != _sha(Path(__file__).with_name("backtest.py").read_bytes()))
                or any(evidence["code_fingerprints"].get(key) != provenance["code_fingerprints"].get(key)
                       for key in ("backtest_sha256", "source_adapter_sha256"))
                or not isinstance(evidence.get("data_fingerprints"), dict)
                or _data_hashes(evidence["data_fingerprints"]) != _data_hashes(provenance["data_sha256"])
                or evidence.get("plan_sha256") != provenance["plan_sha256"]
                or evidence.get("raw_result_sha256") != provenance["raw_result_sha256"]):
            raise ValueError("actual execution, strategy and engine/data provenance receipt required")
        if evidence["operation"] == "frozen_candidate_reproduction":
            frozen = strategy.get("raw_result")
            if (execution.get("new_search") is not False or execution.get("registry_loaded") is not True
                    or evidence.get("matches_frozen_result") is not True or evidence.get("gate_reproduced") is not True
                    or not frozen or not evidence["reproduced"]
                    or set(frozen) - {"acceptance", "failure_reasons", "pareto_front", "selection_rank_sum", "selected"} - evidence["reproduced"].keys()
                    or any(frozen.get(key) != value for key, value in evidence["reproduced"].items())
                    or evidence.get("frozen_gate") != {"acceptance": frozen["acceptance"],
                                                      "failure_reasons": frozen["failure_reasons"]}):
                raise ValueError("frozen reproduction requires matched result and reproduced gate")
        return strategy

    def register(self, record):
        """Register a new untested candidate; no implicit performance or acceptance claim."""
        required = {"strategy_id", "parent_strategy_id", "hypothesis", "parameters", "risk_contract",
                    "evaluation_contract", "provenance"}
        if not isinstance(record, dict) or required - record.keys():
            raise ValueError("candidate identity, contracts and provenance required")
        strategy_id = record["strategy_id"]
        if (not isinstance(strategy_id, str) or not strategy_id.strip()
                or record.get("status", CANDIDATE) != CANDIDATE
                or not isinstance(record["parameters"], dict)
                or any(not isinstance(record[key], dict) or not record[key] for key in
                       ("risk_contract", "evaluation_contract", "provenance"))):
            raise ValueError("only a documented untested CANDIDATE can be registered")
        provenance = record["provenance"]
        if any(not provenance.get(key) for key in ("plan_sha256", "raw_result_sha256", "code_fingerprints", "data_sha256")):
            raise ValueError("candidate provenance fingerprints required")
        if record["parent_strategy_id"] is not None and self.get(record["parent_strategy_id"]) is None:
            raise ValueError("unknown parent strategy")
        record = {**record, "candidate_id": strategy_id, "status": CANDIDATE,
                  "raw_result": None, "independent_validation": None, "critic": None}
        body = _json(record)
        with closing(self._connect(write=True)) as db, db:
            old = db.execute("SELECT record FROM strategy_registry WHERE candidate_id=?", (strategy_id,)).fetchone()
            if old and old[0] != body:
                raise ValueError("immutable strategy already registered")
            if old is None:
                db.execute("INSERT INTO strategy_registry(candidate_id,record) VALUES (?,?)", (strategy_id, body))
        return self.get(strategy_id)

    def transition(self, strategy_id, status, evidence, *, key):
        """Append evidenced new-candidate states; never promote recovered frozen candidates."""
        strategy = self._validate_receipt(strategy_id, evidence)
        if strategy["frozen_status"] in {BASELINE, REJECTED}:
            raise ValueError("frozen baseline and rejected strategy states are preserved")
        if status not in STATUSES or status == BASELINE:
            raise ValueError("invalid strategy state")
        allowed = {CANDIDATE: {REJECTED, RESEARCH_ACCEPTED, RETIRED},
                   RESEARCH_ACCEPTED: {VALIDATION_PENDING, REJECTED, RETIRED},
                   VALIDATION_PENDING: {REJECTED, RESEARCH_ACCEPTED, RETIRED}}
        body = _json(evidence)
        with closing(self._connect(write=True)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            latest = db.execute("SELECT status FROM strategy_status_events WHERE candidate_id=? ORDER BY rowid DESC LIMIT 1", (strategy_id,)).fetchone()
            current_status = latest[0] if latest else strategy["frozen_status"]
            old = db.execute("SELECT candidate_id,status,evidence FROM strategy_status_events WHERE idempotency_key=?", (key,)).fetchone()
            if old:
                if old != (strategy_id, status, body):
                    raise ValueError("immutable strategy state event differs")
                return self.get(strategy_id)
            if status not in allowed.get(current_status, set()):
                raise ValueError("invalid strategy state transition")
            if status in {RESEARCH_ACCEPTED, VALIDATION_PENDING} and evidence.get("frozen_gate", {}).get("accepted") is not True:
                raise ValueError("research acceptance requires a passing preregistered gate")
            if not isinstance(key, str) or not key.strip():
                raise ValueError("strategy state event key required")
            db.execute("INSERT INTO strategy_status_events(idempotency_key,candidate_id,status,evidence) VALUES (?,?,?,?)",
                       (key, strategy_id, status, body))
        return self.get(strategy_id)

    def record_mechanism_evaluation(self, strategy_id, evidence, *, key):
        """Append this authorized pilot's journal-backed results, never a frozen reproduction."""
        strategy = self.get(strategy_id)
        if strategy is None or strategy["frozen_status"] != CANDIDATE:
            raise ValueError("mechanism evaluation requires a registered new CANDIDATE")
        if not isinstance(evidence, dict) or evidence.get("strategy_id") != strategy_id:
            raise ValueError("mechanism strategy receipt required")

        def artifact(path, expected_hash):
            path = Path(path)
            if not path.is_absolute() or path.suffix != ".json":
                raise ValueError("absolute JSON artifact path required")
            raw = path.read_bytes()
            if _sha(raw) != expected_hash:
                raise ValueError("mechanism artifact hash mismatch")
            return json.loads(raw)

        plan_hash = evidence.get("plan_sha256")
        plan = artifact(evidence["execution_plan_path"], plan_hash)
        result = artifact(evidence["raw_result_path"], evidence.get("raw_result_sha256"))
        proposal = artifact(plan["proposal_path"], plan["protocol_sha256"])
        authorization_id = "mechanism-pilot-4453584d086f5f27-approved-20261025"
        execution = evidence.get("execution", {})
        if (evidence.get("operation") != "mechanism_development_evaluation"
                or evidence.get("authorization_id") != authorization_id
                or plan.get("authorization_id") != authorization_id or result.get("authorization_id") != authorization_id
                or plan["protocol_sha256"] != strategy["provenance"]["plan_sha256"]
                or result.get("protocol_sha256") != plan["protocol_sha256"] or result.get("plan_sha256") != plan_hash
                or evidence.get("code_fingerprints") != plan["code_fingerprints"]
                or evidence.get("data_fingerprints") != plan["data_sha256"]
                or plan["data_sha256"] != proposal["data_sha256"]
                or _data_hashes(plan["data_sha256"]) != _data_hashes(strategy["provenance"]["data_sha256"])
                or execution != {"performed": True, "evidence_kind": "real_historical_backtest",
                                 "backtest_count": 18, "new_search": True, "registry_loaded": True}
                or plan.get("budget") != {"max_backtests": 72, "max_seconds": 1800}
                or plan.get("signal_state_reset_at_fold_start") is not True
                or evidence.get("independent_validation", False) is not False
                or result.get("candidate_count") != 3 or result.get("backtest_count") != 72):
            raise ValueError("mechanism execution scope, fingerprints or approved budget mismatch")
        for code, filename in (("optimizer_sha256", "strategy_optimization_v4.py"),
                               ("backtest_sha256", "backtest.py"),
                               ("mechanism_sha256", "research_mechanisms.py"),
                               ("source_adapter_sha256", "local_etf_research.py")):
            if plan["code_fingerprints"].get(code) != _sha(Path(__file__).with_name(filename).read_bytes()):
                raise ValueError("mechanism runtime engine fingerprint mismatch")
        candidates, strategy_ids = plan["candidate_ids"], plan["strategy_ids"]
        parent = strategy["parent_strategy_id"]
        scope = {"symbols": ["sh.510300", "sh.510500"], "windows": [["2018-01-01", "2021-12-31"]]}
        folds = [[f"{year}-01-01", f"{year}-12-31"] for year in (2019, 2020, 2021)]
        if (len(candidates) != 3 or len(set(candidates)) != 3 or strategy_id not in candidates
                or len(strategy_ids) != 4 or set(strategy_ids) != {parent, *candidates}
                or parent != "c75dc29bd2a4730c" or plan.get("scope") != scope
                or plan.get("scope") != proposal["data"]["scope"]
                or plan.get("scenarios") != proposal["scenarios"]
                or plan.get("folds") != folds or folds != proposal["windows"]["development_folds"]):
            raise ValueError("mechanism plan differs from registered development protocol")
        specs = {item["name"]: item for item in proposal["candidates"]}
        mechanisms = {parent: "breakout_only"}
        for candidate_id in candidates:
            registered = self.get(candidate_id)
            if registered is None or registered["frozen_status"] != CANDIDATE:
                raise ValueError("pilot includes an unregistered or frozen strategy")
            name = registered["parameters"].get("structure")
            spec = specs.get(name)
            if (spec is None or registered["provenance"]["plan_sha256"] != plan["protocol_sha256"]
                    or registered["parameters"] != {**spec["parameters"], "structure": name}
                    or registered["risk_contract"] != spec["risk_contract"]
                    or registered["evaluation_contract"] != spec["evaluation_contract"]):
                raise ValueError("pilot candidate parameters or contracts differ from protocol")
            mechanisms[candidate_id] = name
        if len(specs) != 3 or set(mechanisms.values()) != {"breakout_only", *specs}:
            raise ValueError("pilot must test all three distinct frozen mechanisms")
        scenarios = [scenario["id"] for scenario in plan["scenarios"]]
        if len(scenarios) != 3 or len(set(scenarios)) != 3:
            raise ValueError("exactly three frozen scenarios required")
        expected = {f"{sid}:{scenario}:{symbol}:{first[:4]}": (sid, scenario, symbol, first[:4])
                    for sid in strategy_ids for scenario in scenarios for symbol in scope["symbols"] for first, _ in folds}
        cells = result.get("cells", [])
        by_key = {cell["effect_key"]: cell for cell in cells}
        own_keys = {cell_key for cell_key, (sid, *_) in expected.items() if sid == strategy_id}
        if (len(cells) != 72 or len(by_key) != 72 or set(by_key) != set(expected)
                or len(evidence.get("effect_keys", [])) != 18 or set(evidence["effect_keys"]) != own_keys
                or key != "mechanism-evaluation:" + plan_hash + ":" + strategy_id):
            raise ValueError("complete unique 72-cell pilot and exact 18-cell candidate receipt required")
        evaluation = result["evaluations"].get(strategy_id)
        if (not isinstance(evaluation, dict) or evidence.get("evaluation") != evaluation
                or set(result["evaluations"]) != set(candidates)
                or evaluation.get("status") not in {REJECTED, "INCONCLUSIVE", VALIDATION_PENDING}
                or evaluation.get("accepted") is not (evaluation["status"] == VALIDATION_PENDING)
                or not isinstance(evaluation.get("reasons"), list)
                or set(evaluation.get("scenarios", {})) != set(scenarios)):
            raise ValueError("mechanism evaluation must match actual development result")
        status = CANDIDATE if evaluation["status"] == "INCONCLUSIVE" else evaluation["status"]
        body = _json(evidence)
        with closing(self._connect(write=True)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            grant_row = db.execute("SELECT document,revoked_reason FROM authorization_ledger WHERE authorization_id=?", (authorization_id,)).fetchone()
            if grant_row is None or grant_row[1] is not None:
                raise ValueError("approved mechanism authorization missing or revoked")
            grant = json.loads(grant_row[0])
            if (grant.get("status") != "granted" or grant.get("operation") != "mechanism_development_pilot"
                    or grant.get("protocol_sha256") != plan["protocol_sha256"] or grant.get("scope") != scope
                    or grant.get("resource_budget") != {"max_attempts": 1, "max_backtests": 72, "max_candidates": 3, "max_seconds": 1800}
                    or grant.get("independent_validation") is not False or grant.get("v4_budget_reset") is not False):
                raise ValueError("mechanism grant does not authorize this frozen pilot")
            task = db.execute("SELECT payload FROM research_tasks WHERE id=?", (evidence.get("task_id"),)).fetchone()
            if task is None or any(json.loads(task[0]).get(field) != expected_value for field, expected_value in (
                    ("plan_sha256", plan_hash), ("protocol_sha256", plan["protocol_sha256"]), ("authorization_id", authorization_id))):
                raise ValueError("mechanism journal task is not bound to execution plan")
            journal = db.execute("SELECT effect_key,state,result FROM execution_effects WHERE task_id=?", (evidence["task_id"],)).fetchall()
            if len(journal) != 72 or {row[0] for row in journal} != set(expected):
                raise ValueError("mechanism SQL journal must contain all 72 cells")
            for cell_key, state, raw in journal:
                cell = by_key[cell_key]
                sid, scenario, symbol, year = expected[cell_key]
                actual = {field: value for field, value in cell.items() if field != "effect_key"}
                if (state != "done" or json.loads(raw) != actual
                        or tuple(actual.get(field) for field in ("strategy_id", "scenario", "symbol", "fold")) != (sid, scenario, symbol, year)
                        or actual.get("mechanism") != mechanisms[sid]
                        or actual.get("plan_sha256") != plan_hash or actual.get("code_fingerprints") != plan["code_fingerprints"]
                        or actual.get("data_fingerprints") != plan["data_sha256"]):
                    raise ValueError("mechanism cell lacks matching completed engine journal evidence")
                _json(actual)
                performed = actual.get("execution", {}).get("performed")
                if performed is True:
                    metrics = actual.get("metrics")
                    required_metrics = {"symbol", "fold", "validation_window", "price_return", "max_drawdown", "sharpe",
                                        "round_trips", "total_cost", "total_commission", "total_slippage", "gross_turnover",
                                        "benchmark_price_return", "return_basis", "equity_observations"}
                    if (actual["execution"] != {"performed": True, "engine": "marketlab.backtest.run_backtest"}
                            or not isinstance(metrics, dict) or required_metrics - metrics.keys()
                            or metrics["symbol"] != symbol or metrics["fold"] != year
                            or metrics["validation_window"] != [year + "-01-01", year + "-12-31"]
                            or metrics["return_basis"] != "price_only" or not isinstance(actual.get("trades"), list)
                            or type(metrics["round_trips"]) is not int or metrics["round_trips"] != len(actual["trades"])):
                        raise ValueError("mechanism successful cell metrics and trades are incomplete")
                elif (performed is not False or cell_key in own_keys or actual.get("execution") != {"performed": False, "engine": "marketlab.backtest.run_backtest"}
                      or not isinstance(actual.get("error"), dict) or not {"type", "message"} <= actual["error"].keys()
                      or actual.get("metrics") is not None or actual.get("trades") != []):
                    raise ValueError("target mechanism requires 18 performed cells; failed peers require technical evidence")
            old = db.execute("SELECT candidate_id,evidence FROM strategy_reproductions WHERE idempotency_key=?", (key,)).fetchone()
            event = db.execute("SELECT candidate_id,status,evidence FROM strategy_status_events WHERE idempotency_key=?", (key,)).fetchone()
            if old or event:
                if old != (strategy_id, body) or event != (strategy_id, status, body):
                    raise ValueError("immutable mechanism evaluation receipt differs")
                return {"key": key, "candidate_id": strategy_id, "status": status, "inserted": False}
            latest = db.execute("SELECT status FROM strategy_status_events WHERE candidate_id=? ORDER BY rowid DESC LIMIT 1", (strategy_id,)).fetchone()
            if (latest[0] if latest else strategy["frozen_status"]) != CANDIDATE:
                raise ValueError("mechanism candidate was already resolved")
            db.execute("INSERT INTO strategy_reproductions(idempotency_key,candidate_id,evidence) VALUES (?,?,?)", (key, strategy_id, body))
            db.execute("INSERT INTO strategy_status_events(idempotency_key,candidate_id,status,evidence) VALUES (?,?,?,?)", (key, strategy_id, status, body))
        return {"key": key, "candidate_id": strategy_id, "status": status, "inserted": True}
