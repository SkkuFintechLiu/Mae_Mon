"""Separate, consent-bound X1 review of a synthetic declarative A9 specification.

Validation and role labels are local assertions, not provider or cognitive-independence attestations.
The source-directory owner can rewrite an entire archive; local hashes only detect changes.
"""
import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path

from .data_authorization import DEFAULT_CONSENT_PATH, read_consent
from .execution import _bytes, _read, _run_lock
from .research_loop import _A9_ARTIFACT, _QUESTION, _VALIDATION_CHECKS, _audit
from .research_spec import run_research_spec
from .runtime import RuntimeFailure, _X1_REVIEW_CAPABILITY, _json
from .x1_review import _external_consent, _freeze, _raw_payload, _reviewer


_NAMES = ("task.json", "a9.json", "validation.json", "a6.json")
_LINK = re.compile(r"(?:https?://|file://|\.{2}[/\\]|(?:^|[\s\"'(])(?:/|~[/\\]|\.[/\\]))", re.I)


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _no_links(value):
    if isinstance(value, str):
        if _LINK.search(value):
            raise RuntimeFailure("X1 code review forbids links and file paths in supplied artifacts")
    elif isinstance(value, dict):
        for item in value.values():
            _no_links(item)
    elif isinstance(value, list):
        for item in value:
            _no_links(item)


def _synthetic_consent(path):
    try:
        _, consent = read_consent(path)
    except ValueError as error:
        raise RuntimeFailure('X1 synthetic consent required: ' + str(error)) from None
    if (consent['symbols'] != ['synthetic']
            or consent['license_or_permission_reference'].lower() != 'synthetic fixture only'):
        raise RuntimeFailure('X1 code review requires synthetic fixture-only consent')
    return _external_consent(path)


def _source(runtime, directory):
    root = Path(directory)
    if root.is_symlink() or not root.is_dir():
        raise RuntimeFailure("X1 code review needs a non-link artifact directory")
    raw = {name: _read(root / name) for name in _NAMES}
    try:
        task, artifact, validation, audit = (json.loads(raw[name]) for name in _NAMES)
    except (ValueError, UnicodeError):
        raise RuntimeFailure("invalid X1 code review JSON") from None
    for value in (task, artifact, validation, audit):
        _no_links(value)
    if task != _QUESTION:
        raise RuntimeFailure('X1 code review accepts only the fixed invented task')
    payload = _raw_payload(runtime, task)
    checked = run_research_spec(_A9_ARTIFACT['spec'])
    if artifact != dict(_A9_ARTIFACT, python_artifact=checked['python_artifact']):
        raise RuntimeFailure('X1 code review accepts only the fixed declarative A9 artifact')
    if (not checked['verified'] or validation != {
            'status': 'passed', 'task_sha256': _sha(raw['task.json']),
            'artifact_sha256': _sha(raw['a9.json']), 'checks': _VALIDATION_CHECKS}):
        raise RuntimeFailure('trusted validation missing or not bound to locally checked task and A9 bytes')
    if audit != _audit(checked):
        raise RuntimeFailure('X1 code review requires the fixed local audit, not model A6 assertions')
    binding = {name: _sha(raw[name]) for name in _NAMES}
    blind = {"objective": payload["objective"], "sources": payload["sources"] + [
        {"id": "validation:trusted", "content": _json(validation), "branch": "common", "frozen": True}]}
    runtime._context("X1", "review", blind)
    return binding, blind, artifact, audit


def begin_x1_code_review(runtime, artifact_directory, output, *, consent_path=DEFAULT_CONSENT_PATH):
    """Freeze blind assessment; only synthetic task and local validation reach X1."""
    consent_sha = _synthetic_consent(consent_path)
    reviewer = _reviewer(runtime)
    target = Path(artifact_directory)
    binding, blind, _, _ = _source(runtime, target)
    review_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    root = Path(output) / review_id
    root.mkdir(parents=True, exist_ok=False, mode=0o700)
    with _run_lock(root):
        metadata = {"format_version": 1, "review_id": review_id,
                    "artifact_directory": str(target.resolve()), "binding": binding,
                    "reviewer": reviewer, "consent_sha256": consent_sha,
                    "limitations": ["Synthetic and validation labels are caller assertions.",
                                    "Context isolation does not establish cognitive or provider independence."]}
        metadata_sha = _freeze(root / "review.json", metadata)
        if _synthetic_consent(consent_path) != consent_sha or _source(runtime, target)[0] != binding:
            raise RuntimeFailure("X1 code review consent or source changed before blind call")
        result = runtime.execute_review("blind", blind, _capability=_X1_REVIEW_CAPABILITY)
        runtime.validate_saved_result(result, "X1", "review", blind, review_stage="blind",
                                      _capability=_X1_REVIEW_CAPABILITY)
        if (_source(runtime, target)[0] != binding or _reviewer(runtime) != reviewer
                or _synthetic_consent(consent_path) != consent_sha
                or _read(root / "review.json") != _bytes(metadata)):
            raise RuntimeFailure("X1 code review source/configuration changed during blind call")
        blind_sha = _freeze(root / "blind.json", result)
        _freeze(root / "blind-freeze.json", {"review_id": review_id, "review_sha256": metadata_sha,
                                               "blind_sha256": blind_sha, "consent_sha256": consent_sha})
    return {"directory": str(root), "status": "blind_frozen", "connection": reviewer["connection"]}


def reveal_x1_code_review(runtime, review_directory, *, consent_path=DEFAULT_CONSENT_PATH):
    """Reveal A9 and A6 after checking the blind freeze; freeze one verdict only."""
    consent_sha = _synthetic_consent(consent_path)
    root = Path(review_directory)
    if root.is_symlink():
        raise RuntimeFailure("X1 code review directory must not be a link")
    with _run_lock(root):
        if (root / "verdict.json").exists() or (root / "verdict.json").is_symlink():
            raise RuntimeFailure("X1 code review verdict is already frozen")
        reviewer = _reviewer(runtime)
        metadata_raw, blind_raw, freeze_raw = (_read(root / name) for name in
                                               ("review.json", "blind.json", "blind-freeze.json"))
        try:
            metadata, blind_result, freeze = (json.loads(raw) for raw in (metadata_raw, blind_raw, freeze_raw))
        except (ValueError, UnicodeError):
            raise RuntimeFailure("invalid frozen X1 code review JSON") from None
        if (not isinstance(metadata, dict) or metadata.get("format_version") != 1
                or metadata.get("reviewer") != reviewer or metadata.get("consent_sha256") != consent_sha
                or not isinstance(metadata.get("binding"), dict)
                or not isinstance(metadata.get("artifact_directory"), str)
                or _bytes(freeze) != freeze_raw
                or freeze != {"review_id": metadata.get("review_id"), "review_sha256": _sha(metadata_raw),
                              "blind_sha256": _sha(blind_raw), "consent_sha256": consent_sha}):
            raise RuntimeFailure("X1 code review identity, consent or blind freeze mismatch")
        target = Path(metadata["artifact_directory"])
        if not target.is_absolute() or target.is_symlink():
            raise RuntimeFailure("invalid X1 code review source directory")
        binding, blind, artifact, audit = _source(runtime, target)
        if binding != metadata["binding"]:
            raise RuntimeFailure("X1 code review source changed after blind freeze")
        runtime.validate_saved_result(blind_result, "X1", "review", blind, review_stage="blind",
                                      _capability=_X1_REVIEW_CAPABILITY)
        reveal = {"objective": blind["objective"], "sources": blind["sources"] + [
            {"id": "review:blind", "content": _json(blind_result), "branch": "common", "frozen": True},
            {"id": "review:A9", "content": _json(artifact), "branch": "common", "frozen": True},
            {"id": "review:A6", "content": _json(audit), "branch": "common", "frozen": True}]}
        runtime._context("X1", "review", reveal)
        if _synthetic_consent(consent_path) != consent_sha or _source(runtime, target)[0] != binding:
            raise RuntimeFailure("X1 code review consent or source changed before reveal call")
        result = runtime.execute_review("reveal", reveal, _capability=_X1_REVIEW_CAPABILITY)
        runtime.validate_saved_result(result, "X1", "review", reveal, review_stage="reveal",
                                      _capability=_X1_REVIEW_CAPABILITY)
        if (_source(runtime, target)[0] != binding or _reviewer(runtime) != reviewer
                or _synthetic_consent(consent_path) != consent_sha
                or any(_read(root / name) != raw for name, raw in
                       (("review.json", metadata_raw), ("blind.json", blind_raw),
                        ("blind-freeze.json", freeze_raw)))):
            raise RuntimeFailure("X1 code review source/configuration changed during reveal call")
        verdict = {"review_id": metadata["review_id"], "binding": binding, "reviewer": reviewer,
                   "consent_sha256": consent_sha, "blind_sha256": _sha(blind_raw),
                   "verdict": result["output"]["verdict"], "result": result}
        _freeze(root / "verdict.json", verdict)
    return {"directory": str(root), "status": "completed", "verdict": verdict["verdict"],
            "connection": reviewer["connection"]}
