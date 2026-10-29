"""Versioned queue adapter for the fixed, read-only descriptive sensitivity study."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from . import price_formation_learning as learning
from . import price_formation_sensitivity as sensitivity
from .action_evidence import verify_event_evidence
from .execution_contract import digest
from .research_memory import ResearchMemory
from .research_orchestrator import Store

TASK = "market_learning_price_formation_sensitivity"
REPORT = "docs/PRICE_FORMATION_SENSITIVITY_20261026.json"


def evidence_sources(repo):
    """Validate archived dates and issuer assertions, without claiming independent coverage."""
    repo = Path(repo).resolve()
    sources = {}

    def read(relative, expected=None):
        path = (repo / relative).resolve()
        if not path.is_relative_to(repo):
            raise ValueError("sensitivity evidence escapes project")
        raw = path.read_bytes()
        sha = hashlib.sha256(raw).hexdigest()
        if expected is not None and sha != expected:
            raise ValueError("sensitivity archive hash mismatch")
        sources[str(path)] = {"path": str(path), "sha256": sha}
        return raw

    for relative in ("marketlab/price_sensitivity_research.py", "marketlab/price_formation_sensitivity.py",
                     "marketlab/price_formation_learning.py", "marketlab/action_evidence.py",
                     "marketlab/data_authorization.py", "marketlab/local_etf_research.py",
                     learning.CONSENT, REPORT):
        read(relative)
    index = json.loads(read(sensitivity.DEFAULT_EVENTS))
    for event in index["events"]:
        if (event.get("symbol") in {"sh" + code for code in learning.SYMBOLS}
                and event.get("kind") == "cash_distribution"
                and sensitivity._in_window(event.get("ex_date"))):
            verify_event_evidence(event, root=repo)
            manifest = Path(event["issuer_notice"])
            read(manifest)
            read(manifest.parent / "announcement.pdf", event["original_sha256"])
            meta = json.loads((repo / manifest).read_bytes())
            read(manifest.parent / "announcement.txt", meta.get("text_sha256", meta.get("extracted_text_sha256")))
    assertions = []
    for item in index.get("negative_evidence", []):
        if item.get("symbol") != "sh510500" or item.get("finding") != "no_cash_distribution":
            continue
        if (item.get("is_event") is not False or item.get("source_grade") != "manager_annual_report_single_source"
                or item.get("window") != {"start": "2019-01-02", "end": "2021-12-31"}):
            raise ValueError("unexpected negative-evidence scope")
        years = set()
        for document in item["documents"]:
            manifest = json.loads(read(document["archive_manifest"], document["manifest_sha256"]))
            raw = read(document["original_file"], document["original_sha256"])
            if (manifest.get("source_url") != document["source_url"]
                    or (manifest.get("pdf_sha256") or manifest.get("docx_sha256") or manifest.get("original_sha256")) != document["original_sha256"]
                    or manifest.get("text_sha256") != document["text_sha256"]
                    or manifest.get("symbol") != item["symbol"]
                    or manifest.get("fiscal_year") != document["fiscal_year"]
                    or not (raw.startswith(b"%PDF") or raw.startswith(b"PK"))):
                raise ValueError("negative-evidence original/manifest mismatch")
            text = read(Path(document["original_file"]).parent / "announcement.txt", document["text_sha256"]).decode("utf-8")
            quotes = [c["verbatim"] for c in document["citations"] if c.get("section") == "3.3"]
            if not quotes or any("".join(quote.split()) not in "".join(text.split()) for quote in quotes):
                raise ValueError("negative-evidence annual report assertion missing")
            if "mirror" not in document["role"].lower():
                years.add(document["fiscal_year"])
        if years != {"2019", "2020", "2021"}:
            raise ValueError("negative-evidence annual coverage incomplete")
        assertions.append({"symbol": item["symbol"], "window": item["window"],
                           "status": "VERIFIED_ARCHIVED_MANAGER_ASSERTION_NOT_INDEPENDENT_ABSENCE",
                           "finding": item["finding"], "limitations": item["limits"]})
    return list(sources.values()), assertions


def schedule(store, storage, data_root, repo):
    parents = [task for task in store.list_tasks() if task["name"] in learning.TASKS
               and task["execution_state"] == "COMPLETED_VERIFIED"]
    if {task["name"] for task in parents} != set(learning.TASKS):
        return
    # Keep incomplete-data queues independent; this adapter requires all eight original baselines.
    if any(set((task.get("result") or {}).get("results", {})) != {"sh." + c for c in learning.SYMBOLS}
           or any(result.get("coverage", {}).get("missing_fields")
                  for result in (task.get("result") or {}).get("results", {}).values()) for task in parents):
        return
    sources, _ = evidence_sources(repo)
    version = digest({"sources": sources, "data_root": str(Path(data_root).resolve()),
                      "frozen_prices": learning.EXPECTED_SHA256,
                      "parents": {task["id"]: digest(task["result"]) for task in parents}})
    payload = {"knowledge_id": TASK + ":" + version, "version": version,
               "data_root": str(Path(data_root).resolve()), "sources": sources}
    contract = {"original_goal": "Recompute and reconcile the fixed A-D sensitivity study with archived evidence",
                "required_operations": [TASK], "allowed_tools": ["handler:" + TASK, "sqlite"],
                "paths": {"read": [str(Path(repo).resolve()), payload["data_root"]], "write": [str(storage.root)]},
                "authorization": {"basis": "User requested local sensitivity integration; current BaoStock consent checked before prices"},
                "expected_outputs": [{"kind": "task_result"}],
                "assertions": [{"field": "network_calls", "equals": 0},
                               {"field": "new_market_backtests", "equals": 0},
                               {"field": "baseline_reconciled", "equals": True},
                               {"field": "archived_report_reconciled", "equals": True},
                               {"field": "memory_persisted", "equals": True},
                               {"field": "a6_review", "equals": "REVIEW_PENDING"}],
                "resource_budget": {"max_operations": 1, "max_seconds": 120}, "retry_safe": True,
                "completion_condition": "Actual descriptive recomputation matches original baselines and enters versioned Memory",
                "stop_conditions": ["source_drift", "permission_missing", "baseline_mismatch"]}
    return store.create(TASK, payload, key=payload["knowledge_id"], depends_on=sorted(task["id"] for task in parents),
                        max_attempts=1, contract=contract, retry_safe=True)


def run_task(task, storage, repo):
    payload = task["payload"]
    sources, assertions = evidence_sources(repo)
    if sources != payload["sources"]:
        raise ValueError("sensitivity sources changed after scheduling")
    store = Store(storage.queue_path)
    parents = [store.get(identity) for identity in task["depends_on"]]
    version = digest({"sources": sources, "data_root": str(Path(payload["data_root"]).resolve()),
                      "frozen_prices": learning.EXPECTED_SHA256,
                      "parents": {parent["id"]: digest(parent["result"]) for parent in parents}})
    if version != payload["version"]:
        raise ValueError("sensitivity version does not match its parents and sources")
    report = sensitivity.build_sensitivity(repo, Path(payload["data_root"]))
    archived = json.loads((Path(repo) / REPORT).read_bytes())
    for field in ("window", "symbols", "threshold", "variants", "ex_dates", "non_cash_events_in_window", "studies"):
        if report[field] != archived[field]:
            raise ValueError("sensitivity archived report mismatch: " + field)
    for parent in parents:
        if parent["execution_state"] != "COMPLETED_VERIFIED":
            raise ValueError("sensitivity parent is not verified")
        index = learning.TASKS.index(parent["name"])
        for symbol, result in parent["result"]["results"].items():
            name, value, secondary, detail = sensitivity._headline(index, result["statistics"])
            expected = {"name": name, "headline": value, "secondary": secondary,
                        "detail": detail, "n": result["observation_count"]}
            if report["studies"][parent["name"]][symbol]["baseline"] != expected:
                raise ValueError("sensitivity original task baseline mismatch")
    if evidence_sources(repo)[0] != sources:
        raise ValueError("sensitivity sources changed during execution")
    record = {"knowledge_id": payload["knowledge_id"], "status": "DESCRIPTIVE_OBSERVATION",
              "claim": "固定日线描述统计对公司行动/日历代理的敏感性已重算，逐项保留预声明阈值标记；不构成因果、预测或交易优势。", 
              "source": {"artifacts": sources + report["sources"],
                         "parent_tasks": sorted(task["depends_on"]),
                         "parent_knowledge": sorted(parent["result"]["knowledge_id"] for parent in parents)},
              "version": payload["version"], "report": report, "negative_evidence": assertions,
              "baseline_reconciled": True, "archived_report_reconciled": True,
              "network_calls": 0, "new_market_backtests": 0, "market_data_read": True,
              "a6_review": "REVIEW_PENDING", "limitations": list(report["labels"]),
              "conditions": ["2019-2021 development only; fixed threshold, no tuning or price changes.",
                             "Annual reports published later are retrospective diagnostics, not point-in-time strategy inputs.",
                             "Historical task/knowledge rows and archived report remain unchanged."],
              "gaps": [{"question": question, "symbol": symbol, "variant": variant,
                        "reason": "UNESTIMABLE_NOT_MECHANISM_EVIDENCE"}
                       for question, by_symbol in report["studies"].items()
                       for symbol, result in by_symbol.items() for variant, values in result["variants"].items()
                       if values["headline"] is None],
              "falsification": ["Changed sources, failed baseline identities or archive hashes invalidate this version."],
              "trading_research_impact": ["Do not promote unstable daily-bar associations into signals or fill assumptions."],
              "memory_persistence_scope": "This enclosing knowledge record is persisted; embedded report describes the pure computation only."}
    inserted = ResearchMemory(storage.memory_path).remember("theory", record["knowledge_id"], record)
    return {**record, "memory_persisted": True, "memory_inserted": inserted,
            "execution": {"operations": [TASK]}}
