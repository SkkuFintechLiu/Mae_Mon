"""Record reviewed GitHub research leads and apply one existing synthetic check.

No third-party code is imported or executed; entries are not validated strategies.
"""
from __future__ import annotations

import hashlib
import json

from pathlib import Path

from .nonbreakout_strategy import verify_prototype
from .pobo_synthetic_simulation import verify as verify_pobo
from .synthetic_sma_research import verify as verify_sma
from .synthetic_temporal_research import verify as verify_temporal
from .synthetic_zscore_research import verify as verify_zscore

from .execution_contract import digest
from .research_memory import ResearchMemory
from .storage import StorageManager

TASK = "market_learning_github_strategy_review"
CODE = ("github_strategy_learning.py", "nonbreakout_strategy.py", "backtest.py", "corporate_actions.py",
        "pobo_synthetic_simulation.py", "synthetic_account.py", "synthetic_replay.py",
        "synthetic_sma_research.py", "synthetic_temporal_research.py", "synthetic_zscore_research.py")


LEADS = (
    {
        "name": "whale-quant",
        "source": "https://github.com/datawhalechina/whale-quant/blob/aa791a1b14c287d9809c3cdeabc9be3e5425157b/docs/ch05_量化择时策略/ch05_量化择时策略.md",
        "license": "README declares CC BY-NC-SA 4.0; source-by-source rights still require review",
        "claim": "Course describes dual moving-average and EMA-based MACD timing; its illustrative diff-of-position returns are not a complete position ledger.",
        "application": "Treat MA and MACD as separate candidate hypotheses; compare with buy-and-hold and verify trade timing and fees.",
    },
    {
        "name": "trade-learn",
        "source": "https://github.com/MuuYesen/trade-learn/blob/8cd19ad32a93915b300aa6c6e43bf8ab5cca14ee/docs/guides/research.md",
        "license": "Apache-2.0 (repository LICENSE)",
        "claim": "Research guide separates forward-return label endpoints and purged time splits; preprocessing is fitted on training data only.",
        "application": "Require label-end boundary checks and train-only fitting for later ML research; causal claims require separate evidence.",
    },
    {
        "name": "minibt-zscore",
        "source": "https://github.com/MiniBtMaster/minibt/blob/835a98cad27f69bfb16d55c64a54b4df215769fc/tutorials/strategies/zscore.py",
        "license": "MIT (repository declaration)",
        "claim": "Example describes rolling z-score entries and exits; short-side exit condition uses the negative stop threshold and needs independent review.",
        "application": "Compare conceptually with the existing long-only mean-reversion prototype; do not copy its short side or claim equivalent parameters.",
    },
    {
        "name": "qbot-sma",
        "source": "https://github.com/UFund-Me/Qbot/blob/f0425ae4ae8bd02b79656b8f7039f4cd6874095e/qbot/strategies/sma_cross_strategy_bt.py",
        "license": "Repository LICENSE says MIT, README says CC BY-NC-SA; resolve per-file terms before copying",
        "claim": "SMA crossover example uses 10/30 averages, long-only entry/exit and qfq data; its data fetch executes on import.",
        "application": "Use as a research lead only; adapt to raw price/corporate-action accounting, next-open execution and A-share rules before testing.",
    },
    {
        "name": "poboquant",
        "source": "https://github.com/qmhedging/poboquant/blob/40e6be91436ce201014c8b18e9b2fdb289205941/README.md",
        "license": "No repository license detected; do not copy code",
        "claim": "README describes platform-dependent futures and options backtesting and live trading examples.",
        "application": "Treat futures/option examples as research leads, not as local A-share daily strategies or permission to access a platform.",
    },
    {
        "name": "github-trade-topic",
        "source": "https://github.com/topics/trade",
        "license": "Topic page aggregates projects; each repository has its own terms",
        "claim": "GitHub trade topic is a changing discovery index, not a single strategy or a finite vetted catalogue.",
        "application": "Discover candidates individually and verify each repository, data rights, code safety and strategy semantics before use.",
    },
)


def learn(memory: ResearchMemory) -> dict:
    """Persist attributed hypotheses and run the existing no-market synthetic check."""
    receipt = verify_prototype()
    if receipt.get("passed") is not True or receipt.get("market_backtest_count") != 0:
        raise ValueError("existing synthetic check did not pass")
    pobo = verify_pobo()
    if pobo.get("passed") is not True or pobo.get("market_backtests") != 0:
        raise ValueError("Pobo-inspired synthetic check did not pass")
    sma = verify_sma()
    if sma.get("passed") is not True or sma.get("market_backtests") != 0:
        raise ValueError("SMA synthetic check did not pass")
    temporal = verify_temporal()
    if temporal.get("passed") is not True or temporal.get("market_backtests") != 0:
        raise ValueError("temporal synthetic check did not pass")
    zscore = verify_zscore()
    if zscore.get("passed") is not True or zscore.get("market_backtests") != 0:
        raise ValueError("z-score synthetic check did not pass")
    inserted = 0
    for lead in LEADS:
        entry = {**lead, "status": "HYPOTHESIS", "review": "REVIEW_PENDING",
                 "limitations": "Source review only; no third-party execution, real-market test, or proof of trading edge.",
                 "synthetic_check": (receipt["checks"] + zscore["checks"] if lead["name"] == "minibt-zscore"
                                     else pobo["checks"] if lead["name"] == "poboquant"
                                     else sma["checks"] if lead["name"] == "qbot-sma"
                                     else temporal["checks"] if lead["name"] == "trade-learn" else []),
                 **({"synthetic_source": pobo["source"]} if lead["name"] == "poboquant" else {})}
        identity = hashlib.sha256(json.dumps(entry, ensure_ascii=False, sort_keys=True,
                                             allow_nan=False).encode()).hexdigest()
        inserted += memory.remember("strategy", "github-lead:" + identity, entry)
    return {"sources_reviewed": len(LEADS), "knowledge_inserted": inserted,
            "synthetic_check": receipt, "pobo_synthetic_check": pobo, "sma_synthetic_check": sma, "temporal_synthetic_check": temporal, "zscore_synthetic_check": zscore, "real_market_backtests": 0,
            "external_code_executed": False, "a6_review": "REVIEW_PENDING"}


def snapshot(repo):
    """Pin the exact offline review and synthetic implementation at scheduling time."""
    root = Path(repo).resolve()
    hashes = {}
    for name in CODE:
        path = (root / "marketlab" / name).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            raise ValueError("review implementation missing or outside repository")
        hashes[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    return {"code_sha256": hashes, "leads_sha256": digest(LEADS)}


def schedule(store, storage, repo):
    # Explicit initial review is the opt-in; an unrelated supervisor run must not invent it.
    saved = ResearchMemory(storage.memory_path).recall("strategy")
    if not all(any(item.get("name") == lead["name"] and item.get("source") == lead["source"]
                   for item in saved) for lead in LEADS):
        return None
    source = snapshot(repo)
    version = digest(source)
    payload = {"source": source, "version": version}
    contract = {
        "original_goal": "Record source-reviewed GitHub research leads and apply the existing synthetic check",
        "required_operations": [TASK], "allowed_tools": ["handler:" + TASK, "sqlite"],
        "paths": {"read": [str(Path(repo).resolve())], "write": [str(storage.root)]},
        "authorization": {"basis": "User-requested GitHub review; offline local synthetic checks only"},
        "expected_outputs": [{"kind": "task_result"}],
        "assertions": [{"field": "network_calls", "equals": 0},
                       {"field": "new_market_backtests", "equals": 0},
                       {"field": "external_code_executed", "equals": False},
                       {"field": "memory_persisted", "equals": True},
                       {"field": "a6_review", "equals": "REVIEW_PENDING"}],
        "resource_budget": {"max_operations": 1, "max_seconds": 60}, "retry_safe": True,
        "completion_condition": "Offline source leads and synthetic check are versioned in Research Memory",
        "stop_conditions": ["source_drift", "synthetic_check_failure"],
    }
    return store.create(TASK, payload, key=TASK + ":" + version, max_attempts=1,
                        contract=contract, retry_safe=True)


def run_task(task, storage, repo):
    if task["name"] != TASK:
        raise ValueError("unexpected GitHub review task")
    source = snapshot(repo)
    if task["payload"] != {"source": source, "version": digest(source)}:
        raise ValueError("GitHub review source drift")
    result = learn(ResearchMemory(storage.memory_path))
    if snapshot(repo) != source:
        raise ValueError("GitHub review source changed during execution")
    return {**result, "knowledge_id": TASK + ":" + digest(source), "source": source,
            "network_calls": 0, "new_market_backtests": 0, "memory_persisted": True,
            "execution": {"operations": [TASK]}}


def main() -> None:
    storage = StorageManager()
    storage.verify()
    print(json.dumps(learn(ResearchMemory(storage.memory_path)), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
