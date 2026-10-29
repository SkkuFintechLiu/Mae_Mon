"""Finite execution contracts and deterministic acceptance, not an OS sandbox."""
from __future__ import annotations

from contextlib import closing, contextmanager
import hashlib
import json
import math
from pathlib import Path
import sqlite3
import signal
import threading
import time


@contextmanager
def execution_deadline(seconds):
    """Interrupt synchronous trusted Python work; this is not child-process containment."""
    if threading.current_thread() is not threading.main_thread() or not hasattr(signal, 'setitimer'):
        raise ContractError('execution deadline unavailable in this thread/platform')
    previous_handler = signal.getsignal(signal.SIGALRM)
    previous_timer = signal.getitimer(signal.ITIMER_REAL)
    started = time.monotonic()
    def expired(_signum, _frame):
        raise ContractError('execution deadline exceeded')
    signal.signal(signal.SIGALRM, expired)
    signal.setitimer(signal.ITIMER_REAL, min(seconds, previous_timer[0]) if previous_timer[0] else seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous_handler)
        if previous_timer[0]:
            signal.setitimer(signal.ITIMER_REAL, max(0.000001, previous_timer[0] - (time.monotonic() - started)), previous_timer[1])

STATES = frozenset({"READY", "RUNNING", "COMPLETED_VERIFIED", "BLOCKED_PERMISSION",
                    "BLOCKED_DATA", "FAILED_TECHNICAL", "WAITING_DEPENDENCY",
                    "EXHAUSTED_RESEARCH_BUDGET"})


class ContractError(ValueError):
    pass


class OperationBlocked(RuntimeError):
    def __init__(self, code, reason, *, state="BLOCKED_PERMISSION", target=None,
                 context="", attempted=(), alternatives=(), retry_when="authorization_or_resource_changes"):
        super().__init__(reason)
        if state not in STATES - {"READY", "RUNNING", "COMPLETED_VERIFIED"}:
            raise ContractError("invalid blocker state")
        self.code, self.state, self.target, self.context = code, state, target, context
        self.attempted, self.alternatives, self.retry_when = list(attempted), list(alternatives), retry_when


def encoded(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False)


def digest(value):
    return hashlib.sha256(encoded(value).encode()).hexdigest()


def default_contract(name, payload, database, attempts):
    """Legacy handlers get execution receipts, never an inferred strategy-performance claim."""
    if name == 'strategy_optimization_v4':
        plan_hash = payload.get('plan_sha256')
        if not isinstance(plan_hash, str) or len(plan_hash) != 64 or any(c not in '0123456789abcdef' for c in plan_hash):
            raise ContractError('frozen optimization requires its plan hash')
        state = Path(database).resolve().parent
        return {
            'original_goal': 'execute the frozen V4 strategy optimization',
            'required_operations': ['optimization'], 'allowed_tools': ['handler:' + name],
            'paths': {'read': [str(state)], 'write': [str(state)]},
            'authorization': {'basis': 'existing V4 scoped grant, independently checked by handler'},
            'expected_outputs': [{'kind': 'file', 'path': str(state / 'experiments' / plan_hash[:16] / 'raw_result.json')}],
            'assertions': [{'field': 'candidate_count', 'equals': 72}],
            'resource_budget': {'max_operations': 1, 'max_seconds': 1800},
            'completion_condition': 'frozen optimization artifact and handler execution verified',
            'stop_conditions': ['permission_denied', 'frozen_budget_exhausted'],
            'verification_mode': 'frozen_optimization_artifact', 'retry_safe': False,
        }
    if 'optimiz' in name.lower():
        raise ContractError('optimization requires an explicit artifact-bearing execution contract')
    return {
        "original_goal": payload.get("objective") or name,
        "required_operations": [name], "allowed_tools": ["handler:" + name],
        "paths": {"read": [], "write": [str(Path(database).resolve())]},
        "authorization": {"basis": "caller must supply task-scoped permission callback"},
        "expected_outputs": [{"kind": "task_result"}],
        "assertions": [{"field": "", "not_null": True}],
        "resource_budget": {"max_operations": attempts, "max_seconds": 300},
        "completion_condition": "registered handler executed and non-null result persisted",
        "stop_conditions": ["permission_denied", "attempt_budget_exhausted"],
        "verification_mode": "handler_return", "retry_safe": False,
    }


def validate_contract(contract):
    required = {"original_goal", "required_operations", "allowed_tools", "paths", "authorization",
                "expected_outputs", "assertions", "resource_budget", "completion_condition", "stop_conditions"}
    if not isinstance(contract, dict) or required - contract.keys():
        raise ContractError("incomplete execution contract")
    contract = json.loads(encoded(contract))
    for key in ("original_goal", "completion_condition"):
        if not isinstance(contract[key], str) or not contract[key].strip():
            raise ContractError("contract requires " + key)
    for key in ("required_operations", "allowed_tools", "stop_conditions"):
        if (not isinstance(contract[key], list) or not contract[key]
                or any(not isinstance(v, str) or not v.strip() for v in contract[key])
                or len(set(contract[key])) != len(contract[key])):
            raise ContractError("contract requires explicit unique " + key)
    paths = contract["paths"]
    if not isinstance(paths, dict) or set(paths) != {"read", "write"}:
        raise ContractError("contract requires read/write paths")
    for key, values in paths.items():
        if (not isinstance(values, list) or any(not isinstance(p, str) or not Path(p).is_absolute() for p in values)):
            raise ContractError("contract paths must be absolute")
        paths[key] = [str(Path(value).resolve()) for value in values]
    if not isinstance(contract["authorization"], dict):
        raise ContractError("contract requires authorization scope")
    if (not isinstance(contract["expected_outputs"], list) or not contract["expected_outputs"]
            or not isinstance(contract["assertions"], list) or not contract["assertions"]):
        raise ContractError("contract requires output and acceptance assertions")
    if ('optimization' in contract['required_operations']
            and not any(isinstance(o, dict) and o.get('kind') == 'file' for o in contract['expected_outputs'])):
        raise ContractError('optimization requires an actual artifact, not task_result alone')
    for output in contract["expected_outputs"]:
        if not isinstance(output, dict) or output.get("kind") not in {"task_result", "file", "sqlite"}:
            raise ContractError("unsupported contract output")
        if output["kind"] != "task_result":
            if (not isinstance(output.get("path"), str) or not Path(output['path']).is_absolute()
                    or not _within(output["path"], paths["write"])):
                raise ContractError("output outside declared write paths")
            if output["kind"] == "sqlite":
                for key in ("table", "key_column", "key"):
                    if not isinstance(output.get(key), str) or not output[key]:
                        raise ContractError("SQLite output requires table/key_column/key")
                if not all(output[key].replace("_", "").isalnum() for key in ("table", "key_column")):
                    raise ContractError("invalid SQLite output identifier")
    for assertion in contract["assertions"]:
        if (not isinstance(assertion, dict) or not isinstance(assertion.get("field"), str)
                or len(set(assertion) & {"equals", "at_least", "not_null"}) != 1
                or set(assertion) - {"field", "equals", "at_least", "not_null"}):
            raise ContractError("invalid acceptance assertion")
        if "at_least" in assertion and (type(assertion["at_least"]) not in (int, float)
                                        or not math.isfinite(assertion["at_least"])):
            raise ContractError("assertion bound must be finite numeric")
        if "not_null" in assertion and assertion["not_null"] is not True:
            raise ContractError("not_null assertion must be true")
    budget = contract["resource_budget"]
    if (not isinstance(budget, dict) or type(budget.get("max_operations")) is not int
            or not 1 <= budget["max_operations"] <= 10000
            or type(budget.get("max_seconds")) not in (int, float)
            or not math.isfinite(budget["max_seconds"]) or not 0 < budget["max_seconds"] <= 3600):
        raise ContractError("finite execution operation/time budget required")
    if type(contract.get("retry_safe", False)) is not bool:
        raise ContractError("retry_safe must be boolean")
    return json.loads(encoded(contract))


def _within(path, roots):
    path = Path(path).resolve()
    return any(path == (root := Path(item).resolve()) or root in path.parents for item in roots)


def _field(value, field):
    for key in field.split(".") if field else ():
        if not isinstance(value, dict) or key not in value:
            raise ContractError("missing acceptance field: " + field)
        value = value[key]
    return value


def verify_result(contract, result, receipt):
    if not receipt or receipt.get("invoked") is not True:
        raise ContractError("actual handler execution receipt required")
    if 'handler:' + str(receipt.get('handler', '')) not in contract['allowed_tools']:
        raise ContractError('execution receipt handler outside allowed tools')
    if receipt["elapsed_seconds"] > contract["resource_budget"]["max_seconds"]:
        raise ContractError("execution exceeded wall-clock budget")
    if contract.get('verification_mode') == 'frozen_optimization_artifact':
        output = contract['expected_outputs'][0]
        path = Path(output['path'])
        if not _within(path, contract['paths']['write']) or not path.is_file():
            raise ContractError('actual frozen optimization artifact required')
        raw = path.read_bytes()
        if not isinstance(result, dict) or hashlib.sha256(raw).hexdigest() != result.get('raw_result_sha256'):
            raise ContractError('optimization result fingerprint required')
        artifact = json.loads(raw)
        if (artifact.get('plan_sha256') != result.get('plan_sha256')
                or artifact.get('candidate_count') != 72 or artifact.get('backtest_count') != 432
                or len(artifact.get('candidates', [])) != 72
                or sum(len(c.get('folds', [])) for c in artifact['candidates']) != 432):
            raise ContractError('frozen optimization execution evidence incomplete')
    elif contract.get("verification_mode") != "handler_return":
        execution = result.get("execution", {}) if isinstance(result, dict) else {}
        if not set(contract["required_operations"]) <= set(execution.get("operations", [])):
            raise ContractError("required actual operations not evidenced")
        if "optimization" in contract["required_operations"]:
            if execution.get("evidence_kind") != "optimization" or result.get("optimization_performed") is not True:
                raise ContractError("static review/test is not actual optimization")
            if type(result.get("backtest_count")) is not int or result["backtest_count"] < 1:
                raise ContractError("optimization requires executed backtests")
            artifact_path = next(Path(o['path']) for o in contract['expected_outputs'] if o['kind'] == 'file')
            if not _within(artifact_path, contract['paths']['write']) or not artifact_path.is_file():
                raise ContractError('actual optimization artifact missing')
            raw = artifact_path.read_bytes()
            artifact = json.loads(raw)
            if (not isinstance(result.get('plan_sha256'), str) or len(result['plan_sha256']) != 64
                    or hashlib.sha256(raw).hexdigest() != result.get('raw_result_sha256')
                    or artifact.get('plan_sha256') != result['plan_sha256']
                    or artifact.get('backtest_count') != result['backtest_count']):
                raise ContractError('optimization must bind frozen plan and actual backtest artifact')
    for assertion in contract["assertions"]:
        value = _field(result, assertion["field"])
        if "equals" in assertion and (type(value) is not type(assertion["equals"]) or value != assertion["equals"]):
            raise ContractError("acceptance equality failed: " + assertion["field"])
        if "at_least" in assertion and (type(value) not in (int, float) or value < assertion["at_least"]):
            raise ContractError("acceptance lower bound failed: " + assertion["field"])
        if "not_null" in assertion and value is None:
            raise ContractError("non-null result required")
    outputs = []
    for output in contract["expected_outputs"]:
        if output["kind"] == "task_result":
            outputs.append({"kind": "task_result", "sha256": digest(result)})
            continue
        path = Path(output["path"])
        if not _within(path, contract["paths"]["write"]) or not path.is_file():
            raise ContractError("expected artifact missing or outside scope: " + str(path))
        if output["kind"] == "sqlite":
            with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
                row = db.execute(f'SELECT * FROM "{output["table"]}" WHERE "{output["key_column"]}"=?',
                                 (output["key"],)).fetchone()
            if row is None:
                raise ContractError("expected SQLite artifact missing")
            outputs.append({**output, "row_sha256": digest(list(row))})
        else:
            sha = hashlib.sha256(path.read_bytes()).hexdigest()
            if output.get("sha256") is not None and sha != output["sha256"]:
                raise ContractError("expected artifact fingerprint differs")
            outputs.append({"kind": "file", "path": str(path.resolve()), "sha256": sha})
    return {"passed": True, "receipt": receipt, "outputs": outputs,
            "assertions_checked": len(contract["assertions"])}
