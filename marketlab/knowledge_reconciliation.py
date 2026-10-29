"""Append-only refresh of already completed issuer knowledge and synthetic acceptance."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path

from . import etf_wealth_learning as wealth
from . import wealth_knowledge_transfer as transfer
from .data_authorization import check_data_access, read_consent
from .research_memory import ResearchMemory
from .research_orchestrator import Store

TASKS = ("market_learning_wealth_evidence_reconciliation",
         "market_learning_wealth_transfer_reconciliation")
LEGACY = (wealth.TASK, wealth.FOLLOWUP, transfer.TASK)
CODE = ("knowledge_reconciliation.py", "etf_wealth_learning.py", "wealth_knowledge_transfer.py",
        "corporate_actions.py", "action_evidence.py", "data_authorization.py", "local_etf_research.py",
        "backtest.py", "reports.py", "optimization_evaluation.py", "position_execution.py")


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     allow_nan=False, separators=(",", ":")).encode()).hexdigest()


def _authorize(repo):
    _, consent = read_consent(repo / wealth.CONSENT)
    if "derived_historical_use" not in consent["permitted_purposes"]:
        raise ValueError("derived historical use is not permitted")
    for symbol, start, end in (("sh.510300", "2023-01-13", "2023-01-16"),
                               ("sh.510500", "2024-05-16", "2024-05-17")):
        check_data_access(consent, "baostock", symbol, start, end)


def _snapshot(tasks, data_root, repo):
    _authorize(repo)
    paths = {repo / "marketlab" / name for name in CODE}
    paths.update(repo / name for name in (wealth.CONSENT, wealth.INDEX, wealth.LEDGER,
                 wealth.QUALITY, "runs/synthetic_settlement_20261021/SETTLEMENT_DEMO.json"))
    for event in json.loads((repo / wealth.INDEX).read_bytes())["events"]:
        for key in ("issuer_notice", "result_issuer_notice"):
            if event.get(key):
                notice = repo / event[key]
                paths.update((notice, notice.parent / "announcement.pdf", notice.parent / "announcement.txt"))

    def artifacts(value):
        if isinstance(value, dict):
            for item in value.get("artifacts", []):
                path = Path(item["path"])
                paths.add(path if path.is_absolute() else repo / path)
            for item in value.values():
                artifacts(item)
        elif isinstance(value, list):
            for item in value:
                artifacts(item)

    for task in tasks:
        artifacts(task["result"])
    # Include absent optional inputs: their later appearance must also create a new version.
    for kind in ("raw", "qfq", "hfq"):
        for code in ("510300", "510500"):
            paths.add(data_root / "daily" / kind / (code + ".csv"))
    current = []
    for path in sorted(paths, key=str):
        resolved = path.resolve()
        if path.is_symlink() or not any(resolved.is_relative_to(root) for root in (repo, data_root)):
            raise ValueError("reconciliation artifact escapes authorized local roots")
        optional = path.parent.name in {"qfq", "hfq"} and path.is_relative_to(data_root / "daily")
        if not path.is_file() and not optional:
            raise ValueError("reconciliation artifact missing: " + str(path))
        current.append({"path": str(resolved), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()
                        if path.is_file() else None})
    return {"artifacts": current, "legacy_receipts": [
        {"task_id": t["id"], "name": t["name"], "result_sha256": _digest(t["result"])} for t in tasks],
        "data_root": str(data_root)}


def _legacy(tasks, ids=None):
    selected = []
    for name in LEGACY:
        matches = [t for t in tasks if t["name"] == name and t["execution_state"] == "COMPLETED_VERIFIED"
                   and (ids is None or t["id"] in ids)]
        if len(matches) != 1:
            return None
        selected.append(matches[0])
    return selected


def schedule(store, storage, data_root, repo):
    parents = _legacy(store.list_tasks())
    if parents is None:
        return
    repo, data_root = Path(repo).resolve(), Path(data_root).resolve()
    source = _snapshot(parents, data_root, repo)
    version = _digest(source)
    evidence = None
    for name in TASKS:
        contract = {
            "original_goal": "Refresh immutable issuer knowledge using current local evidence and code",
            "required_operations": [name], "allowed_tools": ["handler:" + name, "sqlite"],
            "paths": {"read": [str(repo), str(data_root), str(storage.root)], "write": [str(storage.root)]},
            "authorization": {"basis": "Existing scoped local issuer research and synthetic acceptance only"},
            "expected_outputs": [{"kind": "task_result"}],
            "assertions": [{"field": "network_calls", "equals": 0},
                           {"field": "new_market_backtests", "equals": 0},
                           {"field": "a6_review", "equals": "REVIEW_PENDING"},
                           {"field": "memory_persisted", "equals": True}],
            "resource_budget": {"max_operations": 1, "max_seconds": 60}, "retry_safe": True,
            "completion_condition": "Recomputed versioned knowledge persisted after input revalidation",
            "stop_conditions": ["source_drift", "permission_missing", "acceptance_failure"]}
        payload = {"version": version, "source": source, "data_root": str(data_root),
                   "legacy_task_ids": [t["id"] for t in parents]}
        if evidence:
            payload["evidence_task_id"] = evidence["id"]
        task = store.create(name, payload, key="market-learning:" + name + ":" + version,
                            depends_on=[evidence["id"]] if evidence else payload["legacy_task_ids"],
                            max_attempts=1, contract=contract, retry_safe=True)
        if evidence is None:
            evidence = task


def run_task(task, storage, repo):
    if task["name"] not in TASKS:
        raise ValueError("unknown reconciliation task")
    repo = Path(repo).resolve()
    payload = task["payload"]
    data_root, version = Path(payload["data_root"]).resolve(), payload["version"]

    def validate():
        parents = _legacy(Store(storage.queue_path).list_tasks(), payload["legacy_task_ids"])
        if parents is None:
            raise ValueError("verified legacy receipts required")
        current = _snapshot(parents, data_root, repo)
        if current != payload["source"] or _digest(current) != version:
            raise ValueError("reconciliation source drift; schedule a new version")

    validate()
    if task["name"] == TASKS[0]:
        mechanism = wealth.build_mechanism_record(repo, data_root)
        cash = wealth.build_cash_availability_record(repo, mechanism)
        records = [mechanism, cash]
        for record in records:
            record["knowledge_id"] += ":" + version
            record["source"]["reconciliation"] = deepcopy(payload["source"])
        cash["parent_knowledge_id"] = mechanism["knowledge_id"]
        cash["source"]["parent_knowledge"] = [mechanism["knowledge_id"]]
        record = {"knowledge_id": "etf-wealth-evidence-reconciliation:" + version,
                  "status": "DETERMINISTIC_VERIFIED", "source": deepcopy(payload["source"]),
                  "claim": "Recomputed wealth mechanisms and cash availability from current local evidence",
                  "records": records, "market_data_read": True}
    else:
        parent = next((t for t in Store(storage.queue_path).list_tasks()
                       if t["id"] == payload["evidence_task_id"]
                       and t["name"] == TASKS[0] and t["execution_state"] == "COMPLETED_VERIFIED"
                       and t["payload"]["version"] == version), None)
        if parent is None:
            raise ValueError("verified reconciled wealth evidence required")
        records = parent["result"]["records"]
        ids = [key + ":" + version for key in transfer.PARENTS]
        if [r["knowledge_id"] for r in records] != ids:
            raise ValueError("reconciled parent knowledge IDs mismatch")
        # The original builder validates legacy IDs; aliases exist only in this isolated copy.
        aliases = deepcopy(records)
        for alias, old_id in zip(aliases, transfer.PARENTS):
            alias["knowledge_id"] = old_id
        record = transfer.build_record(repo, aliases)
        record["knowledge_id"] += ":" + version
        record["source"]["parent_knowledge"] = ids
        record["source"]["reconciliation"] = deepcopy(payload["source"])
        records = [record]
    validate()
    memory = ResearchMemory(storage.memory_path)
    inserted = [memory.remember("theory", item["knowledge_id"], item) for item in records]
    return {**record, "network_calls": 0, "new_market_backtests": 0, "a6_review": "REVIEW_PENDING",
            "memory_persisted": True, "memory_inserted": any(inserted),
            "execution": {"operations": [task["name"]]}}
