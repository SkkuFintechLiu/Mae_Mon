"""CLI for a continuous, strictly local, permission-gated ETF research cycle."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path

from .research_memory import ResearchMemory
from .research_orchestrator import Store
from .research_permissions import PermissionManager
from .research_tasks import validation_cost_sensitivity, validation_regime_diagnosis
from .storage import database_path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PRIOR = ROOT / "runs/baostock_etf_research_20261024_grid/result.json"
OFFICIAL = ROOT / "docs/510500_CORPORATE_ACTION_REVIEW.md"
SCOPE = {"symbols": ["sh.510300", "sh.510500"], "start": "2023-01-01", "end": "2023-12-31"}


class ResearchDirector:
    """Choose from prior records without ever using the revealed test as a new selector."""
    @staticmethod
    def next_kind(history):
        kinds = {item["kind"] for item in history}
        if "validation_regime_diagnosis" not in kinds:
            return "validation_regime_diagnosis"
        prior = next(item for item in history if item["kind"] == "validation_regime_diagnosis")
        if ("validation_cost_sensitivity" in prior["recommendations"]
                and "validation_cost_sensitivity" not in kinds):
            return "validation_cost_sensitivity"
        return None


def _official_memory(memory):
    if not OFFICIAL.is_file():
        return
    digest = hashlib.sha256(OFFICIAL.read_bytes()).hexdigest()
    prior = next((item for item in memory.history() if item["task_id"] == "official-510500-review-v1"), None)
    if prior:
        if prior["data_fingerprints"]["review_sha256"] != digest:
            raise ValueError("official evidence changed after it was archived; create a new review version")
        return
    memory.save("official-510500-review-v1", "official_event_review", {
        "data_version": "2024-05-17-official-announcement-reviewed-20261024",
        "source": ["https://www.nffund.com/main/files/2024/05/09/446881768060.pdf",
                   "https://www.sse.com.cn/assortment/options/disclo/update/c/c_20240510_10754204.shtml"],
        "hypothesis": "Raw reference-price discontinuity on 510500 2024-05-17 reflects cash distribution.",
        "design": "Official issuer event and exchange corroboration; raw/qfq/hfq cross-check, no data correction.",
        "parameters": {"symbol": "sh.510500", "event_date": "2024-05-17"},
        "result": {"cash_per_unit_cny": 0.087, "raw_preclose_reconciles": True,
                   "adjusted_series_reconciles": False, "test_status": "blocked"},
        "independent_evaluation": {"type": "human-reviewed official source + independent exchange notice",
                                    "scope": "cash ex-date only; not BaoStock adjustment algorithm"},
        "failure_reason": "qfq/hfq discontinuities remain unexplained; no shares-ledger cross-check.",
        "recommendations": ["obtain_verified_adjustment_method", "retain_510500_test_block"],
        "permission": {"official_document_lookup": True, "market_data_collection": False},
        "code_fingerprints": {"importer_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest()},
        "data_fingerprints": {"review_sha256": digest,
                              "raw_510500_sha256": "41d27d0e52fbe251ac060491a889a594954750f0dfe81def23a467fcfbd22458"}})


def _artifact(path: Path, record: dict) -> str:
    body = (json.dumps(record, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n").encode()
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        if path.read_bytes() != body:
            raise ValueError("existing research artifact differs; no overwrite")
    else:
        temp = path.with_name(path.name + f".{os.getpid()}.tmp")
        try:
            with temp.open("xb") as stream:
                stream.write(body)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp, path)
        finally:
            if temp.exists():
                temp.unlink()
    return hashlib.sha256(body).hexdigest()


def execute(state: Path, data_root: Path, prior: Path, *, max_tasks: int = 10):
    state = database_path(Path(state) / "queue.sqlite3").parent
    state.mkdir(parents=True, exist_ok=True)
    store = Store(state / "queue.sqlite3")
    memory = ResearchMemory(state / "memory.sqlite3")
    manager = PermissionManager()
    _official_memory(memory)
    # A blocked quality-release request cannot prevent the independent 2023 studies.
    store.create("510500_test_quality_release", {"symbol": "sh.510500", "start": "2024-01-01", "end": "2025-12-31"},
                 key="quality-release-v1", priority=100, max_attempts=1)
    first = store.create("validation_regime_diagnosis", {**SCOPE, "research_id": "validation-regime-v1"},
                         key="validation-regime-v1", priority=50, max_attempts=2)
    outcomes = []
    for _ in range(max_tasks):
        selected = ResearchDirector.next_kind(memory.history())
        if selected == "validation_cost_sensitivity" and store.get(first["id"])["status"] == "completed":
            store.create(selected, {**SCOPE, "research_id": "validation-cost-v1"},
                         depends_on=[first["id"]], key="validation-cost-v1", priority=40, max_attempts=2)
        def permission(task):
            verdict = manager.check(task)
            return True if verdict["allowed"] else verdict["reason"]

        def handler(kind, payload, checkpoint):
            research_id = payload["research_id"]
            verdict = manager.check({"name": kind, "payload": payload})
            if not verdict["allowed"]:
                raise ValueError("authorization changed after task claim")
            predecessors = ([item["task_id"] for item in memory.history()
                             if item["kind"] == "validation_regime_diagnosis"]
                            if kind == "validation_cost_sensitivity" else [])
            research = (validation_regime_diagnosis if kind == "validation_regime_diagnosis"
                        else validation_cost_sensitivity)(data_root, prior, verdict, predecessors)
            memory.save(research_id, kind, research)
            target = state / "artifacts" / (research_id + ".json")
            digest = _artifact(target, research)
            return {"artifact": str(target), "sha256": digest, "research_id": research_id,
                    "prior_research_ids": predecessors, "permission_reason": verdict["reason"]}, {"artifact_sha256": digest}

        outcome = store.run_one({"validation_regime_diagnosis": handler,
                                 "validation_cost_sensitivity": handler}, permission_callback=permission)
        if outcome is None:
            break
        outcomes.append(outcome)
        # On retryable errors, continue other ready work; the bounded attempt cap prevents loops.
    snapshot = {"tasks": store.list_tasks(), "events": store.events(), "research": memory.history(),
                "execution": outcomes, "director_next": ResearchDirector.next_kind(memory.history())}
    latest = state / "last_run.json"
    temporary = latest.with_name(f"last_run.{os.getpid()}.tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        json.dump(snapshot, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, latest)
    return snapshot


def main():
    parser = argparse.ArgumentParser(description="Permission-gated local ETF autonomous research V1")
    parser.add_argument("action", choices=("run", "status", "enqueue", "pause", "resume", "unblock"))
    parser.add_argument("--state", required=True, type=Path, help="Persistent state directory; reuse to recover")
    parser.add_argument("--data-root", type=Path, help="Existing local BaoStock data directory; required for run")
    parser.add_argument("--prior-result", type=Path, default=DEFAULT_PRIOR)
    parser.add_argument("--task-id")
    parser.add_argument("--kind")
    parser.add_argument("--start", default="2023-01-01")
    parser.add_argument("--end", default="2023-12-31")
    args = parser.parse_args()
    args.state = database_path(args.state / "queue.sqlite3").parent
    if args.action == "run":
        if args.data_root is None:
            parser.error("run requires --data-root")
        result = execute(args.state, args.data_root, args.prior_result)
        print(json.dumps({"statuses": {t["name"]: t["status"] for t in result["tasks"]},
                          "completed_this_call": [x["kind"] for x in result["execution"] if x["status"] == "completed"],
                          "state": str(args.state)}, ensure_ascii=False))
        return
    store = Store(args.state / "queue.sqlite3")
    if args.action == "status":
        print(json.dumps({"tasks": store.list_tasks(), "events": store.events()}, ensure_ascii=False, indent=2))
    elif args.action == "enqueue":
        if not args.kind:
            parser.error("enqueue requires --kind")
        task = store.create(args.kind, {"symbols": SCOPE["symbols"], "start": args.start, "end": args.end})
        print(json.dumps({"id": task["id"], "status": task["status"]}))
    else:
        if not args.task_id:
            parser.error(f"{args.action} requires --task-id")
        if args.action == "pause":
            task = store.get(args.task_id)
            if not task or task["status"] != "running":
                parser.error("pause requires a running task")
            store.pause(args.task_id, task["worker"], task["token"], {"operator_pause": True})
        elif args.action == "resume":
            store.resume(args.task_id)
        else:
            store.unblock(args.task_id)
        print(json.dumps({"id": args.task_id, "status": store.get(args.task_id)["status"]}))


if __name__ == "__main__":
    main()
