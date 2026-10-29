"""Persistent V3 opportunity-to-experiment loop using the V1/V2 local queue and memory."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import time

from .research_critic_v2 import evaluate_experiment_v3
from .research_experiments_v3 import design_experiment, run_frozen_experiment
from .research_memory import ResearchMemory
from .research_opportunities_v3 import ResearchOpportunityEngineV3
from .research_orchestrator import Store
from .research_permissions import DEFAULT_CONSENT, PermissionManager, ROOT
from .storage import connect_database, database_path

DEFAULT_V2_STATE = ROOT / "runs/autonomous_research_v2_validation_20261024"
DEFAULT_GRANT_V2 = ROOT / "config/research_authorization.autonomous_v2.json"
DEFAULT_DATA = Path("/Users/liuhongchuan/WorkBuddy/Action Price/pa_replay_project/data/ashare")


def _encoded(value) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2,
                       allow_nan=False) + "\n").encode("utf-8")


def _immutable_json(path: Path, value) -> str:
    payload = _encoded(value)
    digest = hashlib.sha256(payload).hexdigest()
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        if path.read_bytes() != payload:
            raise ValueError(f"immutable V3 artifact differs: {path}")
        return digest
    temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    with temporary.open("xb") as stream:
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())
    try:
        os.link(temporary, path)
    except FileExistsError:
        if path.read_bytes() != payload:
            raise ValueError(f"concurrent immutable V3 artifact differs: {path}")
    finally:
        temporary.unlink(missing_ok=True)
    return digest


def _atomic_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def _control(state: Path) -> str:
    path = database_path(Path(state) / "queue.sqlite3").parent / "control.json"
    if not path.exists():
        return "running"
    value = json.loads(path.read_text(encoding="utf-8"))
    if value.get("state") not in {"running", "paused", "stopped"}:
        raise ValueError("invalid V3 service control state")
    return value["state"]


def _bootstrap_v2(memory: ResearchMemory, v2_state: Path) -> None:
    source_path = database_path(v2_state / "memory.sqlite3")
    if not source_path.is_file():
        raise ValueError("existing V2 Research Memory is required for V3")
    source = connect_database(source_path, mode="ro")
    try:
        history = source.execute("SELECT task_id,kind,record FROM research ORDER BY created_at,rowid").fetchall()
        knowledge = source.execute("SELECT category,signature,entry FROM knowledge ORDER BY created_at,rowid").fetchall()
    finally:
        source.close()
    for task_id, kind, record in history:
        memory.save(task_id, kind, json.loads(record))
    for category, signature, entry in knowledge:
        memory.remember(category, signature, json.loads(entry))


def _save_experiment(state: Path, data_root: Path, manager: PermissionManager,
                     memory: ResearchMemory, kind: str, payload: dict, checkpoint):
    direction = payload["research_direction"]
    experiment_dir = state / "experiments" / direction
    plan_path = state / "plans" / f"{direction}.json"
    plan_bytes = plan_path.read_bytes()
    plan_hash = hashlib.sha256(plan_bytes).hexdigest()
    if plan_hash != payload.get("plan_sha256"):
        raise ValueError("frozen V3 plan changed after queue submission")
    plan = json.loads(plan_bytes)
    if kind != plan["task_kind"]:
        raise ValueError("queued task kind differs from frozen V3 plan")
    permission = manager.check({"name": kind, "payload": plan["scope"]})
    if not permission.get("allowed") or permission != plan["permission"]:
        raise ValueError("V3 permission changed after plan freeze")
    raw = run_frozen_experiment(plan, data_root, manager)
    raw_hash = _immutable_json(experiment_dir / "raw_result.json", raw)
    critic = evaluate_experiment_v3(
        plan, raw, {"plan_sha256": plan_hash}, permission, memory.history())
    critic_hash = _immutable_json(experiment_dir / "critic.json", critic)
    failed = critic["status"] == "reject"
    record = {
        "data_version": "frozen-baostock-two-etf-v3-scoped-windows",
        "source": plan["data_availability"]["source"], "hypothesis": plan["hypothesis"],
        "design": plan, "parameters": plan["parameters"], "result": raw,
        "independent_evaluation": critic,
        "failure_reason": ("Critic rejected experiment output." if failed else
                           critic["conclusion"] if critic["conclusion"] != "descriptive_support" else None),
        "recommendations": (["preserve_candidate_until_new_independent_window_is_authorized"]
                            if critic["conclusion"].startswith("evidence_insufficient") else
                            ["do_not_reuse_2023_as_fresh_oos"]),
        "code_fingerprints": raw["code_fingerprints"],
        "data_fingerprints": raw["data_fingerprints"], "permission": permission,
        "research_direction": direction, "evidence_sources": plan["hypothesis"]["evidence_sources"],
        "plan_sha256": plan_hash, "raw_result_sha256": raw_hash, "critic_sha256": critic_hash,
        "consent_sha256": hashlib.sha256(manager.consent_path.read_bytes()).hexdigest(),
        "tool_calls": ["PermissionManager.check", "load_etfs", "run_frozen_experiment",
                       "ResearchCriticV2.evaluate_experiment_v3", "ResearchMemory.save"],
    }
    memory.save(direction, kind, record)
    memory.remember("experience", direction, {
        "source": str(experiment_dir / "raw_result.json"), "claim": plan["hypothesis"]["statement"],
        "status": critic["conclusion"], "critic_status": critic["status"],
        "reason": critic["checks"]["sample_power"]["reasons"],
        "evidence_sources": plan["hypothesis"]["evidence_sources"]})
    memory.remember("strategy", direction, {
        "source": str(experiment_dir / "critic.json"), "claim": "V3 descriptive research result; not a trading signal.",
        "status": "diagnostic_only", "risk_contract": critic["a7_risk"],
        "evaluation_contract": critic["a8_attribution"]})
    return {"research_id": direction, "plan_sha256": plan_hash,
            "raw_result_sha256": raw_hash, "critic_sha256": critic_hash,
            "conclusion": critic["conclusion"]}


def tick(state: Path, data_root: Path = DEFAULT_DATA, *, v2_state: Path = DEFAULT_V2_STATE,
         max_tasks_per_day: int = 2):
    state = database_path(Path(state) / "queue.sqlite3").parent
    v2_state = database_path(Path(v2_state) / "queue.sqlite3").parent
    data_root = Path(data_root)
    resolved_state, resolved_v2 = state.resolve(), v2_state.resolve()
    if (resolved_state == resolved_v2 or resolved_state in resolved_v2.parents
            or resolved_v2 in resolved_state.parents):
        raise ValueError("V3 state must be separate from the V2 state tree")
    state.mkdir(parents=True, exist_ok=True)
    store, memory = Store(state / "queue.sqlite3"), ResearchMemory(state / "memory.sqlite3")
    _bootstrap_v2(memory, v2_state)
    control = _control(state)
    if control != "running":
        return {"status": control, "control": control, "run": None,
                "tasks": store.list_tasks(), "research": memory.history()}
    manager = PermissionManager(DEFAULT_GRANT_V2, DEFAULT_CONSENT)
    director = ResearchOpportunityEngineV3()
    ranked = director.rank(memory.history(), memory.recall(), manager)
    persisted_sources = {}
    for task in store.list_tasks():
        payload = task.get("payload")
        queued = payload.get("candidate") if isinstance(payload, dict) else None
        source = queued.get("source_finding") if isinstance(queued, dict) else None
        if isinstance(queued, dict) and isinstance(source, dict):
            persisted_sources.setdefault((queued.get("experiment_type"), source.get("task_id")), []).append(task)
    for candidate in ranked:
        source_task = candidate.get("source_finding", {}).get("task_id")
        prior = persisted_sources.get((candidate["experiment_type"], source_task), [])
        if (any(task["status"] in {"completed", "running", "paused", "ready"} for task in prior)
                or prior and not candidate["eligible"]):
            continue
        task_kind = candidate.get("task_kind")
        plan_hash = None
        design_failed = False
        if candidate["eligible"]:
            try:
                plan = design_experiment(candidate, manager, data_root)
                execution_id = hashlib.sha256(_encoded({
                    "candidate_id": candidate["id"], "permission": plan["permission"],
                    "data_availability": plan["data_availability"], "code_fingerprint": plan["code_fingerprint"]
                })).hexdigest()[:24]
                plan["research_direction"] = execution_id
                candidate["execution_id"] = execution_id
                plan_hash = _immutable_json(state / "plans" / f"{execution_id}.json", plan)
                candidate["plan_sha256"] = plan_hash
            except (OSError, ValueError, KeyError, TypeError) as exc:
                candidate["eligible"] = False
                candidate["preflight"]["reason"] = f"data_or_design_preflight_failed:{type(exc).__name__}:{exc}"
                candidate["preflight"]["data_feasible"] = False
                design_failed = True
        if design_failed and prior:
            continue
        queue_kind = task_kind or "data_request_v3"
        execution_id = candidate.get("execution_id")
        task = store.create(queue_kind, {"research_direction": execution_id or candidate["id"],
                                         "candidate": candidate,
                                         "plan_sha256": plan_hash},
                           key=execution_id or candidate["id"], priority=candidate["score"], max_attempts=2)
        if task["status"] == "blocked" and candidate["eligible"]:
            store.unblock(task["id"])
        if not candidate["eligible"] and task["status"] == "ready":
            reason = candidate["preflight"].get("reason") or candidate["feasibility_reason"]
            store.block(task["id"], reason or "candidate is not executable")
    cycle = {"created_at": datetime.now(timezone.utc).isoformat(),
             "ranked": ranked, "memory_research_count": len(memory.history()),
             "knowledge_count": len(memory.recall()), "source_v2_state": str(v2_state)}
    cycle_id = hashlib.sha256(_encoded(cycle)).hexdigest()
    _immutable_json(state / "decisions" / f"{cycle_id}.json", cycle)
    today = datetime.now(timezone.utc).date().isoformat()
    completed_today = sum(datetime.fromtimestamp(event["at"], timezone.utc).date().isoformat() == today
                          for event in store.events() if event["action"] == "completed")
    if completed_today >= max_tasks_per_day:
        outcome = None
        status = "daily_budget_exhausted"
    else:
        def permission_gate(task):
            decision = manager.check({"name": task["name"], "payload": task["payload"]["candidate"].get("scope")})
            return True if decision.get("allowed") else decision.get("reason", "permission denied")
        handler = lambda kind, payload, checkpoint: _save_experiment(
            state, data_root, manager, memory, kind, payload, checkpoint)
        outcome = store.run_one({"validation_regime_diagnosis": handler,
                                 "validation_cost_sensitivity": handler}, permission_callback=permission_gate)
        status = "executed" if outcome and outcome["status"] == "completed" else "waiting_no_eligible_task"
    report = {"status": status, "control": _control(state), "run": outcome,
              "tasks": store.list_tasks(), "events": store.events(),
              "research": memory.history(), "knowledge": memory.recall(), "ranked": ranked,
              "decision_cycle_sha256": cycle_id}
    _atomic_json(state / "last_tick.json", report)
    return report


def serve(state: Path, data_root: Path = DEFAULT_DATA, *, interval_seconds: int = 300,
          max_ticks: int | None = None, v2_state: Path = DEFAULT_V2_STATE):
    if type(interval_seconds) is not int or interval_seconds < 1 or max_ticks is not None and max_ticks < 1:
        raise ValueError("invalid V3 scheduler interval or tick limit")
    ticks = 0
    while max_ticks is None or ticks < max_ticks:
        result = tick(state, data_root, v2_state=v2_state)
        ticks += 1
        if result["control"] == "stopped":
            return "stopped"
        if max_ticks is None or ticks < max_ticks:
            remaining = interval_seconds
            while remaining > 0:
                control = _control(Path(state))
                if control == "stopped":
                    return "stopped"
                if control == "paused":
                    time.sleep(1)
                    continue
                time.sleep(min(1, remaining))
                remaining -= min(1, remaining)
    return "budgeted_exit"


def main() -> None:
    parser = argparse.ArgumentParser(description="MarketLab autonomous research V3")
    parser.add_argument("action", choices=("run", "serve", "status", "pause", "resume", "stop"))
    parser.add_argument("--state", required=True, type=Path)
    parser.add_argument("--v2-state", type=Path, default=DEFAULT_V2_STATE)
    parser.add_argument("--data-root", type=Path, default=DEFAULT_DATA)
    parser.add_argument("--interval-seconds", type=int, default=300)
    parser.add_argument("--max-ticks", type=int)
    args = parser.parse_args()
    args.state = database_path(args.state / "queue.sqlite3").parent
    if args.action in {"run", "serve"}:
        result = (tick(args.state, args.data_root, v2_state=args.v2_state) if args.action == "run"
                  else serve(args.state, args.data_root, interval_seconds=args.interval_seconds,
                             max_ticks=args.max_ticks, v2_state=args.v2_state))
        if isinstance(result, dict):
            print(json.dumps({"status": result["status"], "task": result["run"],
                              "state": str(args.state)}, ensure_ascii=False))
        else:
            print(json.dumps({"status": result, "state": str(args.state)}))
    elif args.action == "status":
        print(json.dumps({"control": _control(args.state),
                          "tasks": Store(args.state / "queue.sqlite3").list_tasks()}, ensure_ascii=False))
    else:
        state = {"pause": "paused", "resume": "running", "stop": "stopped"}[args.action]
        _atomic_json(args.state / "control.json", {"state": state})
        print(json.dumps({"control": _control(args.state)}))


if __name__ == "__main__":
    main()
