"""Finite local supervisor for existing registered strategy-family research.

It does not authorize new market experiments, fetch external data or run trades.
"""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import time

from . import strategy_optimization_v4 as v4
from .storage import StorageManager, connect_database


def _control(db):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='supervisor_control'").fetchone():
        return False
    row = db.execute("SELECT paused FROM supervisor_control WHERE id=1").fetchone()
    return bool(row[0]) if row else False


def paused(storage):
    storage.verify()
    with closing(connect_database(storage.queue_path, mode="ro")) as db:
        return _control(db)


def set_paused(storage, value):
    if type(value) is not bool:
        raise ValueError("pause flag must be boolean")
    storage.verify()
    with closing(connect_database(storage.queue_path, mode="rw")) as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS supervisor_control (id INTEGER PRIMARY KEY CHECK(id=1), paused INTEGER NOT NULL CHECK(paused IN (0,1)))")
        db.execute("INSERT INTO supervisor_control(id,paused) VALUES(1,?) ON CONFLICT(id) DO UPDATE SET paused=excluded.paused", (int(value),))
        db.commit()
    return {"paused": value, "persistent": True}


def status(storage):
    storage.verify()
    with closing(connect_database(storage.queue_path, mode="ro")) as db:
        records = db.execute("SELECT name,status,execution_state FROM research_tasks").fetchall()
        effects = db.execute("SELECT t.name,e.state,COUNT(*) FROM execution_effects e JOIN research_tasks t ON t.id=e.task_id GROUP BY t.name,e.state").fetchall()
        held = _control(db)
    grouped = {}
    for name, raw, verified in records:
        state = verified or raw
        grouped.setdefault(name, Counter())[state] += 1
    return {"paused": held, "task_count": len(records),
            "tasks_by_type": {key: dict(value) for key, value in sorted(grouped.items())},
            "journaled_effects": [{"task": name, "state": state, "count": count} for name, state, count in effects],
            "new_market_budget_granted_by_supervisor": False,
            "supported_work": "existing offline family tasks and already queued, permission-checked historical bound optimization"}



def _run_queued_policy_batch(storage, remaining, data_root):
    """Only dispatch an *existing, ready*, historically bound batch.

    Never generate a new optimization grant or reset an exhausted hypothesis cycle.
    """
    from .research_orchestrator import Store
    from .policy_optimization import _configuration, optimize

    store = Store(storage.queue_path)
    bound = [task for task in store.list_tasks() if task["name"] == "policy_optimization_hypothesis"]
    if not bound or all(task["execution_state"] == "COMPLETED_VERIFIED" for task in bound):
        return 0, 0, None
    if any(task["execution_state"] not in ("READY", "COMPLETED_VERIFIED") for task in bound):
        return 0, 0, "BLOCKED_RECONCILIATION"
    pending = sum(task["execution_state"] == "READY" for task in bound)
    if pending > remaining:
        return 0, 0, "TASK_LIMIT"
    # A recorded approval is not sufficient without the current data and global grants.
    try:
        gates = _configuration(storage)[3]
    except (ValueError, OSError, RuntimeError):
        # A policy-specific defect must not prevent unrelated offline research.
        return 0, 0, "BLOCKED_POLICY_EVIDENCE"
    if not gates["allowed"]:
        return 0, 0, "BLOCKED_PERMISSION"
    try:
        result = optimize(data_root)
    except (ValueError, OSError, RuntimeError):
        # optimize() retains its own task/error records; never retry an uncertain effect.
        return 0, 0, "BLOCKED_POLICY_EXECUTION"
    if result.get("status") != "CYCLE_COMPLETE":
        return 0, 0, result.get("status", "BLOCKED_RECONCILIATION")
    refreshed = Store(storage.queue_path).list_tasks()
    completed = sum(task["name"] == "policy_optimization_hypothesis"
                    and task["execution_state"] == "COMPLETED_VERIFIED" for task in refreshed)
    old_complete = len(bound) - pending
    performed = completed - old_complete
    if performed < 0 or performed > pending:
        raise ValueError("policy optimization completion count is inconsistent")
    count = result.get("actual_new_backtests")
    if type(count) is not int or not 0 <= count <= 18 * performed:
        raise ValueError("policy optimization backtest receipt exceeds bound tasks")
    return performed, count, "CYCLE_COMPLETE"


def run(storage, *, max_tasks=8, max_minutes=60, data_root=v4.DEFAULT_DATA, clock=time.monotonic):
    """Run existing offline family handlers until a finite boundary or no work.

    Individual existing handlers own their leases, deadlines, and idempotency.
    The outer wall-clock bound is checked between handlers, not a process kill.
    """
    if type(max_tasks) is not int or not 1 <= max_tasks <= 100:
        raise ValueError("max_tasks must be an integer in 1..100")
    if type(max_minutes) not in (int, float) or not 0 < max_minutes <= 1440:
        raise ValueError("max_minutes must be in (0,1440]")
    if paused(storage):
        return {"status": "PAUSED", "executed_now": 0, "new_market_backtests": 0}
    from .family_research import run_family_research
    deadline = clock() + max_minutes * 60
    executed, history, stop, new_backtests = 0, [], "NO_ELIGIBLE_OFFLINE_TASK", 0
    if clock() < deadline:
        policy_tasks, new_backtests, policy_state = _run_queued_policy_batch(storage, max_tasks, data_root)
        executed += policy_tasks
        if policy_state is not None:
            history.append({"operation": "historically_bound_policy_optimization", "executed_now": policy_tasks,
                            "new_market_backtests": new_backtests, "state": policy_state})
    while executed < max_tasks:
        if paused(storage):
            stop = "PAUSED"
            break
        if clock() >= deadline:
            stop = "TIME_LIMIT"
            break
        outcome = run_family_research(storage=storage, data_root=data_root,
                                      max_tasks=min(8, max_tasks - executed))
        count = outcome.get("executed_now")
        if type(count) is not int or not 0 <= count <= min(8, max_tasks - executed):
            raise ValueError("offline director did not provide a valid executed_now receipt")
        if outcome.get("new_market_backtests") != 0:
            raise ValueError("offline director unexpectedly claims market backtests")
        history.append({"operation": outcome.get("operation"), "executed_now": count,
                        "next_executable_task": outcome.get("next_executable_task")})
        executed += count
        if count == 0:
            if hasattr(storage, "memory_path"):
                from .market_learning_engine import run as run_market_learning
                learning = run_market_learning(storage, data_root=data_root)
                learning_count = learning.get("executed_now")
                if type(learning_count) is not int or not 0 <= learning_count <= 1:
                    raise ValueError("Market Learning Engine did not provide a valid single-task receipt")
                history.append({"operation": learning["operation"], "executed_now": learning_count,
                                "next_executable_task": learning["next_executable_task"],
                                "independent_of_family_next_task": outcome.get("next_executable_task"),
                                "knowledge_id": (learning.get("result") or {}).get("knowledge_id")})
                executed += learning_count
                if learning_count:
                    if executed >= max_tasks:
                        stop = "TASK_LIMIT"
                        break
                    continue
            break
    else:
        stop = "TASK_LIMIT"
    if executed and stop == "NO_ELIGIBLE_OFFLINE_TASK" and history[-1].get("next_executable_task"):
        stop = "NO_FURTHER_PROGRESS"
    return {"status": stop, "executed_now": executed, "new_market_backtests": new_backtests,
            "cycles": history, "background_scheduler_deployed": False,
            "market_experiments": "only previously queued and currently authorized bound cells; new family batches require separate approval"}


def serve(storage, *, interval_seconds=300, max_minutes=60, max_tasks=8, data_root=v4.DEFAULT_DATA,
          clock=time.monotonic, sleep=time.sleep):
    """Foreground wake-up loop only; never installs an OS daemon."""
    if type(interval_seconds) is not int or not 1 <= interval_seconds <= 3600:
        raise ValueError("interval_seconds must be in 1..3600")
    if type(max_minutes) not in (int, float) or not 0 < max_minutes <= 1440:
        raise ValueError("max_minutes must be in (0,1440]")
    deadline = clock() + max_minutes * 60
    cycles, total, market = 0, 0, 0
    while clock() < deadline:
        remaining = (deadline - clock()) / 60
        if remaining <= 0:
            break
        receipt = run(storage, max_tasks=max_tasks, max_minutes=remaining, data_root=data_root, clock=clock)
        cycles += 1
        total += receipt["executed_now"]
        market += receipt["new_market_backtests"]
        if receipt["status"] == "PAUSED":
            break
        remaining_seconds = deadline - clock()
        if remaining_seconds <= 0:
            break
        sleep(min(interval_seconds, remaining_seconds))
    return {"status": "STOPPED", "wake_cycles": cycles, "executed_now": total,
            "new_market_backtests": market, "background_scheduler_deployed": False}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("status", "run", "serve", "pause", "resume"))
    parser.add_argument("--max-tasks", type=int, default=8)
    parser.add_argument("--max-minutes", type=float, default=60)
    parser.add_argument("--interval-seconds", type=int, default=300)
    parser.add_argument("--data-root", type=Path, default=v4.DEFAULT_DATA)
    args = parser.parse_args(argv)
    storage = StorageManager()
    try:
        if args.action == "status":
            output = status(storage)
        elif args.action == "pause":
            output = set_paused(storage, True)
        elif args.action == "resume":
            output = set_paused(storage, False)
        elif args.action == "run":
            output = run(storage, max_tasks=args.max_tasks, max_minutes=args.max_minutes, data_root=args.data_root)
        else:
            output = serve(storage, max_tasks=args.max_tasks, max_minutes=args.max_minutes,
                           interval_seconds=args.interval_seconds, data_root=args.data_root)
    except (ValueError, RuntimeError, OSError, sqlite3.Error) as exc:
        parser.exit(2, json.dumps({"status": "FAILED", "error": str(exc)}, ensure_ascii=False) + "\n")
    print(json.dumps(output, ensure_ascii=False, sort_keys=True))
    return output


if __name__ == "__main__":
    main()
