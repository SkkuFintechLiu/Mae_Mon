"""Two fresh X1 contexts, with a durable blind freeze before authored opinions are revealed.

Local hashes detect changed artifacts, not a malicious owner rewriting the whole archive.
Identity and source-provenance labels are caller assertions, not endpoint attestations.
"""
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from .data_authorization import DEFAULT_CONSENT_PATH, read_consent
from .execution import _atomic_json, _bytes, _read, _run_lock
from .runtime import ROLE_PURPOSES, RuntimeFailure, _X1_REVIEW_CAPABILITY, _digest, _json


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _external_consent(path):
    try:
        raw, consent = read_consent(path)
    except ValueError as error:
        raise RuntimeFailure("X1 external model processing consent required: " + str(error)) from None
    if (consent.get("external_model_processing") is not True
            or "isolated_x1_review" not in consent.get("permitted_purposes", [])):
        raise RuntimeFailure("X1 consent requires external_model_processing: true and isolated_x1_review purpose")
    # Synthetic fixtures may only attest synthetic symbols; attested real data needs the real grant.
    if _synthetic_consent(consent) and any(not str(s).startswith("synthetic") for s in consent["symbols"]):
        raise RuntimeFailure("synthetic X1 consent cannot cover real symbols")
    return _sha(raw)


def _synthetic_consent(consent):
    return "synthetic" in consent["license_or_permission_reference"].lower()


def _reviewer(runtime):
    connection = runtime._connection("X1")
    if connection not in {"same_model_isolated_unverified", "configured_external_unverified"}:
        raise RuntimeFailure("X1 review unavailable: " + connection)
    config = runtime.configs["X1"]
    return {"identity": config.identity, "model": config.model, "connection": connection,
            "config_sha256": _digest({"url": config.base_url, "model": config.model,
                                       "identity": config.identity, "key": config.api_key})}


def _raw_payload(runtime, payload):
    context = runtime._context("X1", "review", payload)
    sources = context["sources"]
    if not sources or len(sources) > 87:
        raise RuntimeFailure("blind review needs 1 to 87 raw frozen evidence sources")
    for source in sources:
        sid = source["id"].lower()
        if (source["branch"] != "common" or not source["frozen"]
                or sid in {r.lower() for r in ROLE_PURPOSES}
                or sid.startswith(("runtime:", "review:", "agent:", "author:", "audit:"))
                or any(sid.startswith(r.lower() + ":") for r in ROLE_PURPOSES)):
            raise RuntimeFailure("blind review accepts raw common frozen evidence only, not agent artifacts")
    return {"objective": payload["objective"], "sources": sources}


def _target(runtime, root):
    raw = _read(root / "run.json")
    state = json.loads(raw)
    plan = runtime.pipeline_plan("study")
    if (not isinstance(state, dict) or state.get("format_version") != 1
            or state.get("command") != "pipeline" or state.get("kind") != "study"
            or state.get("status") != "completed" or state.get("include_external") is not False
            or state.get("plan") != plan or not isinstance(state.get("run_id"), str)
            or not state["run_id"] or not isinstance(state.get("completed_steps"), list)
            or len(state["completed_steps"]) != len(plan)):
        raise RuntimeFailure("X1 requires a completed internal study run with the exact pipeline receipts")
    input_raw = _read(root / "input.json")
    if _sha(input_raw) != state.get("input_sha256"):
        raise RuntimeFailure("review target input hash mismatch")
    payload = _raw_payload(runtime, json.loads(input_raw))
    files = []
    for index, (role, entry) in enumerate(zip(plan, state["completed_steps"])):
        name = f"{index + 1:02d}-{role}.json"
        content = _read(root / name)
        if entry != {"role": role, "file": name, "sha256": _sha(content)}:
            raise RuntimeFailure("review target step IDs or hashes mismatch")
        files.append(content)
    # Validate the complete prefix locally, never forwarding its opinions to the blind context.
    results = [json.loads(content) for content in files]
    expected = runtime.run_pipeline("study", payload, completed_results=results)
    result_raw = _read(root / "result.json")
    if json.loads(result_raw) != expected:
        raise RuntimeFailure("review target aggregate does not match its step receipts")
    binding = {"run_id": state["run_id"], "run_sha256": _sha(raw),
               "input_sha256": _sha(input_raw), "evidence_sha256": _digest(payload["sources"]),
               "source_hashes": {s["id"]: _digest(s) for s in payload["sources"]},
               "steps": state["completed_steps"], "result_sha256": _sha(result_raw)}
    return binding, payload, files


def _freeze(path, value):
    # Callers hold the review-directory lock; no workflow operation overwrites frozen artifacts.
    if path.exists() or path.is_symlink():
        raise RuntimeFailure("refusing to overwrite a frozen X1 artifact")
    digest = _atomic_json(path, value)
    path.chmod(0o400)
    return digest


def begin_x1_review(runtime, run_directory, output, *, consent_path=DEFAULT_CONSENT_PATH):
    """Freeze a consent-bound assessment of raw input, never the internal agent opinions."""
    consent_sha = _external_consent(consent_path)
    reviewer = _reviewer(runtime)
    target = Path(run_directory).resolve()
    binding, payload, _ = _target(runtime, target)
    review_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    root = Path(output) / review_id
    root.mkdir(parents=True, exist_ok=False, mode=0o700)
    with _run_lock(root):
        metadata = {"format_version": 1, "review_id": review_id, "run_directory": str(target),
                    "binding": binding, "reviewer": reviewer, "consent_sha256": consent_sha,
                    "limitations": ["Identity is a local label, not an endpoint-verified role.",
                                    "Raw/frozen source labels do not prove semantic provenance.",
                                    "Context isolation does not establish independent models or providers."]}
        metadata_sha = _freeze(root / "review.json", metadata)
        if _external_consent(consent_path) != consent_sha:
            raise RuntimeFailure("X1 consent changed before blind review")
        result = runtime.execute_review("blind", payload, _capability=_X1_REVIEW_CAPABILITY)
        runtime.validate_saved_result(result, "X1", "review", payload, review_stage="blind", _capability=_X1_REVIEW_CAPABILITY)
        # Recheck target/config after the paid call; never freeze against changed inputs.
        if (_target(runtime, target)[0] != binding or _reviewer(runtime) != reviewer
                or _external_consent(consent_path) != consent_sha):
            raise RuntimeFailure("review target or X1 configuration changed during blind review")
        blind_sha = _freeze(root / "blind.json", result)
        _freeze(root / "blind-freeze.json", {"review_id": review_id, "run_id": binding["run_id"],
                                            "review_sha256": metadata_sha, "blind_sha256": blind_sha,
                                             "consent_sha256": consent_sha})
    return {"directory": str(root), "run_id": binding["run_id"], "status": "blind_frozen",
            "connection": reviewer["connection"]}


def reveal_x1_review(runtime, review_directory, *, consent_path=DEFAULT_CONSENT_PATH):
    """Reveal bound A1/A6 artifacts only after blind freeze; every verdict is append-only."""
    consent_sha = _external_consent(consent_path)
    root = Path(review_directory)
    with _run_lock(root):
        if (root / "verdict.json").exists() or (root / "verdict.json").is_symlink():
            raise RuntimeFailure("X1 verdict is already frozen; no overwrite or rerun is allowed")
        reviewer = _reviewer(runtime)
        metadata_raw = _read(root / "review.json")
        metadata = json.loads(metadata_raw)
        freeze_raw = _read(root / "blind-freeze.json")
        freeze = json.loads(freeze_raw)
        blind_raw = _read(root / "blind.json")
        if (not isinstance(metadata, dict) or metadata.get("format_version") != 1
                or not isinstance(metadata.get("binding"), dict)
                or metadata.get("consent_sha256") != consent_sha
                or _bytes(freeze) != freeze_raw or metadata.get("reviewer") != reviewer
                or freeze != {"review_id": metadata.get("review_id"),
                              "run_id": metadata.get("binding", {}).get("run_id"),
                              "review_sha256": _sha(metadata_raw), "blind_sha256": _sha(blind_raw),
                               "consent_sha256": consent_sha}):
            raise RuntimeFailure("X1 identity/configuration, consent or blind freeze hashes mismatch")
        target = Path(metadata["run_directory"])
        binding, payload, files = _target(runtime, target)
        if binding != metadata["binding"]:
            raise RuntimeFailure("review run IDs, evidence or artifact hashes changed after blind freeze")
        blind = json.loads(blind_raw)
        runtime.validate_saved_result(blind, "X1", "review", payload, review_stage="blind", _capability=_X1_REVIEW_CAPABILITY)
        results = [json.loads(raw) for raw in files]
        sources = list(payload["sources"])
        for sid, result in (("review:blind", blind), ("review:author", results[1]), ("review:A6", results[2])):
            sources.append({"id": sid, "content": _json(result), "branch": "common", "frozen": True})
        reveal_payload = {"objective": payload["objective"], "sources": sources}
        if _external_consent(consent_path) != consent_sha:
            raise RuntimeFailure("X1 consent changed before reveal")
        result = runtime.execute_review("reveal", reveal_payload, _capability=_X1_REVIEW_CAPABILITY)
        runtime.validate_saved_result(result, "X1", "review", reveal_payload, review_stage="reveal", _capability=_X1_REVIEW_CAPABILITY)
        if (_target(runtime, target)[0] != binding or _reviewer(runtime) != reviewer
                or _read(root / "review.json") != metadata_raw or _read(root / "blind.json") != blind_raw
                or _read(root / "blind-freeze.json") != freeze_raw
                or _external_consent(consent_path) != consent_sha):
            raise RuntimeFailure("X1 review artifacts changed during reveal")
        verdict = {"review_id": metadata["review_id"], "run_id": binding["run_id"],
                   "verdict": result["output"]["verdict"], "binding": binding,
                   "reviewer": reviewer, "blind_sha256": _sha(blind_raw),
                   "consent_sha256": consent_sha, "result": result}
        _freeze(root / "verdict.json", verdict)
    return {"directory": str(root), "run_id": binding["run_id"], "status": "completed",
            "verdict": verdict["verdict"], "connection": reviewer["connection"]}
