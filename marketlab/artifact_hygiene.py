"""Read-only artifact inventory; deletion is restricted to explicitly cleared tmp files."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
from urllib.parse import unquote, urlsplit

_CODE = {'.py', '.pyc', '.js', '.ts', '.tsx', '.jsx', '.sh', '.css', '.html'}
_TEXT = {'.md', '.txt', '.rst', '.json', '.jsonl', '.yaml', '.yml', '.toml'}
_SKIP = {'.git', 'node_modules', '__pycache__', '.venv', 'venv'}
_CLASSES = {'preserve', 'merge', 'archive', 'cleanup_candidate', 'manual_review'}


def _protected(path: str) -> bool:
    p = Path(path)
    return (p.parts[0] in {'runs', 'config', 'data'} or
            any(x in {'audit', 'audits', 'grants'} for x in p.parts) or
            p.suffix.lower() in {'.db', '.sqlite', '.sqlite3', '.wal', '.csv'} or
            p.name.lower().endswith(('.db-wal', '.db-shm', '.sqlite-wal', '.sqlite-shm', '.sqlite3-wal', '.sqlite3-shm')) or
            any(x in p.name.lower() for x in ('grant', 'audit', 'raw_result', 'plan.json', 'authorization')))


def _parent_fd(root: Path, relative: str):
    p = Path(relative)
    if p.is_absolute() or not p.parts or any(x in {'.', '..'} for x in p.parts):
        raise ValueError('expected a confined relative file path')
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for part in p.parts[:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        return fd, p.name
    except BaseException:
        os.close(fd)
        raise


def _read(root: Path, relative: str) -> bytes:
    parent, name = _parent_fd(root, relative)
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        with os.fdopen(fd, 'rb') as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise ValueError('not a regular file')
            return stream.read()
    finally:
        os.close(parent)


def resolve_reference(root, source: str, reference: str) -> dict:
    """Resolve a local URL relative to its document, without following escapes."""
    root = Path(root).resolve(strict=True)
    try:
        url = urlsplit(reference.strip().strip('<>'))
    except ValueError:
        return {'reference': reference, 'status': 'malformed'}
    if url.scheme or url.netloc:
        return {'reference': reference, 'status': 'external'}
    if not url.path:
        return {'reference': reference, 'status': 'anchor'}
    path = unquote(url.path)
    candidate = root / path.lstrip('/') if path.startswith('/') else root / Path(source).parent / path
    try:
        resolved = candidate.resolve()
        relative = resolved.relative_to(root).as_posix()
        # Even confined links are not trusted as cleanup dependencies.
        lexical = Path(os.path.abspath(candidate))
        if any(p.is_symlink() for p in [lexical, *list(lexical.parents)[:len(lexical.parts) - len(root.parts)]]):
            return {'reference': reference, 'status': 'symlink', 'target': relative}
        return {'reference': reference, 'status': 'resolved' if resolved.exists() else 'missing', 'target': relative}
    except (ValueError, OSError, RuntimeError):
        return {'reference': reference, 'status': 'escape'}


def _references(text: str):
    # shortcut: common Markdown/HTML/quoted paths only; require human dependency clearance before deletion.
    patterns = [r'\]\(\s*(<[^>]+>|[^\s)]+)', r'^\s*\[[^\]]+\]:\s*(<[^>]+>|\S+)',
                r'(?:href|src)=[\"\']([^\"\']+)', r'`([^`\n]+)`', r'[\"\']([^\"\'\n]+\.[a-zA-Z0-9]+(?:#[^\"\'\n]*)?)[\"\']']
    return sorted({m for pattern in patterns for m in re.findall(pattern, text, re.MULTILINE)})


def scan_artifacts(root, *, decisions: dict | None = None) -> dict:
    """Return JSON-safe classifications, hashes and references; never mutate files.

    decisions[path] may request merge/archive or cleanup_candidate. Cleanup requires
    confirmed_no_dependencies and confirmed_no_retention, and never overrides protection.
    """
    root = Path(root).resolve(strict=True)
    decisions = decisions or {}
    artifacts, references, errors = [], [], []
    for directory, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d not in _SKIP and not (Path(directory) / d).is_symlink())
        for name in sorted(files):
            file = Path(directory) / name
            relative = file.relative_to(root).as_posix()
            suffix = file.suffix.lower()
            if Path(relative).parts[0] == 'data':
                artifacts.append({'path': relative, 'classification': 'preserve', 'reason': 'raw_data_not_read', 'sha256': None})
                continue
            if file.is_symlink():
                artifacts.append({'path': relative, 'classification': 'manual_review', 'reason': 'symlink_not_read', 'sha256': None})
                continue
            if suffix == '.csv':
                artifacts.append({'path': relative, 'classification': 'preserve', 'reason': 'market_csv_not_read', 'sha256': None})
                continue
            try:
                # Code is read for references only, not included in the artifact inventory.
                if suffix in _CODE and suffix not in {'.py', '.js', '.ts', '.sh', '.html'}:
                    continue
                content = _read(root, relative)
                if (suffix in _TEXT or suffix in _CODE) and (not _protected(relative) or suffix == '.md'):
                    text = content.decode('utf-8', errors='replace')
                    references.extend({'source': relative, **resolve_reference(root, relative, ref)} for ref in _references(text))
                if suffix not in _CODE:
                    artifacts.append({'path': relative, 'sha256': hashlib.sha256(content).hexdigest(),
                                      'size': len(content), 'classification': 'preserve' if _protected(relative) else 'manual_review',
                                      'reason': 'retained_research_or_audit' if _protected(relative) else 'dependency_and_retention_review_required'})
            except (OSError, ValueError) as exc:
                errors.append({'path': relative, 'error': str(exc)})
    incoming = {}
    for ref in references:
        if 'target' in ref:
            incoming.setdefault(ref['target'], []).append(ref['source'])
    hashes = {}
    for item in artifacts:
        item['referenced_by'] = sorted(set(incoming.get(item['path'], [])))
        if item['sha256']:
            hashes.setdefault(item['sha256'], []).append(item['path'])
        decision = decisions.get(item['path'], {})
        requested = decision.get('classification')
        if requested is not None and requested not in _CLASSES:
            raise ValueError('unknown artifact classification')
        if item['reason'] in {'symlink_not_read', 'market_csv_not_read'} or _protected(item['path']):
            continue
        if requested in {'preserve', 'merge', 'archive', 'manual_review'}:
            item.update(classification=requested, reason='explicit_review_decision')
        elif requested == 'cleanup_candidate' and not errors and not item['referenced_by'] and decision.get('confirmed_no_dependencies') is True and decision.get('confirmed_no_retention') is True:
            item.update(classification=requested, reason='explicit_dependency_and_retention_clearance')
    for item in artifacts:
        item['duplicates'] = [p for p in hashes.get(item['sha256'], []) if p != item['path']]
    return {'mode': 'classify_only', 'root': str(root), 'artifacts': artifacts, 'references': references,
            'errors': errors, 'dependency_coverage': 'partial_static_requires_explicit_clearance', 'deleted': []}


def _registry_retention(root: Path, relative: str, inventory: dict) -> dict | None:
    """Fail closed on active work, uncertain effects and retained recovery references."""
    needles = (relative, str(root / relative))
    for item in inventory['artifacts']:
        path = item['path']
        if Path(path).suffix.lower() not in {'.db', '.sqlite', '.sqlite3'}:
            continue
        if item['sha256'] is None:
            return {'reason': 'registry_not_inspectable', 'registry': path}
        try:
            parent, name = _parent_fd(root, path)
            try:
                if not stat.S_ISREG(os.stat(name, dir_fd=parent, follow_symlinks=False).st_mode):
                    raise ValueError('registry is not a regular file')
                db = sqlite3.connect((root / path).as_uri() + '?mode=ro', uri=True, timeout=1)
                try:
                    db.execute('PRAGMA query_only=ON')
                    db.execute('PRAGMA trusted_schema=OFF')
                    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                    if 'execution_effects' in tables:
                        if db.execute("SELECT 1 FROM execution_effects WHERE state IS NULL OR state != 'done' LIMIT 1").fetchone():
                            return {'reason': 'uncertain_execution_effect', 'registry': path}
                    for table in ('research_tasks', 'tasks'):
                        if table not in tables:
                            continue
                        columns = {row[1] for row in db.execute(f'PRAGMA table_info({table})')}
                        if not {'status', 'payload'} <= columns:
                            raise ValueError('unrecognized task registry schema')
                        fields = ['status'] + [c for c in ('payload', 'checkpoint', 'execution_contract', 'result', 'verification') if c in columns]
                        for row in db.execute(f"SELECT {','.join(fields)} FROM {table}"):
                            status = str(row[0]).lower()
                            if status in {'running', 'claimed', 'leased', 'in_progress'}:
                                return {'reason': 'active_registry_task', 'registry': path}
                            if status not in {'ready', 'pending', 'queued', 'blocked', 'completed', 'succeeded', 'done', 'failed', 'cancelled', 'canceled', 'paused', 'retry', 'skipped'}:
                                return {'reason': 'unknown_registry_task_state', 'registry': path}
                            for value in row[1:]:
                                if value is None:
                                    continue
                                parsed = json.loads(value)
                                # JSON normalization also unescapes slash/unicode spellings of retained paths.
                                text = json.dumps(parsed, ensure_ascii=False)
                                if any(needle in text for needle in needles):
                                    return {'reason': 'registry_recovery_reference', 'registry': path}
                finally:
                    db.close()
            finally:
                os.close(parent)
        except (OSError, ValueError, TypeError, sqlite3.Error) as exc:
            return {'reason': 'registry_inspection_failed', 'registry': path, 'error': str(exc)}
    return None


def cleanup_temporary(root, relative_path: str, *, confirmed_no_dependencies=False,
                      confirmed_no_retention=False, expected_sha256=None, dry_run=True) -> dict:
    """Delete at most one reviewed regular file under root/tmp; default is dry-run."""
    root = Path(root).resolve(strict=True)
    p = Path(relative_path)
    result = {'path': relative_path, 'deleted': False, 'status': 'refused'}
    if (not p.parts or p.parts[0] != 'tmp' or _protected(relative_path) or
            confirmed_no_dependencies is not True or confirmed_no_retention is not True or not expected_sha256):
        return result
    if p.is_absolute() or '..' in p.parts:
        return result
    inventory = scan_artifacts(root)
    if inventory['errors'] or any(ref.get('target') == p.as_posix() for ref in inventory['references']):
        return {**result, 'reason': 'incoming_reference_or_incomplete_scan'}
    retained = _registry_retention(root, p.as_posix(), inventory)
    if retained:
        return {**result, **retained}
    try:
        parent, name = _parent_fd(root, relative_path)
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
            with os.fdopen(fd, 'rb') as stream:
                before = os.fstat(stream.fileno())
                if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
                    return result
                digest = hashlib.sha256(stream.read()).hexdigest()
            now = os.stat(name, dir_fd=parent, follow_symlinks=False)
            if digest != expected_sha256 or (before.st_dev, before.st_ino, before.st_mtime_ns, before.st_size) != (now.st_dev, now.st_ino, now.st_mtime_ns, now.st_size):
                return result
            if not dry_run:
                os.unlink(name, dir_fd=parent)
            return {**result, 'status': 'dry_run' if dry_run else 'deleted', 'deleted': not dry_run}
        finally:
            os.close(parent)
    except (OSError, ValueError) as exc:
        return {**result, 'error': str(exc)}


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root')
    print(json.dumps(scan_artifacts(parser.parse_args().root), ensure_ascii=False))
