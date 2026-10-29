"""Bounded research daemon and one-tick CLI; V1 queue, permission and memory remain intact."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import time

from .autonomous_research import _artifact
from .data_authorization import read_consent
from .research_design import design
from .research_director_v2 import ResearchDirectorV2
from .research_experiments_v2 import run_frozen_diagnostic
from .research_learning_agent import learn
from .research_memory import ResearchMemory
from .research_orchestrator import Store
from .research_permissions import PermissionManager, ROOT
from .storage import database_path

DEFAULT_V1 = ROOT / "runs/autonomous_research_v1_verified_20261024/memory.sqlite3"
DEFAULT_GRANT = ROOT / "config/research_authorization.autonomous_v2.json"
DOIS = ("10.1111/0022-1082.00163", "10.1111/0022-1082.00265")


def _json_atomic(path: Path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def _control(state):
    path = database_path(Path(state) / "queue.sqlite3").parent / "control.json"
    if not path.exists():
        return "running"
    value = json.loads(path.read_text())
    if value.get("state") not in {"running", "paused", "stopped"}:
        raise ValueError("invalid service control state")
    return value["state"]


def _bootstrap(memory: ResearchMemory, v1_state: Path):
    v1_state = database_path(v1_state)
    if not v1_state.is_file():
        raise ValueError("verified V1 research memory is required")
    for old in ResearchMemory(v1_state).history():
        memory.save(old["task_id"], old["kind"], {k: v for k, v in old.items()
                                                  if k not in ("task_id", "created_at")})


def _learn_once(memory, state, *, fetcher=None, knowledge_paths=("docs/BAOSTOCK_ETF_DATA_AUDIT.md",)):
    state_path = state / "learning_attempt.json"
    prior = json.loads(state_path.read_text()) if state_path.exists() else {"attempts": 0, "sources": {}}
    source_hashes = {}
    for item in knowledge_paths:
        path = Path(item)
        path = path if path.is_absolute() else ROOT / path
        resolved = path.resolve(strict=True)
        if not resolved.is_relative_to(ROOT.resolve()) or resolved.suffix.lower() not in (".md", ".txt"):
            raise ValueError("knowledge inputs must be explicit local project markdown/text")
        source_hashes[str(resolved)] = hashlib.sha256(resolved.read_bytes()).hexdigest()
    if (prior.get("sources") == source_hashes
            and (prior.get("network_status") in {"ok", "partial", "not_requested"}
                 or prior.get("attempts", 0) >= 3)):
        return
    grant = json.loads(DEFAULT_GRANT.read_text())
    if grant.get("status") != "granted" or grant.get("public_literature_lookup") is not True:
        learning = {"evidence": [], "errors": [{"error": "public literature lookup not authorized"}],
                    "network_status": "unavailable"}
    else:
        learning = learn(knowledge_paths, dois=DOIS, timeout=7, fetcher=fetcher)
    result = {**learning, "attempts": prior.get("attempts", 0) + 1, "sources": source_hashes}
    for item in result["evidence"]:
        signature = hashlib.sha256((item["source_url"] + item["sha256"]).encode()).hexdigest()
        memory.remember("theory", signature, {**item, "source": item["source_url"],
                        "status": item["marketlab_evidence_status"],
                        "method": item["method"], "claim": item["claim"]})
    _json_atomic(state_path, result)


def _provenance(plan, result, plan_hash):
    return {"inputs": {symbol: {"raw_sha256": digest,
                                "test_status": "excluded_due_unresolved_adjustment" if symbol == "sh.510500" else "eligible"}
                       for symbol, digest in plan["data_availability"]["raw_sha256"].items()},
            "engine_sha256": hashlib.sha256(Path(__file__).with_name("backtest.py").read_bytes()).hexdigest(),
            "plan_sha256": plan_hash, "data_fingerprints": result["data_fingerprints"]}


def _execute_task(state, data_root, manager, memory, kind, payload, checkpoint):
    if kind != "volatility_regime_diagnostic":
        raise ValueError("no research handler for task")
    directory = state.resolve()
    path = (state / "plans" / (payload["research_direction"] + ".json")).resolve()
    if not path.is_relative_to(directory) or not path.is_file():
        raise ValueError("missing frozen plan")
    plan_bytes = path.read_bytes()
    plan_hash = hashlib.sha256(plan_bytes).hexdigest()
    if plan_hash != payload["plan_sha256"]:
        raise ValueError("frozen plan changed after submission")
    plan = json.loads(plan_bytes)
    permission = manager.check({"name": kind, "payload": payload})
    if not permission["allowed"] or permission != plan["permission"]:
        raise ValueError("task grant changed after plan freeze")
    started = time.monotonic()
    raw = run_frozen_diagnostic(plan, data_root)
    if time.monotonic() - started > plan["resource_budget"]["max_seconds"]:
        raise ValueError("research exceeded frozen wall-time budget")
    output = state / "experiments" / payload["research_direction"]
    raw_hash = _artifact(output / "raw_result.json", raw)
    from .research_critic import evaluate_research  # The critic imports no director or experiment code.
    _, consent = read_consent(manager.consent_path)
    critique = evaluate_research(plan, raw, _provenance(plan, raw, plan_hash), consent, memory.history())
    critique_hash = _artifact(output / "critic.json", critique)
    failed = critique["status"] == "reject" or not raw["evaluation"]["fixed_hypothesis_supported_descriptively"]
    record = {"data_version": "frozen-baostock-two-etf-20261024", "source": plan["data_availability"]["source"],
              "hypothesis": plan["hypothesis"], "design": plan, "parameters": plan["variables"],
              "result": raw, "independent_evaluation": critique,
              "failure_reason": ("Hypothesis inconclusive/falsified or critic rejected claim; raw result retained."
                                 if failed else None),
              "recommendations": (["obtain_independent_future_window", "resolve_dividends_and_adjustments"]
                                  if failed else ["replicate_in_untouched_window"]),
              "code_fingerprints": raw["code_fingerprints"], "data_fingerprints": raw["data_fingerprints"],
              "permission": permission, "research_direction": payload["research_direction"],
              "evidence_sources": plan["hypothesis"]["evidence_sources"],
              "market_regime": "historical 2023 high/low pre-breakout volatility", "plan_sha256": plan_hash,
              "raw_result_sha256": raw_hash, "critic_sha256": critique_hash,
              "tool_calls": ["PermissionManager.check", "load_etfs", "run_frozen_diagnostic",
                             "ResearchCritic.evaluate_research", "ResearchMemory.save"]}
    memory.save(payload["research_direction"], kind, record)
    memory.remember("experience", payload["research_direction"], {
        "source": str(output / "raw_result.json"), "claim": plan["hypothesis"]["statement"],
        "status": "failed_or_inconclusive" if failed else "qualified_descriptive",
        "reason": record["failure_reason"], "critic_status": critique["status"],
        "evidence_sources": record["evidence_sources"]})
    memory.remember("strategy", payload["research_direction"], {
        "source": str(output / "critic.json"), "claim": "Breakout regime-specific follow-through is not a verified tradable edge.",
        "status": "diagnostic_only", "regime": record["market_regime"],
        "risk_contract": critique["a7_risk"], "evaluation_contract": critique["a8_attribution"]})
    return {"plan": str(path), "raw_result": str(output / "raw_result.json"),
            "critic": str(output / "critic.json"), "research_id": payload["research_direction"],
            "raw_sha256": raw_hash, "critic_sha256": critique_hash,
            "conclusion": "failed_or_inconclusive" if failed else "qualified_descriptive"}, {"plan_sha256": plan_hash, "raw_sha256": raw_hash}


def tick(state: Path, data_root: Path, *, v1_state: Path = DEFAULT_V1,
         max_tasks_per_day=2, fetcher=None,
         knowledge_paths=("docs/BAOSTOCK_ETF_DATA_AUDIT.md", "docs/AUTONOMOUS_RESEARCH_V1.md",
                          "docs/V2_LITERATURE_EVIDENCE.md")): 
    state = database_path(Path(state) / "queue.sqlite3").parent
    state.mkdir(parents=True, exist_ok=True)
    store, memory = Store(state / "queue.sqlite3"), ResearchMemory(state / "memory.sqlite3")
    manager = PermissionManager(DEFAULT_GRANT)
    _bootstrap(memory, Path(v1_state))
    control = _control(state)
    if control != "running":
        return {"status": control, "control": control, "tasks": store.list_tasks(), "run": None}
    _learn_once(memory, state, fetcher=fetcher, knowledge_paths=knowledge_paths)
    director = ResearchDirectorV2()
    ranked = director.rank(memory.history(), memory.recall(), manager)
    _json_atomic(state / "decisions.json", ranked)
    for item in ranked:
        if item["kind"] == "510500_test_quality_release":
            store.create(item["kind"], {**item["scope"], "research_direction": item["id"]},
                         key=item["id"], priority=100, max_attempts=1)
    selected = next((item for item in ranked if item["eligible"]), None)
    if selected and not any(row["idempotency_key"] == selected["id"] for row in store.list_tasks()):
        plan = design(selected, manager, data_root)
        plan_path = state / "plans" / (selected["id"] + ".json")
        plan_hash = _artifact(plan_path, plan)
        store.create(selected["kind"], {**selected["scope"], "research_direction": selected["id"],
                                        "plan_sha256": plan_hash}, key=selected["id"], priority=50,
                     max_attempts=2)
    today = datetime.now(timezone.utc).date().isoformat()
    done_today = sum(datetime.fromtimestamp(event["at"], timezone.utc).date().isoformat() == today
                     for event in store.events() if event["action"] == "completed")
    if done_today >= max_tasks_per_day:
        response = {"status": "daily_budget_exhausted", "run": None}
    else:
        def gate(task):
            decision = manager.check(task)
            return True if decision["allowed"] else decision["reason"]
        outcome = store.run_one({"volatility_regime_diagnostic":
                                 lambda kind, payload, checkpoint: _execute_task(state, data_root, manager, memory, kind, payload, checkpoint)},
                                permission_callback=gate)
        response = {"status": "executed" if outcome else "waiting_no_eligible_task", "run": outcome}
    report = {**response, "control": _control(state), "tasks": store.list_tasks(),
              "events": store.events(), "knowledge": memory.recall(),
              "research": memory.history(), "director_ranked": ranked,
              "next": director.choose(memory.history(), memory.recall(), manager)}
    _json_atomic(state / "last_tick.json", report)
    return report


def serve(state, data_root, *, interval_seconds=300, max_ticks=None, v1_state=DEFAULT_V1,
          knowledge_paths=("docs/BAOSTOCK_ETF_DATA_AUDIT.md", "docs/AUTONOMOUS_RESEARCH_V1.md",
                           "docs/V2_LITERATURE_EVIDENCE.md")): 
    if interval_seconds < 1 or max_ticks is not None and max_ticks < 1:
        raise ValueError("invalid research service interval or tick budget")
    ticks = 0
    while max_ticks is None or ticks < max_ticks:
        result = tick(state, data_root, v1_state=v1_state, knowledge_paths=knowledge_paths)
        ticks += 1
        if result["control"] == "stopped":
            return "stopped"
        if max_ticks is None or ticks < max_ticks:
            remaining = interval_seconds
            while remaining > 0:
                state_now = _control(Path(state))
                if state_now == "stopped":
                    return "stopped"
                time.sleep(min(1, remaining))
                remaining -= min(1, remaining)
                while state_now == "paused":
                    time.sleep(1)
                    state_now = _control(Path(state))
                    if state_now == "stopped":
                        return "stopped"
    return "budgeted_exit"


def main():
    parser = argparse.ArgumentParser(description="MarketLab bounded offline autonomous research V2")
    parser.add_argument("action", choices=("run", "serve", "status", "pause", "resume", "stop"))
    parser.add_argument("--state", required=True, type=Path)
    parser.add_argument("--data-root", type=Path)
    parser.add_argument("--v1-memory", type=Path, default=DEFAULT_V1)
    parser.add_argument("--interval-seconds", type=int, default=300)
    parser.add_argument("--max-ticks", type=int)
    parser.add_argument("--knowledge-path", action="append", dest="knowledge_paths",
                        help="Workspace markdown/text evidence; add the flag repeatedly to watch new inputs")
    args = parser.parse_args()
    args.state = database_path(args.state / "queue.sqlite3").parent
    knowledge_paths = args.knowledge_paths or ("docs/BAOSTOCK_ETF_DATA_AUDIT.md", "docs/V2_LITERATURE_EVIDENCE.md")
    if args.action in {"run", "serve"}:
        if args.data_root is None:
            parser.error("run/serve requires --data-root")
        result = (tick(args.state, args.data_root, v1_state=args.v1_memory, knowledge_paths=knowledge_paths)
                  if args.action == "run"
                  else serve(args.state, args.data_root, interval_seconds=args.interval_seconds,
                             max_ticks=args.max_ticks, v1_state=args.v1_memory,
                             knowledge_paths=knowledge_paths))
        if isinstance(result, dict):
            print(json.dumps({"status": result["status"], "task": result["run"],
                              "state": str(args.state)}, ensure_ascii=False))
        else:
            print(json.dumps({"status": result, "state": str(args.state)}))
    elif args.action == "status":
        print(json.dumps({"control": _control(args.state),
                          "tasks": Store(args.state / "queue.sqlite3").list_tasks()}, ensure_ascii=False))
    else:
        _json_atomic(args.state / "control.json", {"state": {"pause": "paused", "resume": "running",
                                                              "stop": "stopped"}[args.action]})
        print(json.dumps({"control": _control(args.state)}))


if __name__ == "__main__":
    main()
