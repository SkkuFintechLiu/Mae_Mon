"""Command-line interface for the local learning-only task queue."""
import argparse
import json
import os
import re
import shlex
from pathlib import Path
from .core import TaskStore


_ENV_NAME = re.compile(r"MARKETLAB_(?:(?:A(?:[0-9]|1[01])|X1)_)?(?:BASE_URL|MODEL|API_KEY|IDENTITY)\Z")


def _read_model_env(path):
    """Parse explicit KEY=VALUE lines without executing a shell script."""
    values = {}
    for line_number, line in enumerate(Path(path).read_text(encoding="utf-8-sig").splitlines(), 1):
        try:
            parts = shlex.split(line, comments=True, posix=True)
        except ValueError:
            raise ValueError(f"invalid environment-file syntax on line {line_number}") from None
        if not parts:
            continue
        if parts[0] == "export":
            parts = parts[1:]
        if len(parts) != 1 or "=" not in parts[0]:
            raise ValueError(f"expected one KEY=VALUE assignment on line {line_number}")
        name, value = parts[0].split("=", 1)
        if not _ENV_NAME.fullmatch(name) or name in values or not value or any(
                char in value for char in "\r\n\u201c\u201d\u2018\u2019"):
            raise ValueError(f"invalid or duplicate model setting on line {line_number}")
        values[name] = value
    return values


def main() -> None:
    parser = argparse.ArgumentParser(prog="marketlab")
    parser.add_argument("--db", help="explicit database path; default is the configured persistent queue")
    parser.add_argument("--env-file", help="explicit model env file; parsed as assignments, never executed")
    commands = parser.add_subparsers(dest="command", required=True)
    add = commands.add_parser("submit")
    add.add_argument("--role", required=True)
    add.add_argument("--kind", required=True)
    add.add_argument("--key", required=True)
    add.add_argument("--payload", default="{}")
    add.add_argument("--depends-on", action="append", default=[], help="existing prerequisite task ID; repeat for each")
    add.add_argument("--max-attempts", type=int, help="bounded claim attempts (1-5); legacy tasks stay unchanged")
    add.add_argument("--timeout", type=int, help="per-attempt model deadline in seconds (1-3600)")
    claim = commands.add_parser("claim")
    claim.add_argument("--worker", required=True)
    claim.add_argument("--lease", type=int, default=300)
    commands.add_parser("list")
    pause = commands.add_parser("pause-task", help="checkpoint and pause a locally leased task")
    pause.add_argument("--task-id", required=True)
    pause.add_argument("--worker", required=True)
    pause.add_argument("--lease-token", required=True)
    pause.add_argument("--checkpoint", required=True, help="JSON object, never executable code")
    resume_task = commands.add_parser("resume-task", help="resume a paused task with remaining attempts")
    resume_task.add_argument("--task-id", required=True)
    fetch = commands.add_parser("fetch")
    fetch.add_argument("--symbol", required=True)
    fetch.add_argument("--start", default="2018-01-01")
    fetch.add_argument("--end", default="2025-12-31")
    fetch.add_argument("--output", required=True)
    fetch.add_argument("--source", choices=["tencent", "akshare", "archive", "benchmark", "sina",
                                            "worldbank", "index-official", "fred", "baostock"], default="tencent")
    fetch.add_argument("--archive", help="local archive directory required by --source archive")
    fetch.add_argument("--venue", choices=["cffex", "shfe", "czce"], help="exchange venue for --source index-official")
    fetch.add_argument("--realtime", help="FRED vintage date for --source fred; one vintage per request")
    fetch.add_argument("--consent", help="data-access consent JSON; defaults to config/data_access_consent.json")
    research = commands.add_parser("backtest")
    research.add_argument("--snapshot", required=True)
    research.add_argument("--output", default="runs")
    research.add_argument("--config", default="config/backtest_baseline.json")
    research.add_argument("--actions", help="explicit JSON cash-event list; issuer snapshots are rejected")
    research.add_argument("--splits", help="explicit JSON share-split list; bars are split-only adjusted (not dividend/total-return), account runs on the adjusted unit scale")
    research.add_argument("--basis", help="label for runs whose price source lacks a performance-use grant")
    research.add_argument("--comparison", help="JSON record of declared price sources, for coverage and independence")
    research.add_argument("--consent", help="data-access consent JSON; defaults to config/data_access_consent.json")
    study = commands.add_parser("study-data", help="inspect an authorised BaoStock dataset; no strategy execution")
    study.add_argument("--snapshot", required=True)
    study.add_argument("--consent", required=True)
    commands.add_parser("study-demo", help="run generated strategy examples only; no real data or fills")
    commands.add_parser("study-account-demo", help="run a generated account/event chain; no real data or strategy")
    commands.add_parser("study-settlement-demo", help="run generated reservations, dividends and replay; no market data")
    commands.add_parser("study-causal-demo", help="run a fixed generated strategy/account causality fixture only")
    offline = commands.add_parser("research-demo", help="archive one offline synthetic research cycle; no model calls")
    offline.add_argument("--output", default="runs/research")
    code_blind = commands.add_parser("x1-code-blind", help="consent-gated synthetic code/spec blind review")
    code_blind.add_argument("--artifact-dir", required=True)
    code_blind.add_argument("--output", default="runs/x1-code")
    code_blind.add_argument("--consent", default="config/data_access_consent.json")
    code_reveal = commands.add_parser("x1-code-reveal", help="reveal synthetic spec and local audit after blind freeze")
    code_reveal.add_argument("--review-dir", required=True)
    code_reveal.add_argument("--consent", default="config/data_access_consent.json")
    commands.add_parser("agent-status")
    agent = commands.add_parser("run-agent")
    agent.add_argument("--role", required=True)
    agent.add_argument("--kind", default="study")
    agent.add_argument("--input", required=True, help="JSON file containing objective and sources")
    agent.add_argument("--output", default="runs/agents")
    pipeline = commands.add_parser("pipeline")
    pipeline.add_argument("--kind", default="study", choices=["study", "event_analysis"])
    pipeline.add_argument("--input", required=True)
    pipeline.add_argument("--output", default="runs/agents")
    pipeline.add_argument("--external-review", action="store_true")
    resume = commands.add_parser("resume-agent")
    resume.add_argument("--run-dir", required=True, help="existing incomplete agent run directory")
    reconcile = commands.add_parser("reconcile", help="compare two archived snapshots; reports differences only")
    reconcile.add_argument("--primary", required=True)
    reconcile.add_argument("--secondary", required=True)
    reconcile.add_argument("--output", required=True)
    commands.add_parser("data-v2", help="rebuild data contracts, cross-check, anomalies and ledger "
                                        "artefacts under runs/data_v2 from archived bytes")
    cover = commands.add_parser("coverage", help="verify archived snapshots and print the coverage matrix")
    cover.add_argument("--root", default="data")
    cover.add_argument("--output", help="write the matrix JSON here")
    blind = commands.add_parser("x1-blind", help="freeze a context-isolated X1 raw-evidence review")
    blind.add_argument("--run-dir", required=True, help="completed internal study pipeline directory")
    blind.add_argument("--output", default="runs/x1")
    blind.add_argument("--consent", default="config/data_access_consent.json")
    reveal = commands.add_parser("x1-reveal", help="reveal bound author/A6 artifacts after blind freeze")
    reveal.add_argument("--review-dir", required=True)
    reveal.add_argument("--consent", default="config/data_access_consent.json")
    args = parser.parse_args()
    try:
        _dispatch(parser, args)
    except ValueError as error:
        parser.exit(1, f"error: {error}\n")


def _dispatch(parser, args):
    if args.command == "pipeline" and args.external_review:
        parser.error("--external-review append is disabled; use x1-blind then x1-reveal")
    if args.command == "run-agent" and args.role == "X1":
        parser.error("use x1-blind then x1-reveal for X1 review")
    if args.env_file:
        try:
            for name, value in _read_model_env(args.env_file).items():
                os.environ.setdefault(name, value)
        except (OSError, ValueError) as error:
            parser.error(str(error))
    if args.command == "fetch":
        from .data import DEFAULT_CONSENT_PATH, download
        consent = args.consent or DEFAULT_CONSENT_PATH
        if args.source == "baostock":
            from .baostock_source import DEFAULT_CONSENT_PATH as BAOSTOCK_CONSENT, download as baostock_download
            result = baostock_download(args.symbol, args.start, args.end, args.output,
                                       consent_path=args.consent or BAOSTOCK_CONSENT)
        elif args.source == "benchmark":
            from .archive_source import import_benchmark
            if not args.archive:
                parser.error("--source benchmark requires --archive")
            result = import_benchmark(args.symbol, args.archive, args.output, consent_path=consent)
        elif args.source == "archive":
            from .archive_source import import_archive
            if not args.archive:
                parser.error("--source archive requires --archive")
            result = import_archive(args.symbol, args.archive, args.output, consent_path=consent)
        elif args.source == "fred":
            from .fred_source import fetch_series
            # The key comes from the environment, never from argv, so it stays out of ps and history.
            api_key = os.environ.get("MARKETLAB_FRED_API_KEY") or os.environ.get("FRED_API_KEY")
            result = fetch_series(args.symbol, args.start, args.end, args.output,
                                  api_key=api_key or "", realtime_start=args.realtime,
                                  realtime_end=args.realtime, consent_path=consent)
        elif args.source == "sina":
            from .sources_ext import fetch_sina
            result = fetch_sina(args.symbol, args.start, args.end, args.output, consent_path=consent)
        elif args.source == "worldbank":
            from .sources_ext import fetch_worldbank_facts
            country, _, indicator = args.symbol.partition(".")
            result = fetch_worldbank_facts(indicator, country, args.output, start=args.start,
                                           end=args.end, consent_path=consent)
        elif args.source == "index-official":
            from .data import read_snapshot_manifest
            from .exchange_days import fetch_day
            if not args.venue:
                parser.error("--source index-official requires --venue")
            # One venue file per trading day: an existing manifest means "already checked".
            try:
                existing = read_snapshot_manifest(args.output)
            except (OSError, ValueError):
                existing = None
            if existing and existing.get("venue") != args.venue:
                parser.error("output directory already holds a different exchange day")
            if existing and (args.end or args.start) == args.start:
                result = {"venue": args.venue, "date": existing["first_date"], "rows": existing["rows"],
                          "skipped": "already fetched and verified"}
            elif args.start and args.end and args.end != args.start:
                from .exchange_days import walk
                result = walk(args.venue, args.start, args.end, args.output, consent_path=consent)
            else:
                result = fetch_day(args.venue, args.start, args.output, consent_path=consent, attempts=5)
        elif args.source == "akshare":
            from .sources import download as akshare_download
            result = akshare_download(args.symbol, args.start, args.end, args.output,
                                      consent_path=consent)
        else:
            result = download(args.symbol, args.start, args.end, args.output, consent_path=consent)
    elif args.command == "study-data":
        from .learning import inspect_dataset
        result = inspect_dataset(args.snapshot, consent_path=args.consent)
    elif args.command == "study-demo":
        from .learning import synthetic_demo
        result = synthetic_demo()
    elif args.command == "study-account-demo":
        from .learning import synthetic_account_demo
        result = synthetic_account_demo()
    elif args.command == "study-settlement-demo":
        from .learning import synthetic_settlement_demo
        result = synthetic_settlement_demo()
    elif args.command == "study-causal-demo":
        from .learning import synthetic_causal_fixture
        result = synthetic_causal_fixture()
    elif args.command == "research-demo":
        from .research_loop import run_offline_research
        result = run_offline_research(args.output)
    elif args.command in {"x1-code-blind", "x1-code-reveal"}:
        from .runtime import ModelRuntime
        from .x1_code_review import begin_x1_code_review, reveal_x1_code_review
        runtime = ModelRuntime.from_env()
        if args.command == "x1-code-blind":
            result = begin_x1_code_review(runtime, args.artifact_dir, args.output, consent_path=args.consent)
        else:
            result = reveal_x1_code_review(runtime, args.review_dir, consent_path=args.consent)
    elif args.command == "backtest":
        from .reports import DEFAULT_CONSENT_PATH, run_research
        result = run_research(args.snapshot, args.output, args.config,
                              actions_path=args.actions, splits_path=args.splits,
                              consent_path=args.consent or DEFAULT_CONSENT_PATH,
                              unpermitted_performance_basis=args.basis,
                              comparison_path=args.comparison)
    elif args.command == "reconcile":
        from .data import load_snapshot, read_snapshot_manifest
        from .reconciliation import bar_digest, compare, evaluate_coverage, snapshot_declaration
        primary = read_snapshot_manifest(args.primary)
        secondary = read_snapshot_manifest(args.secondary)
        if primary["symbol"] != secondary["symbol"]:
            parser.error("snapshots must cover the same symbol")
        window = {"start": max(primary["first_date"], secondary["first_date"]),
                  "end": min(primary["last_date"], secondary["last_date"])}
        if window["start"] > window["end"]:
            parser.error("snapshots share no window")
        first, first_manifest = load_snapshot(args.primary)
        second, second_manifest = load_snapshot(args.secondary)
        if (first_manifest["bars_sha256"], second_manifest["bars_sha256"]) != (
                primary["bars_sha256"], secondary["bars_sha256"]):
            parser.error("snapshot changed after its manifest was read")
        result = {"window": window,
                  "bar_digests": [bar_digest(first), bar_digest(second)], "primary": {k: primary[k] for k in ("symbol", "provider", "bars_sha256")},
                  "secondary": {k: secondary[k] for k in ("symbol", "provider", "bars_sha256")},
                  "coverage": evaluate_coverage(snapshot_declaration(args.primary, args.secondary),
                                                window, primary["symbol"]),
                  "comparison": compare(first, second, window=window)}
        destination = Path(args.output)
        destination.mkdir(parents=True, exist_ok=True)
        (destination / "reconciliation.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
        result = {"output": str(destination / "reconciliation.json"),
                  "difference_count": result["comparison"]["difference_count"],
                  "performance_eligible": result["coverage"]["performance_eligible"]}
    elif args.command == "data-v2":
        from .data_v2 import build_all
        built = build_all()
        result = {"output": "runs/data_v2",
                  "contracts": built["contracts"]["summary"],
                  "crosscheck": len(built["crosscheck"]["comparisons"]),
                  "anomaly_files": built["anomalies"]["totals"]["files"],
                  "corporate_actions": len(built["corporate_actions"]["events"])}
    elif args.command == "coverage":
        from .coverage import scan, summary
        rows = scan(args.root)
        result = {"summary": summary(rows), "rows": rows}
        if args.output:
            Path(args.output).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
            result = {"output": args.output, "summary": result["summary"]}
    elif args.command in {"x1-blind", "x1-reveal"}:
        from .runtime import ModelRuntime
        from .x1_review import begin_x1_review, reveal_x1_review
        runtime = ModelRuntime.from_env()
        if args.command == "x1-blind":
            result = begin_x1_review(runtime, args.run_dir, args.output, consent_path=args.consent)
        else:
            result = reveal_x1_review(runtime, args.review_dir, consent_path=args.consent)
    elif args.command in {"agent-status", "run-agent", "pipeline", "resume-agent"}:
        from .runtime import ModelRuntime
        runtime = ModelRuntime.from_env()
        if args.command == "agent-status":
            result = runtime.status()
        elif args.command == "resume-agent":
            from .execution import resume_saved_run
            result = resume_saved_run(runtime, args.run_dir)
        else:
            payload = json.loads(Path(args.input).read_text())
            from .execution import execute_and_save
            result = execute_and_save(runtime, args.command, args.kind, payload, args.output,
                                      role=getattr(args, "role", None), include_external=getattr(args, "external_review", False))
    else:
        result = queue_command(args)
    print(json.dumps(result, ensure_ascii=False, indent=2))


def queue_command(args):
    store = TaskStore(args.db)
    if args.command == "submit":
        result = store.submit(args.role, args.kind, json.loads(args.payload), idempotency_key=args.key,
                              depends_on=args.depends_on, max_attempts=args.max_attempts,
                              timeout_seconds=args.timeout)
    elif args.command == "claim":
        result = store.claim(args.worker, args.lease)
    elif args.command == "pause-task":
        value = json.loads(args.checkpoint)
        if not isinstance(value, dict):
            raise ValueError("checkpoint must be a JSON object")
        store.pause(args.task_id, args.worker, value, lease_token=args.lease_token)
        result = {"task_id": args.task_id, "status": "paused"}
    elif args.command == "resume-task":
        store.resume(args.task_id)
        result = {"task_id": args.task_id, "status": "ready"}
    else:
        result = store.list_tasks()
    return result


if __name__ == "__main__":
    main()
