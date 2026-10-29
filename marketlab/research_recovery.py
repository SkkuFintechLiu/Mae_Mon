"""Recover durable research, then reproduce registered frozen strategies without a new search."""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile

from .research_director_v2 import ResearchDirectorV2
from .research_memory import ResearchMemory
from .research_orchestrator import Store
from .research_permissions import DEFAULT_CONSENT, PermissionManager
from .storage import StorageManager, connect_database
from .strategy_registry import StrategyRegistry
from . import strategy_optimization_v4 as v4

BASELINE = "c75dc29bd2a4730c"


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _key(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, allow_nan=False).encode()).hexdigest()


def _artifacts(storage):
    plan_path = storage.state / "plan.json"
    plan_hash = _sha(plan_path)
    return plan_path, storage.state / "experiments" / plan_hash[:16] / "raw_result.json"


def recover():
    storage = StorageManager()
    migrated = storage.migrate()
    plan, result = _artifacts(storage)
    registered = StrategyRegistry(storage.queue_path).recover(plan, result, storage.memory_path)
    store = Store(storage.queue_path)
    key = "research-recovery:" + _key({"plan": registered["plan_sha256"],
                                      "result": registered["raw_result_sha256"]})
    previous = store.evidence(key)
    if previous is not None:
        return {**previous, "reused": True, "current_integrity": migrated["integrity"]}
    backup = storage.backup()
    receipt = {"operation": "recover_existing_research", "storage": migrated,
               "registry": registered, "backup": backup,
               "research_status": "EXHAUSTED_RESEARCH_BUDGET", "new_search_performed": False}
    store.save_evidence(key, receipt)
    return receipt


def status():
    """Read-only: missing storage is an error, never an empty initialized database."""
    storage = StorageManager()
    verified = storage.verify()
    _retained_history(storage)
    strategies = StrategyRegistry(storage.queue_path, readonly=True).list()
    with closing(connect_database(storage.queue_path, mode="ro")) as db:
        baseline = next((s for s in strategies if s["candidate_id"] == BASELINE), None)
        tasks = db.execute("SELECT count(*) FROM research_tasks").fetchone()[0]
        reproductions = db.execute("SELECT candidate_id,evidence FROM strategy_reproductions ORDER BY rowid").fetchall()
    with closing(connect_database(storage.memory_path, mode="ro")) as db:
        research = db.execute("SELECT count(*) FROM research").fetchone()[0]
        knowledge = db.execute("SELECT count(*) FROM knowledge").fetchone()[0]
    plan_path, result_path = _artifacts(storage)
    plan, result = json.loads(plan_path.read_bytes()), json.loads(result_path.read_bytes())
    expected_ids = {s["candidate_id"] for s in plan["candidates"]}
    if result["plan_sha256"] != _sha(plan_path) or not expected_ids <= {s["candidate_id"] for s in strategies}:
        raise ValueError("registry or historical budget is inconsistent with frozen evidence")
    exhausted = result["candidate_count"] >= plan["resource_budget"]["max_candidates"]
    return {"database": str(storage.queue_path), "memory_database": str(storage.memory_path),
            "integrity": verified["integrity"], "tasks": tasks, "research_records": research,
            "knowledge_records": knowledge, "strategy_count": len(strategies),
            "strategy_states": dict(Counter(s["status"] for s in strategies)),
            "baseline_loadable": baseline is not None and baseline["parameters"]["entry_lookback"] == 20
                and baseline["parameters"]["exit_lookback"] == 10 and baseline["parameters"]["max_holding_days"] == 20,
            "baseline_id": BASELINE,
            "budget_status": "EXHAUSTED_RESEARCH_BUDGET" if exhausted else "BLOCKED_PENDING_BUDGET_REVIEW",
            "budget_spent_candidates": result["candidate_count"],
            "budget_limit_candidates": plan["resource_budget"]["max_candidates"],
            "budget_spent_backtests": result["backtest_count"],
            "budget_limit_backtests": plan["resource_budget"]["max_backtests"],
            "reproductions": [{"strategy_id": sid, "state": json.loads(raw).get("state"),
                               "matches_frozen_result": json.loads(raw).get("matches_frozen_result")}
                              for sid, raw in reproductions],
            "unavailable": {s["candidate_id"]: s["unavailable"] for s in strategies if s["unavailable"]}}


def reproduce(strategy_id=BASELINE, data_root=v4.DEFAULT_DATA):
    storage = StorageManager()
    storage.verify()
    registry = StrategyRegistry(storage.queue_path)
    strategy = registry.get(strategy_id)
    if strategy is None:
        raise ValueError("strategy is not registered")
    plan_path, result_path = _artifacts(storage)
    plan = json.loads(plan_path.read_bytes())
    provenance = strategy["provenance"]
    if _sha(plan_path) != provenance["plan_sha256"] or _sha(result_path) != provenance["raw_result_sha256"]:
        raise ValueError("registered strategy evidence has changed")
    fingerprints = {"optimizer_sha256": _sha(v4.__file__),
                    "backtest_sha256": _sha(Path(v4.__file__).with_name("backtest.py")),
                    "source_adapter_sha256": _sha(Path(v4.__file__).with_name("local_etf_research.py")),
                    "recovery_sha256": _sha(__file__)}
    engine, engine_snapshot = None, None
    if fingerprints["backtest_sha256"] != plan["code_fingerprints"]["backtest_sha256"]:
        import importlib.util
        old_hash = plan["code_fingerprints"]["backtest_sha256"]
        engine_snapshot = storage.root / "history/artifacts/mechanism_research/engine_source" / old_hash / "backtest.py"
        if engine_snapshot.is_symlink() or _sha(engine_snapshot) != old_hash:
            raise ValueError("verified frozen engine snapshot required for historical reproduction")
        spec = importlib.util.spec_from_file_location("marketlab._replay_frozen_" + old_hash[:16], engine_snapshot)
        historical = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(historical)
        engine = historical.run_backtest
        fingerprints["library_backtest_sha256"] = fingerprints["backtest_sha256"]
        fingerprints["backtest_sha256"] = old_hash
    # Recheck live policy and revocations even when an earlier receipt can be reused.
    manager = PermissionManager(v4.DEFAULT_GRANT, DEFAULT_CONSENT)
    permission = v4._permission(manager)
    if permission["decision"] != plan["permission"] or permission["grant_sha256"] != plan["grant_sha256"]:
        raise ValueError("current permission differs from frozen V4")
    key = "registered-reproduction:" + _key({"strategy_id": strategy_id,
        "plan_sha256": provenance["plan_sha256"], "raw_result_sha256": provenance["raw_result_sha256"],
        "code_fingerprints": fingerprints, "data_fingerprints": provenance["data_sha256"]})
    previous = next((h for h in strategy["reproduction_history"] if h["key"] == key), None)
    if previous:
        for code, expected_hash in plan["data_sha256"].items():
            source = Path(data_root) / "daily" / "raw" / (code + ".csv")
            if source.is_symlink() or _sha(source) != expected_hash:
                raise ValueError("current raw data differs from the saved reproduction")
        return {"reused": True, "key": key, "evidence": previous["evidence"]}
    bars, data_evidence = v4._load_development_data(Path(data_root), manager, plan)
    fresh = v4._summarize(strategy["frozen_spec"], bars, engine=engine)
    expected = strategy["raw_result"]
    mismatches = [field for field, value in fresh.items() if expected.get(field) != value]
    if mismatches:
        raise ValueError("actual historical reproduction differs: " + ", ".join(mismatches))
    # Evaluate unchanged frozen gates against registered, previously observed peers only.
    peers = [deepcopy(s["raw_result"]) for s in registry.list() if s.get("raw_result") is not None]
    peers = [fresh if p["candidate_id"] == strategy_id else p for p in peers]
    v4._neighborhood_sensitivity(peers)
    baseline = next(p for p in peers if p["candidate_id"] == BASELINE)
    if strategy_id == BASELINE:
        gate = {"acceptance": "baseline_reference", "failure_reasons": []}
    else:
        accepted, reasons = v4._eligible(fresh, baseline)
        if accepted and strategy_id not in v4._pareto_front(peers):
            accepted = False
            reasons.append("dominated on the predeclared multi-objective Pareto frontier")
        gate = {"acceptance": "eligible" if accepted else "rejected", "failure_reasons": reasons}
    if gate["acceptance"] != expected["acceptance"] or gate["failure_reasons"] != expected["failure_reasons"]:
        raise ValueError("frozen acceptance gate did not reproduce")
    receipt = {"operation": "frozen_candidate_reproduction", "strategy_id": strategy_id,
        "candidate_id": strategy_id, "state": "REPRODUCED", "code_fingerprints": fingerprints,
        "frozen_code_fingerprints": plan["code_fingerprints"], "data_fingerprints": plan["data_sha256"],
        "data_evidence": data_evidence, "plan_sha256": provenance["plan_sha256"],
        "raw_result_sha256": provenance["raw_result_sha256"], "permission": permission,
        "execution": {"performed": True, "evidence_kind": "real_historical_backtest",
                      "backtest_count": 6, "new_search": False, "registry_loaded": True,
                      **({"engine_snapshot_path": str(engine_snapshot)} if engine_snapshot else {})},
        "matches_frozen_result": True, "gate_reproduced": True,
        "reproduced": fresh, "frozen_gate": gate,
        "research_budget": {"status": "EXHAUSTED_RESEARCH_BUDGET", "candidates_spent": 72,
                            "backtests_spent": 432, "additional_search_evaluations": 0},
        "independent_validation": False, "return_basis": "price_only"}
    registry.record_reproduction(strategy_id, receipt, key=key)
    storage.backup(storage.queue_path)
    reloaded = StrategyRegistry(storage.queue_path).get(strategy_id)
    if not any(h["key"] == key and h["evidence"] == receipt for h in reloaded["reproduction_history"]):
        raise ValueError("reproduction was not independently reloadable")
    return {"reused": False, "key": key, "evidence": receipt}


def director(data_root=v4.DEFAULT_DATA, max_tasks=4):
    from .family_research import run_family_research
    return run_family_research(data_root=data_root, max_tasks=max_tasks)


def _identity(storage):
    """Stable persisted records, not a report file or process-local cache."""
    rows = {}
    for path, tables in ((storage.queue_path, ("research_tasks", "strategy_registry", "strategy_reproductions")),
                        (storage.memory_path, ("research", "knowledge"))):
        with closing(connect_database(path, mode="ro")) as db:
            for table in tables:
                rows[table] = db.execute('SELECT * FROM "' + table + '" ORDER BY rowid').fetchall()
    return _key(rows)


def _retained_history(storage):
    inventory = json.loads(Path(storage.config["inventory_path"]).read_bytes())
    retained = {}
    for entry in inventory:
        current = storage.database_path(entry["source"])
        with closing(sqlite3.connect(Path(entry["backup"]).as_uri() + "?mode=ro", uri=True)) as before, \
                closing(connect_database(current, mode="ro")) as after:
            tables = [r[0] for r in before.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
            for table in tables:
                quoted = '"' + table.replace('"', '""') + '"'
                columns = [r[1] for r in before.execute("PRAGMA table_info(" + quoted + ")")]
                query = "SELECT " + ",".join('"' + c.replace('"', '""') + '"' for c in columns) + " FROM " + quoted
                old = Counter(_key(row) for row in before.execute(query))
                new = Counter(_key(row) for row in after.execute(query))
                if old - new:
                    raise ValueError("historical rows missing or changed: " + str(current) + ":" + table)
                retained[entry["source"] + ":" + table] = sum(old.values())
    return retained


def _restart_probe(directory, import_root, task, contract, identity):
    """Run a fresh interpreter while denying access to every original runs artifact."""
    source_root = StorageManager().source_root
    payload = {"kind": task["name"], "payload": task["payload"],
               "key": task["idempotency_key"], "contract": contract, "id": task["id"]}
    script = '''
import json, os, sys
from pathlib import Path
from urllib.parse import urlparse, unquote
blocked = Path(sys.argv[1]).resolve() / 'runs'
def guard(event, args):
    if event not in ('open', 'sqlite3.connect') or not args or not isinstance(args[0], (str, bytes)):
        return
    raw = os.fsdecode(args[0])
    path = Path(unquote(urlparse(raw).path) if raw.startswith('file:') else raw).resolve()
    if path == blocked or blocked in path.parents:
        raise RuntimeError('original runs access denied during recovery proof: ' + str(path))
sys.addaudithook(guard)
from marketlab.storage import StorageManager
from marketlab.strategy_registry import StrategyRegistry
from marketlab.research_orchestrator import Store
from marketlab.research_recovery import _identity
s = StorageManager(); s.verify()
p = json.loads(sys.argv[2]); store = Store(s.queue_path)
same = store.create(p['kind'], p['payload'], key=p['key'], contract=p['contract'], max_attempts=1)
assert same['id'] == p['id']
def forbidden(*_):
    raise AssertionError('same task executed twice')
assert store.run_one({p['kind']: forbidden}, task_ids={same['id']}) is None
assert _identity(s) == sys.argv[3]
assert StrategyRegistry(s.queue_path, readonly=True).get('c75dc29bd2a4730c')['status'] == 'BASELINE'
print(json.dumps({'pid':os.getpid(),'cwd':os.getcwd(),'database':str(s.queue_path),
                  'task_id':same['id'],'attempts':same['attempts'],'identity':_identity(s),
                  'original_runs_access':'denied','repeat_execution':False}))
'''
    env = {**os.environ, "PYTHONPATH": str(import_root), "PYTHONDONTWRITEBYTECODE": "1"}
    process = subprocess.run([sys.executable, "-B", "-c", script, str(source_root),
                              json.dumps(payload), identity], cwd=directory, env=env,
                             capture_output=True, text=True, timeout=60)
    if process.returncode:
        raise ValueError("independent restart/cwd proof failed: " + process.stderr[-3000:])
    return json.loads(process.stdout)


def verify():
    storage = StorageManager()
    storage.verify()
    registry = StrategyRegistry(storage.queue_path, readonly=True)
    strategies = registry.list()
    reproductions = [(s, h) for s in strategies for h in s["reproduction_history"]
                     if h["evidence"].get("matches_frozen_result") is True
                     and h["evidence"].get("gate_reproduced") is True
                     and h["evidence"].get("execution", {}).get("registry_loaded") is True
                     and h["evidence"].get("execution", {}).get("evidence_kind") == "real_historical_backtest"
                     and h["evidence"].get("code_fingerprints", {}).get("optimizer_sha256") == _sha(v4.__file__)
                     and h["evidence"].get("code_fingerprints", {}).get("recovery_sha256") == _sha(__file__)]
    for strategy, history in reproductions:
        registry._validate_receipt(strategy["candidate_id"], history["evidence"])
    if not any(s["candidate_id"] == BASELINE for s, _ in reproductions) or not any(
            s["parameters"]["structure"] != "breakout_only" for s, _ in reproductions):
        raise ValueError("actual registered baseline and structural-candidate reproductions required")
    store = Store(storage.queue_path)
    plan, result = _artifacts(storage)
    payload = {"plan_sha256": _sha(plan), "raw_result_sha256": _sha(result),
               "code_fingerprints": {name: _sha(Path(__file__).with_name(name)) for name in
                   ("research_recovery.py", "storage.py", "strategy_registry.py", "research_director_v2.py",
                    "strategy_optimization_v4.py", "backtest.py", "research_orchestrator.py", "research_permissions.py")}}
    contract = {"original_goal": "Restore real durable databases, registered strategies and authorized engine reproduction; do not claim a new optimized strategy",
        "required_operations": ["verify_recovered_research"],
        "allowed_tools": ["handler:research_recovery_acceptance", "sqlite", "python_standard_library"],
        "paths": {"read": [str(storage.source_root), str(storage.root), str(storage.backup_root)],
                  "write": [str(storage.root), str(storage.backup_root)]},
        "authorization": {"basis": "explicit current database/strategy recovery request; no new optimization"},
        "expected_outputs": [{"kind": "sqlite", "path": str(storage.queue_path),
                              "table": "strategy_registry", "key_column": "candidate_id", "key": BASELINE}],
        "assertions": [{"field": "all_acceptance_passed", "equals": True},
                       {"field": "strategy_count", "at_least": 72},
                       {"field": "search_budget_reset", "equals": False}],
        "resource_budget": {"max_operations": 1, "max_seconds": 180},
        "completion_condition": "A-J actual database, backup restore, registered real engine receipts and fresh-process identity proofs",
        "stop_conditions": ["missing_or_corrupt_state", "missing_actual_reproduction", "historical_evidence_changed"],
        "retry_safe": True}
    task = store.create("research_recovery_acceptance", payload, key="research-recovery:acceptance:" + _key(payload),
                        max_attempts=1, contract=contract)
    if task["execution_state"] == "COMPLETED_VERIFIED":
        _retained_history(storage)
        return {"reused": True, "task_id": task["id"], **task["result"]}

    def inspect(*_):
        retained = _retained_history(storage)
        decision = director()
        backup = storage.backup()
        with tempfile.TemporaryDirectory(prefix="marketlab-recovery-proof-") as temporary:
            temporary = Path(temporary).resolve()
            restored = []
            for entry in backup["databases"]:
                target = temporary / "restored" / Path(entry["source"]).relative_to(storage.root)
                target.parent.mkdir(parents=True, exist_ok=True)
                if target.exists():
                    raise ValueError("restore target already exists")
                with closing(sqlite3.connect(Path(entry["backup"]).as_uri() + "?mode=ro", uri=True)) as source, \
                        closing(sqlite3.connect(target)) as destination:
                    source.backup(destination)
                with closing(sqlite3.connect(target.as_uri() + "?mode=ro", uri=True)) as independent:
                    if independent.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                        raise ValueError("independent restored backup is corrupt")
                    for table, count in entry["counts"].items():
                        actual = independent.execute('SELECT COUNT(*) FROM "' + table.replace('"', '""') + '"').fetchone()[0]
                        if actual != count:
                            raise ValueError("independent restored backup lost records")
                restored.append(entry["backup"])
            identity = _identity(storage)
            external_cwd = temporary / "cwd"; external_cwd.mkdir()
            cwd_probe = _restart_probe(external_cwd, Path(__file__).resolve().parents[1], task, contract, identity)
            # The user's repository has no HEAD; exercise real worktree semantics in a disposable repository.
            checkout = temporary / "checkout"; checkout.mkdir()
            shutil.copytree(Path(__file__).parent, checkout / "marketlab", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
            (checkout / "config").mkdir()
            for name in ("storage.json", "research_authorization.strategy_optimization_v4.json",
                         "data_access_consent.baostock_etf_research.json"):
                shutil.copyfile(Path(__file__).resolve().parents[1] / "config" / name, checkout / "config" / name)
            worktree = temporary / "worktree"
            for command in (["git", "init", "-q"], ["git", "add", "marketlab", "config"],
                            ["git", "-c", "user.name=MarketLab", "-c", "user.email=local@marketlab.invalid",
                             "commit", "-qm", "isolated recovery probe"],
                            ["git", "worktree", "add", "--detach", "--quiet", str(worktree)]):
                process = subprocess.run(command, cwd=checkout, capture_output=True, text=True, timeout=30)
                if process.returncode:
                    raise ValueError("isolated worktree probe failed: " + process.stderr[-1000:])
            worktree_probe = _restart_probe(worktree, worktree, task, contract, identity)
        observed = status()
        accepted = {"A": storage.queue_path.is_file(), "B": bool(retained), "C": len(restored) == 15,
                    "D": observed["baseline_loadable"], "E": observed["strategy_count"] >= 72,
                    "F": bool(reproductions), "G": cwd_probe["identity"] == identity,
                    "H": cwd_probe["original_runs_access"] == worktree_probe["original_runs_access"] == "denied",
                    "I": cwd_probe["task_id"] == worktree_probe["task_id"] == task["id"],
                    "J": decision["status"] == "EXHAUSTED_RESEARCH_BUDGET" and observed["baseline_loadable"]}
        receipt = {"execution": {"operations": ["verify_recovered_research"], "evidence_kind": "actual_database_restore_and_restart"},
                   "all_acceptance_passed": all(accepted.values()), "acceptance_A_J": accepted,
                   "strategy_count": observed["strategy_count"], "search_budget_reset": False,
                   "retained_historical_rows": retained, "restored_backups": restored,
                   "restart_probes": [cwd_probe, worktree_probe], "state_identity": identity,
                   "real_reproduction_keys": [h["key"] for _, h in reproductions],
                   "research_status": decision["status"], "recovery_status": "RESTORED_AND_REPRODUCIBLE",
                   "new_optimized_strategy_found": False, "database": str(storage.queue_path)}
        store.save_evidence("research-recovery:actual-acceptance:" + _key(payload), receipt)
        return receipt

    store.run_one({"research_recovery_acceptance": inspect}, task_ids={task["id"]}, worker="recovery-verifier")
    final = store.get(task["id"])
    if final["execution_state"] != "COMPLETED_VERIFIED":
        raise ValueError("recovery acceptance incomplete: " + str(final["error"]))
    storage.backup()
    return {"task_id": task["id"], **final["result"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("recover", "status", "reproduce", "director", "families", "family-backtest", "research", "diagnose", "optimize", "backup", "verify"))
    parser.add_argument("--strategy", default=BASELINE)
    parser.add_argument("--data-root", type=Path, default=v4.DEFAULT_DATA)
    parser.add_argument("--max-tasks", type=int, default=4, help="finite offline director task limit (1..8)")
    args = parser.parse_args()
    try:
        if args.action == "recover":
            result = recover()
        elif args.action == "status":
            result = status()
        elif args.action == "reproduce":
            result = reproduce(args.strategy, args.data_root)
        elif args.action in {"director", "families"}:
            result = director(args.data_root, args.max_tasks)
        elif args.action == "family-backtest":
            from .family_backtest import run_family_backtest
            result = run_family_backtest(args.data_root)
        elif args.action == "research":
            from .research_continuation import design_mechanism_research
            result = design_mechanism_research()
        elif args.action == "diagnose":
            from .trade_mechanism_research import run_diagnostics
            result = run_diagnostics(args.data_root)
        elif args.action == "optimize":
            from .policy_optimization import optimize
            result = optimize(args.data_root)
        elif args.action == "verify":
            result = verify()
        else:
            result = StorageManager().backup()
    except (ValueError, RuntimeError, OSError, sqlite3.Error) as exc:
        # An execution blocker is evidence of non-completion, not a synthetic success.
        result = {"state": "BLOCKED", "operation": args.action,
                  "reason_type": type(exc).__name__, "reason": str(exc)}
        try:
            storage = StorageManager()
            storage.verify()
            Store(storage.queue_path).save_evidence("research-recovery:blocker:" + _key(result), result)
        except (ValueError, RuntimeError, OSError, sqlite3.Error):
            pass  # A missing/corrupt store must not be created to record its own loss.
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        raise SystemExit(2) from exc
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    if args.action == "optimize" and result.get("status") != "CYCLE_COMPLETE":
        raise SystemExit(2)
    if args.action == "family-backtest" and result.get("status") not in {"REJECTED", "INCONCLUSIVE", "DEVELOPMENT_SUPPORT"}:
        raise SystemExit(2)


if __name__ == "__main__":
    main()
