"""Small, source-attributed market knowledge loop; never fetches market data."""
from __future__ import annotations

from datetime import date
import hashlib
import json
import os
from pathlib import Path

from .execution_contract import digest
from .research_memory import ResearchMemory
from .research_orchestrator import Store
from .storage import StorageManager
from . import github_strategy_learning, knowledge_reconciliation, price_sensitivity_research

ROOT = Path(__file__).resolve().parents[1]
TASK = "market_learning_source_review"
NEXT_TASK = "market_learning_fred_data_feasibility"
EQUITY_TASK = "market_learning_equity_source_assessment"
STATUS = {"FACT", "THEORY", "HYPOTHESIS", "EMPIRICALLY_SUPPORTED", "INCONCLUSIVE", "FALSIFIED"}
RESEARCH_AREAS = ["Market Structure", "Monetary System", "Market Participants",
                  "Asset Pricing", "Market Regimes", "Trading Mechanisms"]
AREA_RESEARCH = [
    ("market_participants", "Market Participants", "docs/BAOSTOCK_ETF_DATA_AUDIT.md",
     "投资者、做市商与基金申赎如何影响流动性和价格？本地材料是否含参与者/资金流证据？"),
    ("market_structure", "Market Structure", "docs/VIBE_TRADING_AUDIT.md",
     "交易场所、订单簿与融资机制分别如何影响价格形成？本地材料是否覆盖市场微观结构？"),
    ("asset_pricing", "Asset Pricing", "docs/V2_LITERATURE_EVIDENCE.md",
     "风险、预期现金流和折现率如何进入价格？现有文献线索是否能迁移到本地资产？"),
    ("monetary_system", "Monetary System", "docs/MARKETLAB_DATA_REQUIREMENTS.md",
     "政策利率、通胀预期与信用条件如何传导到融资和贴现？哪些点时数据仍缺？"),
    ("market_regimes", "Market Regimes", "docs/AUTONOMOUS_RESEARCH_V3.md",
     "哪些状态变量可能改变机制强度？现有本地状态诊断是否足以支持状态效应？"),
    ("trading_mechanisms", "Trading Mechanisms", "docs/SYNTHETIC_FIXTURE_AUDIT_20261023.md",
     "撮合、时点、跳空、成本和延迟如何改变理论机制到成交结果的映射？"),
]

# This is a fixed, reviewed initial record, not a generated market finding.
SOURCES = [
    {"url": "https://fred.stlouisfed.org/series/DGS10", "observed_at": "2026-10-26",
     "source_owner": "Board of Governors of the Federal Reserve System", "series": "DGS10",
     "metadata": "Daily, percent, not seasonally adjusted; H.15 release; page notes data are copyrighted and ALFRED vintages exist."},
    {"url": "https://fred.stlouisfed.org/series/BAMLH0A0HYM2", "observed_at": "2026-10-26",
     "source_owner": "ICE Data Indices, LLC", "series": "BAMLH0A0HYM2",
     "metadata": "Daily close, percent OAS for below-investment-grade US corporate bonds; series page warns proprietary/copyright restrictions and limited history."},
    {"url": "https://fred.stlouisfed.org/docs/api/fred/realtime_period.html", "observed_at": "2026-10-26",
     "source_owner": "Federal Reserve Bank of St. Louis", "series": None,
     "metadata": "FRED real-time periods identify when information was known; observations may be revised; ALFRED can retrieve historic vintages."},
    {"url": "https://fred.stlouisfed.org/docs/api/terms_of_use.html", "observed_at": "2026-10-26",
     "source_owner": "Federal Reserve Bank of St. Louis", "series": None,
     "metadata": "FRED API needs a registered key; series can be third-party owned and carry independent usage restrictions."},
]


def validate_record(record):
    required = {"knowledge_id", "research_areas", "topic", "status", "claim", "source_refs", "observed_at",
                "mechanism", "observables", "conditions", "alternatives", "falsification",
                "evidence_state", "empirical_result", "limitations", "update_triggers", "review"}
    if not isinstance(record, dict) or required - record.keys() or record["status"] not in STATUS:
        raise ValueError("incomplete or invalid epistemic knowledge record")
    if record["status"] == "EMPIRICALLY_SUPPORTED" and not record["empirical_result"]:
        raise ValueError("empirical support requires an actual empirical result")
    if not record["source_refs"] or any(not isinstance(x, str) or not x.startswith("https://") for x in record["source_refs"]):
        raise ValueError("knowledge sources must be explicit HTTPS references")
    json.dumps(record, ensure_ascii=False, sort_keys=True, allow_nan=False)
    return record


def initial_record():
    """Build a deliberately inconclusive multi-mechanism record from reviewed source metadata."""
    return validate_record({
        "knowledge_id": "rates-equities-competing-channels-v2",
        "research_areas": RESEARCH_AREAS,
        "topic": "Monetary System / Asset Pricing / Market Regimes",
        "status": "INCONCLUSIVE",
        "claim": "利率上升并不决定股票的单一方向：折现率/机会成本渠道偏空；若利率反映更强增长与盈利预期，现金流渠道可偏多；若信用利差扩大、风险承受下降，则融资与风险溢价渠道偏空。当前只建立可证伪机制框架，未验证哪一渠道占优。",
        "source_refs": [source["url"] for source in SOURCES],
        "observed_at": "2026-10-26",
        "mechanism": [
            {"name": "discount_rate", "path": "real/nominal yields up -> discount rate and bond opportunity cost up -> equity present value/relative demand down"},
            {"name": "growth_cash_flow", "path": "yields up because growth/inflation expectations improve -> expected revenues/earnings up -> equities may rise"},
            {"name": "credit_risk_appetite", "path": "credit spreads widen/risk appetite weakens -> financing costs and required risk premium up -> equities pressured"}
        ],
        "observables": ["DGS10 nominal yield", "DFII10 real yield", "T10YIE breakeven inflation", "BAMLH0A0HYM2 high-yield OAS", "VIXCLS risk proxy", "equity total-return index"],
        "conditions": ["identify yield move source (real rate vs inflation compensation)", "align actual publication/close timestamps", "use equity total returns and point-in-time data", "separate US macro relationships from China ETF applicability"],
        "alternatives": ["term premium/supply shock raises yields without better earnings outlook", "policy repricing raises yields and discount rates", "common growth news raises yields and equities", "risk shock widens spreads while safe-haven yields may fall"],
        "falsification": ["discount channel weakens if higher real yields do not predict lower equity valuation/returns after controlling for growth news", "growth channel weakens if growth-driven yield increases coincide with no earnings/returns improvement", "credit channel weakens if spread/risk changes add no conditional explanatory value"],
        "evidence_state": {"official_source_metadata": "verified by direct page retrieval", "macro_observation_access": "not tested; no FRED series downloaded", "empirical_analysis": "not performed", "causal_identification": "none", "a6_review": "unavailable; all A0-A11 and X1 unconnected"},
        "empirical_result": None,
        "limitations": ["Source metadata is not a sample of macro or equity observations.", "DGS10 is a nominal benchmark yield, not the policy rate or real yield.", "BAMLH0A0HYM2 is ICE proprietary series; its page states reproduction restrictions and a history limitation from April 2026.", "FRED API terms require a registered key and third-party series require separate rights review.", "No point-in-time alignment, release-lag validation, event study, or causal design has been performed."],
        "update_triggers": ["explicit current FRED collection authorization and working credential", "series-owner terms confirmed for every selected series", "point-in-time vintage and publication calendar reconciled", "A6 model connection verified before any semantic A6 review"],
        "review": {"method": "deterministic source/epistemic checklist", "reviewer": "local code; not an AI agent", "result": "pass_with_evidence_gap", "reviewed_at": "2026-10-26"},
        "source_metadata": SOURCES,
    })


def _area_contract(name, area, path, storage):
    return {"original_goal": f"Build an offline evidence-boundary record for {area}",
            "required_operations": [name], "allowed_tools": ["handler:" + name, "sqlite"],
            "paths": {"read": [str(ROOT / path)], "write": [str(storage.root)]},
            "authorization": {"basis": "Read one named local Markdown note only; no market rows, network or external model"},
            "expected_outputs": [{"kind": "task_result"}],
            "assertions": [{"field": "network_calls", "equals": 0},
                           {"field": "market_data_read", "equals": False},
                           {"field": "a6_review", "equals": "REVIEW_PENDING"}],
            "resource_budget": {"max_operations": 1, "max_seconds": 30}, "retry_safe": True,
            "completion_condition": "A source-attributed INCONCLUSIVE area record and deterministic review are persisted",
            "stop_conditions": ["source_missing", "unexpected_file_scope"]}


def _schedule_area_tasks(store, storage):
    for slug, area, path, question in AREA_RESEARCH:
        name = "market_learning_area_" + slug
        payload = {"knowledge_id": "market-learning-area-" + slug + "-v1",
                   "area": area, "source_path": path, "question": question}
        contract = _area_contract(name, area, path, storage)
        store.create(name, payload, key="market-learning:" + name, max_attempts=1,
                     contract=contract, retry_safe=True)


def _run_area_task(task, storage):
    from .research_learning_agent import load

    payload = task["payload"]
    evidence = load([payload["source_path"]])
    source = evidence[0]
    record = {"knowledge_id": payload["knowledge_id"], "research_area": payload["area"],
              "topic": payload["area"], "status": "INCONCLUSIVE",
              "claim": "本轮只将一个既有项目文档作为待核线索；没有新增市场观察、实证或因果结论。",
              "research_question": payload["question"], "empirical_result": None, "observed_at": "2026-10-26",
              "local_context": source, "market_data_read": False, "network_calls": 0,
              "a6_connection": _a6_connection_status(),
              "temporal_scope": {"project_record_observed_at": "2026-10-26",
                                 "market_observation_time": "not_applicable_no_market_rows",
                                 "source_document_effective_at": "unknown"},
              "a6_review": "REVIEW_PENDING",
              "deterministic_review": {"method": "source/time/field/logic checklist",
                  "status": "PASS_WITH_DISCLOSED_GAP",
                  "checks": ["local source URL and SHA-256 validated", "record date parses as ISO-8601",
                             "required fields and INCONCLUSIVE label validated", "source effective time disclosed as unknown", "A6 semantic review remains pending",
                             "no market rows or external claims treated as verified"],
                  "time_limit": "source document effective time is unknown; no point-in-time market claim made"}}
    required_fields = {"knowledge_id", "research_area", "topic", "status", "claim", "research_question",
                       "empirical_result", "observed_at", "local_context", "market_data_read", "network_calls", "a6_review",
                       "temporal_scope", "deterministic_review"}
    sha = source.get("sha256", "")
    try:
        date.fromisoformat(record["observed_at"])
        temporal_ok = record["temporal_scope"]["source_document_effective_at"] == "unknown"
    except (TypeError, ValueError, KeyError):
        temporal_ok = False
    if (required_fields - record.keys() or record["status"] != "INCONCLUSIVE"
            or not isinstance(record["claim"], str) or record["market_data_read"]
            or record["network_calls"] != 0 or record["a6_review"] != "REVIEW_PENDING"
            or not source.get("source_url", "").startswith("file://")
            or len(sha) != 64 or any(char not in "0123456789abcdef" for char in sha)
            or not temporal_ok or not record["research_question"].strip()):
        raise ValueError("offline Market Learning record failed deterministic evidence checks")
    inserted = ResearchMemory(storage.memory_path).remember("theory", record["knowledge_id"], {
        "source": {"local_document": source["source_url"], "sha256": source["sha256"],
                   "method": source["method"]}, **record})
    return {**record, "memory_persisted": True, "memory_inserted": inserted,
            "execution": {"operations": [task["name"]]}}


def _schedule_followups(store, storage):
    _schedule_area_tasks(store, storage)
    credential_present = bool(os.environ.get("MARKETLAB_FRED_API_KEY") or os.environ.get("FRED_API_KEY"))
    fred_readiness = fred_data_readiness(credential_present=credential_present)
    fred_payload = {"knowledge_id": "rates-equities-competing-channels-v1",
                    "readiness_fingerprint": digest(fred_readiness)}
    fred_contract = {"original_goal": "Check readiness for point-in-time macro evidence without downloading data",
        "required_operations": [NEXT_TASK], "allowed_tools": ["handler:" + NEXT_TASK, "sqlite"],
        "paths": {"read": [str(ROOT), str(storage.root)], "write": [str(storage.root)]},
        "authorization": {"basis": "Read local consent and credential presence only; no network or data access"},
        "expected_outputs": [{"kind": "task_result"}], "assertions": [{"field": "network_calls", "equals": 0}],
        "resource_budget": {"max_operations": 1, "max_seconds": 30}, "retry_safe": True,
        "completion_condition": "Readiness status and local blocker recorded without data collection",
        "stop_conditions": ["missing_permission", "missing_credential", "third_party_rights_unverified"]}
    fred_key = "market-learning:" + digest(fred_payload)
    prior_tasks = store.list_tasks()
    fred = next((task for task in prior_tasks if task["idempotency_key"] == fred_key), None)
    if fred is None:
        fred = store.create(NEXT_TASK, fred_payload, key=fred_key,
                            max_attempts=1, contract=fred_contract, retry_safe=True)
    equity_readiness = _local_equity_readiness()
    equity_payload = {"knowledge_id": "rates-equities-competing-channels-v2",
                      "readiness_fingerprint": digest(equity_readiness),
                      "scope": "existing_local_consents_and_paths_only"}
    equity_contract = {"original_goal": "Assess local equity-source scope without reading market observations",
        "required_operations": [EQUITY_TASK], "allowed_tools": ["handler:" + EQUITY_TASK, "sqlite"],
        "paths": {"read": [str(ROOT), str(storage.root)], "write": [str(storage.root)]},
        "authorization": {"basis": "Read existing consent metadata and filenames only; no data access or network"},
        "expected_outputs": [{"kind": "task_result"}],
        "assertions": [{"field": "network_calls", "equals": 0}, {"field": "market_data_read", "equals": False}],
        "resource_budget": {"max_operations": 1, "max_seconds": 30}, "retry_safe": True,
        "completion_condition": "Equity source/performance readiness reported without data access",
        "stop_conditions": ["permission_missing", "unexpected_file_scope"]}
    equity_key = "market-learning:" + digest(equity_payload)
    equity = next((task for task in prior_tasks if task["idempotency_key"] == equity_key), None)
    legacy_equity_fields = ("archive_consent_sha256", "fred_consent_sha256", "sp500_archive_files",
                            "sp500_listed_in_archive_consent", "existing_local_candidate_manifests",
                            "fred_authorized_series", "fred_includes_equity_index", "a6_connection",
                            "scope_status", "performance_use_permitted", "network_calls",
                            "market_data_read", "a6_review")
    legacy_equity = next((task for task in prior_tasks if task["name"] == EQUITY_TASK
        and task["execution_state"] == "COMPLETED_VERIFIED"
        and all((task.get("result") or {}).get(field) == equity_readiness.get(field)
                for field in legacy_equity_fields)), None)
    if equity is None and legacy_equity is not None:
        equity = legacy_equity
    if equity is None:
        equity = store.create(EQUITY_TASK, equity_payload, key=equity_key,
                              max_attempts=1, contract=equity_contract, retry_safe=True)
    return fred, equity


def _handler(_name, payload, _checkpoint, *, storage):
    record = initial_record()
    if payload.get("knowledge_id") != record["knowledge_id"]:
        raise ValueError("unknown fixed Market Learning record")
    memory = ResearchMemory(storage.memory_path)
    inserted = memory.remember("theory", record["knowledge_id"], {
        "source": record["source_metadata"], "claim": record["claim"], "status": record["status"], **record})
    if not inserted and record not in [{**item, "category": item.get("category"), "signature": item.get("signature"), "created_at": item.get("created_at")} for item in memory.recall("theory") if item.get("signature") == record["knowledge_id"]]:
        # ResearchMemory itself enforces immutable signature content; this guards unexpected adapters.
        raise ValueError("existing Market Learning record differs")
    store = Store(storage.queue_path)
    queued, _ = _schedule_followups(store, storage)
    return {"knowledge_id": record["knowledge_id"], "memory_persisted": True,
            "memory_inserted": inserted, "record_status": record["status"], "review": record["review"],
            "source_count": len(record["source_refs"]), "market_observations_downloaded": 0,
            "market_analysis_performed": False, "network_calls": 0,
            "next_task": {"id": queued["id"], "name": queued["name"], "state": queued["execution_state"]}}


def _a6_connection_status():
    from .runtime import ModelRuntime
    return ModelRuntime.from_env().status()["roles"]["A6"]


def _local_equity_readiness():
    from .data_authorization import read_consent
    archive_raw, archive = read_consent(ROOT / "config/data_access_consent.local_archive.json")
    fred_raw, fred = read_consent(ROOT / "config/data_access_consent.fred.json")
    sp500_files = sorted(str(path.relative_to(ROOT)) for path in
                         (ROOT / "data/archive_benchmark").glob("*SP500*"))
    candidate_manifests = [str(path.relative_to(ROOT)) for path in (
        ROOT / "data/archive_benchmark/CSI300沪深300/manifest.json",
        ROOT / "data/archive_benchmark/US10Y美国国债10年/manifest.json") if path.is_file()]
    equity_candidates = [path for path in candidate_manifests if "CSI300" in path]
    scope_status = "BLOCKED_PERFORMANCE_PERMISSION" if equity_candidates else "BLOCKED_EQUITY_SOURCE"
    a6_status = _a6_connection_status()
    return {"status": "equity_series_unavailable", "scope_status": scope_status,
            "performance_use_permitted": False, "network_calls": 0,
            "market_data_read": False, "sp500_archive_files": sp500_files,
            "sp500_listed_in_archive_consent": "idxSP500" in archive.get("symbols", []),
            "existing_local_candidate_manifests": candidate_manifests,
            "archive_consent_sha256": hashlib.sha256(archive_raw).hexdigest(),
            "fred_consent_sha256": hashlib.sha256(fred_raw).hexdigest(),
            "fred_authorized_series": fred.get("symbols", []),
            "fred_includes_equity_index": any("SP" in symbol.upper() or "SP500" in symbol.upper()
                                               for symbol in fred.get("symbols", [])),
            "a6_connection": a6_status, "a6_review": "REVIEW_PENDING",
            "limits": ["S&P 500 is listed in the local archive consent but no matching local file exists.",
                       "No source has been cleared for equity performance use; performance_use_permitted=false.",
                       "A6 connection status is configuration-only; no semantic model review was attempted.",
                       "Found archive manifests are CSI300 and US10Y, not US equity total-return data.",
                       "Archive upstream rights and independence are unverified; no price rows were read.",
                       "BaoStock permission is restricted to Chinese ETFs and does not authorize other securities."]}


def _run_equity_source_task(task, storage):
    result = _local_equity_readiness()
    result.update({"knowledge_id": task["payload"]["knowledge_id"],
                   "execution": {"operations": [EQUITY_TASK], "evidence_kind": "local_source_scope_check"},
                   "next_action": "obtain authorized equity dataset and verify upstream rights before analysis"})
    ResearchMemory(storage.memory_path).remember("experience", "equity-source-feasibility:" + digest(result), {
        "source": {"task_id": task["id"], "consent_sha256": result["archive_consent_sha256"]},
        "claim": result, "status": result["scope_status"]})
    return result


def _run_feasibility_task(store, task, storage):
    credential_present = bool(os.environ.get("MARKETLAB_FRED_API_KEY") or os.environ.get("FRED_API_KEY"))
    result = fred_data_readiness(credential_present=credential_present)
    result.update({"knowledge_id": task["payload"]["knowledge_id"],
                   "execution": {"operations": [NEXT_TASK], "evidence_kind": "local_feasibility_check"},
                   "a6_connected": False, "market_data_downloaded": 0,
                   "equity_series_authorized": False,
                   "scope_status": result["status"],
                   "next_action": "FRED task remains locally blocked; continue independent offline learning"})
    signature = "fred-feasibility:" + digest(result)
    ResearchMemory(storage.memory_path).remember("experience", signature, {
        "source": {"consent_sha256": result.get("consent_sha256"), "task_id": task["id"]},
        "claim": result, "status": result["status"]})
    return result


def _schedule_evidence_research(store, storage, data_root):
    from .etf_wealth_learning import TASK as evidence_task, FOLLOWUP
    from .research_director_v2 import ResearchDirectorV2

    data_root = Path(data_root).resolve()

    def create(name, knowledge_id, depends_on=()):
        contract = {"original_goal": "Verify existing issuer evidence and nominal wealth accounting, not strategy performance",
            "required_operations": [name], "allowed_tools": ["handler:" + name, "sqlite"],
            "paths": {"read": [str(ROOT), str(data_root)], "write": [str(storage.root)]},
            "authorization": {"basis": "Current user requested local issuer/accounting research; existing scoped consent checked before price access"},
            "expected_outputs": [{"kind": "task_result"}],
            "assertions": [{"field": "network_calls", "equals": 0},
                           {"field": "new_market_backtests", "equals": 0},
                           {"field": "a6_review", "equals": "REVIEW_PENDING"}],
            "resource_budget": {"max_operations": 1, "max_seconds": 60}, "retry_safe": True,
            "completion_condition": "Source-hashed, computed knowledge and disclosed gaps persisted to existing Memory",
            "stop_conditions": ["permission_missing", "source_integrity_failure", "calculation_failure"]}
        return store.create(name, {"knowledge_id": knowledge_id, "data_root": str(data_root)},
                            key="market-learning:" + knowledge_id, depends_on=depends_on,
                            max_attempts=1, contract=contract, retry_safe=True)

    task = create(evidence_task, "etf-corporate-actions-wealth-v1")
    if task["execution_state"] != "COMPLETED_VERIFIED":
        return
    followup = next((t for t in store.list_tasks() if t["name"] == FOLLOWUP
                     and t["execution_state"] == "COMPLETED_VERIFIED"), None)
    decision = ResearchDirectorV2().select_market_learning_followup(task["result"],
                      followup["result"] if followup else None)
    signature = "etf-wealth-director-selection-" + ("completed-v1" if followup else "initial-v1")
    ResearchMemory(storage.memory_path).remember("experience", signature, {
        "source": {"parent_task_id": task["id"], "parent_knowledge_id": task["result"]["knowledge_id"]},
        "claim": decision, "status": "EVIDENCE_GATED_SELECTION"})
    if decision["selected"]:
        create(FOLLOWUP, "etf-dividend-cash-availability-v1", depends_on=[task["id"]])


def _run_evidence_task(task, storage):
    from .etf_wealth_learning import TASK as evidence_task, build_mechanism_record, build_cash_availability_record
    if task["name"] == evidence_task:
        record = build_mechanism_record(ROOT, Path(task["payload"]["data_root"]))
    else:
        parent = next(t for t in Store(storage.queue_path).list_tasks() if t["name"] == evidence_task
                      and t["execution_state"] == "COMPLETED_VERIFIED")
        record = build_cash_availability_record(ROOT, parent["result"])
    inserted = ResearchMemory(storage.memory_path).remember("theory", record["knowledge_id"], record)
    return {**record, "memory_persisted": True, "memory_inserted": inserted,
            "execution": {"operations": [task["name"]]}}


def _schedule_knowledge_transfer(store, storage):
    from .wealth_knowledge_transfer import TASK, KNOWLEDGE, PARENTS
    parents = [t for t in store.list_tasks() if t["execution_state"] == "COMPLETED_VERIFIED"
               and (t.get("result") or {}).get("knowledge_id") in PARENTS]
    if len(parents) != len(PARENTS):
        return
    contract = {"original_goal": "Apply verified ETF wealth knowledge to execution and deterministic A7/A8 rules",
        "required_operations": [TASK], "allowed_tools": ["handler:" + TASK, "sqlite"],
        "paths": {"read": [str(ROOT), str(storage.root)], "write": [str(storage.root)]},
        "authorization": {"basis": "Existing verified knowledge and synthetic code acceptance only; no market rows or experiments"},
        "expected_outputs": [{"kind": "task_result"}],
        "assertions": [{"field": "network_calls", "equals": 0}, {"field": "new_market_backtests", "equals": 0},
                       {"field": "market_data_read", "equals": False}, {"field": "memory_persisted", "equals": True},
                       {"field": "a6_review", "equals": "REVIEW_PENDING"}],
        "resource_budget": {"max_operations": 1, "max_seconds": 60}, "retry_safe": True,
        "completion_condition": "Actual synthetic counterexamples pass applied code rules and enter Memory",
        "stop_conditions": ["missing_verified_knowledge", "acceptance_failure"]}
    store.create(TASK, {"knowledge_id": KNOWLEDGE}, key="market-learning:" + KNOWLEDGE,
                 depends_on=sorted(t["id"] for t in parents), max_attempts=1, contract=contract, retry_safe=True)


def _run_transfer_task(task, storage):
    from .wealth_knowledge_transfer import build_record
    record = build_record(ROOT, ResearchMemory(storage.memory_path).recall("theory"))
    inserted = ResearchMemory(storage.memory_path).remember("theory", record["knowledge_id"], record)
    return {**record, "memory_persisted": True, "memory_inserted": inserted,
            "execution": {"operations": [task["name"]]}}


def _schedule_price_research(store, storage, data_root):
    from .price_formation_learning import TASKS
    from .research_director_v2 import ResearchDirectorV2

    data_root = Path(data_root).resolve()

    def create(name, depends_on=()):
        contract = {"original_goal": "Describe fixed development-window OHLCV, not strategy performance or causal liquidity",
            "required_operations": [name], "allowed_tools": ["handler:" + name, "sqlite"],
            "paths": {"read": [str(ROOT), str(data_root)], "write": [str(storage.root)]},
            "authorization": {"basis": "Existing scoped local BaoStock consent; check before price access; no network or new backtests"},
            "expected_outputs": [{"kind": "task_result"}],
            "assertions": [{"field": "network_calls", "equals": 0},
                           {"field": "new_market_backtests", "equals": 0},
                           {"field": "a6_review", "equals": "REVIEW_PENDING"},
                           {"field": "memory_persisted", "equals": True}],
            "resource_budget": {"max_operations": 1, "max_seconds": 60}, "retry_safe": True,
            "completion_condition": "Actual data checks/observations, source hashes and evidence limits persisted",
            "stop_conditions": ["source_integrity_failure", "unexpected_scope"]}
        return store.create(name, {"knowledge_id": name + "-v1", "data_root": str(data_root)},
                            key="market-learning:" + name + "-v1", depends_on=depends_on,
                            max_attempts=1, contract=contract, retry_safe=True)

    for name in TASKS[:3]:
        create(name)
    completed = [t for t in store.list_tasks() if t["name"] in TASKS
                 and t["execution_state"] == "COMPLETED_VERIFIED"]
    decision = ResearchDirectorV2().select_price_formation_followup(completed)
    if completed:
        selection = {"source": {"completed_task_ids": sorted(t["id"] for t in completed)},
                     "claim": decision, "status": "EVIDENCE_GATED_SELECTION"}
        ResearchMemory(storage.memory_path).remember("experience", "price-formation-director:" + digest(selection), selection)
    if decision["selected"]:
        parent = next(t for t in completed if t["name"] == decision["selected"]["parent_name"])
        create(TASKS[3], depends_on=[parent["id"]])


def _run_price_task(task, storage):
    from .price_formation_learning import build_record
    record = build_record(ROOT, Path(task["payload"]["data_root"]), task["name"])
    inserted = ResearchMemory(storage.memory_path).remember("theory", task["payload"]["knowledge_id"], record)
    return {**record, "knowledge_id": task["payload"]["knowledge_id"], "memory_persisted": True,
            "memory_inserted": inserted, "execution": {"operations": [task["name"]]}}


def _next_executable_task(store):
    tasks = store.ready()
    from .etf_wealth_learning import TASK as evidence_task, FOLLOWUP
    from .price_formation_learning import TASKS
    from .wealth_knowledge_transfer import TASK as transfer_task
    ordered_names = [evidence_task, FOLLOWUP, transfer_task, *knowledge_reconciliation.TASKS,
                     *TASKS, price_sensitivity_research.TASK, github_strategy_learning.TASK] + ["market_learning_area_" + item[0] for item in AREA_RESEARCH] + [NEXT_TASK, EQUITY_TASK]
    return next(({"id": task["id"], "name": task["name"]} for name in ordered_names
                 for task in tasks if task["name"] == name and task["execution_state"] == "READY"), None)


def _dispatch(store, task, storage):
    from .etf_wealth_learning import TASK as evidence_task, FOLLOWUP
    from .price_formation_learning import TASKS
    from .wealth_knowledge_transfer import TASK as transfer_task
    name = task["name"]
    if name == github_strategy_learning.TASK:
        handler = lambda _name, payload, checkpoint: github_strategy_learning.run_task(task, storage, ROOT)
    elif name in knowledge_reconciliation.TASKS:
        handler = lambda _name, payload, checkpoint: knowledge_reconciliation.run_task(task, storage, ROOT)
    elif name == price_sensitivity_research.TASK:
        handler = lambda _name, payload, checkpoint: price_sensitivity_research.run_task(task, storage, ROOT)
    elif name == transfer_task:
        handler = lambda _name, payload, checkpoint: _run_transfer_task(task, storage)
    elif name in TASKS:
        handler = lambda _name, payload, checkpoint: _run_price_task(task, storage)
    elif name in (evidence_task, FOLLOWUP):
        handler = lambda _name, payload, checkpoint: _run_evidence_task(task, storage)
    elif name == TASK:
        handler = lambda _name, payload, checkpoint: _handler(name, payload, checkpoint, storage=storage)
    elif name == NEXT_TASK:
        handler = lambda _name, payload, checkpoint: _run_feasibility_task(store, task, storage)
    elif name == EQUITY_TASK:
        handler = lambda _name, payload, checkpoint: _run_equity_source_task(task, storage)
    else:
        handler = lambda _name, payload, checkpoint: _run_area_task(task, storage)
    outcomes = store.run_pending({name: handler}, max_tasks=1,
        permission_callback=lambda selected: {"allowed": selected["name"] == name},
        worker="market-learning-engine", task_ids=[task["id"]])
    current = store.get(task["id"])
    return {"operation": current["name"], "executed_now": len(outcomes),
            "new_market_backtests": 0, "result": current["result"],
            "next_executable_task": _next_executable_task(store)}


def run(storage=None, *, data_root=None):
    from .strategy_optimization_v4 import DEFAULT_DATA
    data_root = Path(data_root) if data_root is not None else DEFAULT_DATA
    storage = storage or StorageManager()
    storage.verify()
    store = Store(storage.queue_path)
    record = initial_record()
    initial = store.create(TASK, {"knowledge_id": record["knowledge_id"]},
                           key="market-learning:" + record["knowledge_id"],
                           max_attempts=1, retry_safe=True)
    if initial["execution_state"] != "COMPLETED_VERIFIED":
        return _dispatch(store, initial, storage)

    # Resume old queues without altering their immutable task contracts.
    _schedule_followups(store, storage)
    _schedule_evidence_research(store, storage, data_root)
    _schedule_knowledge_transfer(store, storage)
    _schedule_price_research(store, storage, data_root)
    knowledge_reconciliation.schedule(store, storage, data_root, ROOT)
    price_sensitivity_research.schedule(store, storage, data_root, ROOT)
    github_strategy_learning.schedule(store, storage, ROOT)
    tasks = store.ready()
    from .etf_wealth_learning import TASK as evidence_task, FOLLOWUP
    from .price_formation_learning import TASKS
    from .wealth_knowledge_transfer import TASK as transfer_task
    research = next((task for name in (evidence_task, FOLLOWUP, transfer_task, *knowledge_reconciliation.TASKS,
                                      *TASKS, price_sensitivity_research.TASK, github_strategy_learning.TASK) for task in tasks
                     if task["name"] == name and task["execution_state"] == "READY"), None)
    if research:
        return _dispatch(store, research, storage)
    area_task = next((task for slug, *_ in AREA_RESEARCH for task in tasks
                      if task["name"] == "market_learning_area_" + slug
                      and task["execution_state"] == "READY"), None)
    if area_task:
        return _dispatch(store, area_task, storage)
    successor = next((task for task in tasks if task["name"] == NEXT_TASK
                      and task["execution_state"] == "READY"), None)
    if successor:
        return _dispatch(store, successor, storage)
    equity = next((task for task in tasks if task["name"] == EQUITY_TASK
                   and task["execution_state"] == "READY"), None)
    if equity:
        return _dispatch(store, equity, storage)
    return {"operation": "market_learning_idle", "executed_now": 0,
            "new_market_backtests": 0, "result": None, "next_executable_task": None}


def fred_data_readiness(consent_path=None, *, credential_present=False):
    """Report readiness only; deliberately never invokes the FRED collector."""
    from .data_authorization import check_data_access, read_consent
    consent_path = Path(consent_path or ROOT / "config/data_access_consent.fred.json")
    try:
        raw, consent = read_consent(consent_path)
        for series in ("fred.DGS10", "fred.VIXCLS", "fred.DTWEXBGS"):
            check_data_access(consent, consent["provider"], series, consent["data_start"], consent["data_end"])
        authorization = json.loads((ROOT / "config/research_authorization.autonomous_v1.json").read_text(encoding="utf-8"))
        network_permitted = (authorization.get("market_data_network_collection") is True
                             and consent.get("network_collection") is True)
        status = ("BLOCKED_CREDENTIAL" if not credential_present else
                  "BLOCKED_NETWORK_BUDGET" if not network_permitted else "BLOCKED_SERIES_RIGHTS")
        return {"status": status, "consent_sha256": hashlib.sha256(raw).hexdigest(),
                "scope": "operator_record_only", "series_checks": 3, "network_calls": 0,
                "network_collection_permitted": network_permitted,
                "limitations": ["consent is an operator assertion",
                                "network budget and provider collection scope are not both explicitly granted",
                                "FRED policy provides no verified ICE series rights"]}
    except (OSError, ValueError, KeyError) as exc:
        return {"status": "BLOCKED_PERMISSION", "reason": f"{type(exc).__name__}: {exc}", "network_calls": 0}
