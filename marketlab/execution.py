"""Durable per-call research checkpoints; resumption never replays saved successes."""
import fcntl
import hashlib
import json
import os
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .runtime import RuntimeFailure


def _bytes(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False).encode("utf-8")


def _atomic_json(path, value):
    raw = _bytes(value)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(temporary, path)
            directory = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            temporary.unlink(missing_ok=True)
    return hashlib.sha256(raw).hexdigest()


@contextmanager
def _run_lock(root):
    # A kernel lock survives neither crashes nor process exit, unlike a lockfile sentinel.
    descriptor = os.open(root / ".run.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeFailure("saved run is already being executed") from None
        yield
    finally:
        os.close(descriptor)


def _read(path):
    if path.is_symlink():
        raise RuntimeFailure("saved run files must not be symbolic links")
    return path.read_bytes()


def _saved_steps(root, state):
    entries = state.get("completed_steps")
    plan = state["plan"]
    if not isinstance(entries, list) or len(entries) > len(plan):
        raise RuntimeFailure("invalid saved step prefix")
    results, recovered = [], []
    for index, role in enumerate(plan):
        name = f"{index + 1:02d}-{role}.json"
        path = root / name
        if index >= len(entries) and not path.exists():
            # A gap is not a valid prefix, even when later files happen to exist.
            if any((root / f"{j + 1:02d}-{r}.json").exists() for j, r in enumerate(plan) if j > index):
                raise RuntimeFailure("saved steps are not a contiguous prefix")
            break
        raw = _read(path)
        entry = {"role": role, "file": name, "sha256": hashlib.sha256(raw).hexdigest()}
        if index < len(entries) and entries[index] != entry:
            raise RuntimeFailure("saved step file or hash mismatch")
        results.append(json.loads(raw))
        recovered.append(entry)
    return results, recovered


def _continue(runtime, root, state, payload):
    results, entries = _saved_steps(root, state)
    state.update(status="running")
    state.pop("error_type", None)
    _atomic_json(root / "run.json", state)

    # shortcut: crashes before durable receipt may require replay; upgrade with provider idempotency support.
    def checkpoint(result):
        index = len(entries)
        if (index >= len(state["plan"]) or result.get("role") != state["plan"][index]
                or result.get("status") != "completed"):
            raise RuntimeFailure("result does not match next pipeline step")
        name = f"{index + 1:02d}-{result['role']}.json"
        path = root / name
        if path.exists() or path.is_symlink():
            raise RuntimeFailure("refusing to overwrite saved model output")
        digest = _atomic_json(path, result)
        entries.append({"role": result["role"], "file": name, "sha256": digest})
        state["completed_steps"] = list(entries)
        _atomic_json(root / "run.json", state)

    try:
        if state["command"] == "pipeline":
            result = runtime.run_pipeline(state["kind"], payload, include_external=state["include_external"],
                                          completed_results=results, on_result=checkpoint)
        else:
            if results:
                runtime.validate_saved_result(results[0], state["role"], state["kind"], payload)
                result = results[0]
            else:
                result = runtime.execute(state["role"], state["kind"], payload)
                checkpoint(result)
        _atomic_json(root / "result.json", result)
        state.update(status="completed", completed_steps=list(entries))
    except Exception as error:
        # Never serialize arbitrary exception bodies or provider credentials.
        state.update(status="failed", error_type=type(error).__name__)
        _atomic_json(root / "run.json", state)
        raise
    _atomic_json(root / "run.json", state)
    return {"directory": str(root), "status": state["status"], "completed_steps": state["completed_steps"]}


def execute_and_save(runtime, command, kind, payload, output, *, role=None, include_external=False):
    if command not in {"pipeline", "run-agent"} or type(include_external) is not bool:
        raise RuntimeFailure("invalid saved execution command")
    if role == "X1":
        raise RuntimeFailure("direct X1 execution is disabled; use the staged X1 workflow")
    if command == "pipeline":
        plan = runtime.pipeline_plan(kind, include_external=include_external)
    else:
        runtime._context(role, kind, payload)
        if include_external:
            raise RuntimeFailure("external review is a pipeline option")
        plan = [role]
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    root = Path(output) / run_id
    root.mkdir(parents=True, exist_ok=False, mode=0o700)
    with _run_lock(root):
        digest = _atomic_json(root / "input.json", payload)
        state = {"format_version": 1, "run_id": run_id, "command": command, "kind": kind, "role": role,
                 "include_external": include_external, "plan": plan, "input_sha256": digest,
                 "status": "running", "completed_steps": []}
        _atomic_json(root / "run.json", state)
        return _continue(runtime, root, state, payload)


def _resume_state(runtime, root):
    state = json.loads(_read(root / "run.json"))
    if (not isinstance(state, dict) or state.get("format_version") != 1
            or state.get("status") not in {"running", "failed"}
            or state.get("command") not in {"pipeline", "run-agent"}
            or type(state.get("include_external")) is not bool):
        raise RuntimeFailure("saved run is completed or has unsupported metadata")
    if state.get("role") == "X1" or isinstance(state.get("plan"), list) and "X1" in state["plan"]:
        raise RuntimeFailure("direct X1 execution/append is disabled; use the staged X1 workflow")
    if state["command"] == "pipeline":
        plan = runtime.pipeline_plan(state.get("kind"), include_external=state["include_external"])
    else:
        if state["include_external"]:
            raise RuntimeFailure("invalid saved single-role plan")
        plan = [state.get("role")]
    if state.get("plan") != plan:
        raise RuntimeFailure("saved pipeline plan has changed")
    return state


def resume_saved_run(runtime, directory):
    """Resume an incomplete local run, rejecting corruption, concurrent use and completed runs."""
    root = Path(directory)
    # Reject legacy X1 paths without even creating the lockfile, then recheck under lock.
    _resume_state(runtime, root)
    with _run_lock(root):
        state = _resume_state(runtime, root)
        raw = _read(root / "input.json")
        if hashlib.sha256(raw).hexdigest() != state.get("input_sha256"):
            raise RuntimeFailure("saved input hash mismatch")
        payload = json.loads(raw)
        return _continue(runtime, root, state, payload)
