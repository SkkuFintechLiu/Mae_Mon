"""Explicit persistent storage; historical databases are copied, never opened for writing."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = ROOT / "config/storage.json"


class StorageError(RuntimeError):
    pass


def _json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise StorageError(f"storage configuration/manifest unavailable: {path}") from exc


def _save(path, value):
    path = Path(path)
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    with temporary.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, sort_keys=True, indent=2, allow_nan=False)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)
    _sync_directory(path.parent)


def _sync_directory(path):
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _hash(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _open(path, mode="ro", **kwargs):
    return sqlite3.connect(Path(path).resolve().as_uri() + "?mode=" + mode, uri=True, **kwargs)


def _logical_hash(path):
    with closing(_open(path)) as db:
        return hashlib.sha256("\n".join(db.iterdump()).encode()).hexdigest()


def _inspect(path):
    try:
        with closing(_open(path)) as db:
            result = db.execute("PRAGMA integrity_check").fetchall()
            if result != [("ok",)]:
                raise StorageError(f"database integrity failed: {path}: {result}")
            tables = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
            counts = {table: db.execute('SELECT COUNT(*) FROM "' + table.replace('"', '""') + '"').fetchone()[0]
                      for table in tables}
            return {"integrity": "ok", "counts": counts}
    except sqlite3.Error as exc:
        raise StorageError(f"database missing or corrupt: {path}") from exc


def _copy_database(source, destination):
    destination = Path(destination)
    if destination.exists():
        raise StorageError(f"refusing to overwrite database: {destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with closing(_open(source)) as original, closing(sqlite3.connect(destination)) as copied:
        original.backup(copied)
    return _inspect(destination)


class StorageManager:
    def __init__(self, config_path=None):
        self.config_path = Path(config_path or DEFAULT_CONFIG).resolve()
        config = _json(self.config_path)
        if not isinstance(config, dict) or config.get("schema_version") != 1:
            raise StorageError("unsupported storage configuration")
        self.config = config
        for key in ("source_root", "state_root", "backup_root", "inventory_path"):
            if not isinstance(config.get(key), str) or not Path(config[key]).is_absolute():
                raise StorageError("storage paths must be explicitly absolute: " + key)
        if not isinstance(config.get("project_id"), str) or not config["project_id"]:
            raise StorageError("storage project_id required")
        namespace = config.get("active_namespace")
        if not isinstance(namespace, str) or Path(namespace).name != namespace or namespace in {"", ".", ".."}:
            raise StorageError("invalid active storage namespace")
        interval = config.get("backup_interval_seconds", 3600)
        if type(interval) is not int or interval < 1:
            raise StorageError("positive backup interval required")
        self.source_root = Path(config["source_root"]).resolve()
        self.root = Path(config["state_root"]).resolve()
        self.backup_root = Path(config["backup_root"]).resolve()
        runs = self.source_root / "runs"
        if (self.source_root.is_relative_to(self.root) or self.source_root.is_relative_to(self.backup_root)
                or self.root.is_relative_to(runs) or self.backup_root.is_relative_to(runs)
                or self.root.is_relative_to(self.backup_root) or self.backup_root.is_relative_to(self.root)
                or not Path(config["inventory_path"]).resolve().is_relative_to(self.backup_root)):
            raise StorageError("source, persistent state and backups must not overlap")
        self.state = self.root / namespace
        self.queue_path = self.state / "queue.sqlite3"
        self.memory_path = self.state / "memory.sqlite3"
        self.manifest_path = self.root / "storage-manifest.json"

    def _manifest(self):
        manifest = _json(self.manifest_path)
        if (not isinstance(manifest, dict) or manifest.get("schema_version") != 1
                or manifest.get("project_id") != self.config["project_id"]
                or manifest.get("state_root") != str(self.root)
                or not isinstance(manifest.get("created_at"), str)
                or not isinstance(manifest.get("databases"), list) or not manifest["databases"]
                or not isinstance(manifest.get("artifacts"), list)):
            raise StorageError("storage manifest identity mismatch or incomplete migration")
        for entry in manifest["databases"]:
            required = {"source", "relative_source", "destination", "required_tables", "initial_counts", "snapshot_sha256"}
            if (not isinstance(entry, dict) or not required <= entry.keys()
                    or not isinstance(entry["destination"], str)
                    or not Path(entry["destination"]).is_absolute()
                    or not Path(entry["destination"]).resolve().is_relative_to(self.root)
                    or not isinstance(entry["required_tables"], list) or not entry["required_tables"]
                    or not isinstance(entry["initial_counts"], dict)
                    or set(entry["required_tables"]) != entry["initial_counts"].keys()
                    or any(type(count) is not int or count < 0 for count in entry["initial_counts"].values())):
                raise StorageError("invalid database manifest or path escapes persistent state")
        for artifact in manifest["artifacts"]:
            if (not isinstance(artifact, dict) or not {"path", "sha256", "source"} <= artifact.keys()
                    or not isinstance(artifact["path"], str) or not Path(artifact["path"]).is_absolute()
                    or not Path(artifact["path"]).resolve().is_relative_to(self.root)):
                raise StorageError("invalid artifact manifest")
        return manifest

    def _destination(self, relative):
        if relative.parent == Path(self.config["active_namespace"]):
            return self.state / relative.name
        return self.root / "history/databases" / relative

    def _relative_source(self, path):
        path = Path(os.path.abspath(path))
        try:
            return path.relative_to(self.source_root / "runs")
        except ValueError:
            pass
        # A worktree shares state only when its checked-in configuration declares the same identity.
        for parent in path.parents:
            candidate = parent / "config/storage.json"
            if candidate.is_file() and path.is_relative_to(parent / "runs"):
                config = _json(candidate)
                if (config.get("project_id") == self.config["project_id"]
                        and config.get("state_root") == self.config["state_root"]):
                    return path.relative_to(parent / "runs")
                raise StorageError("project runs path has incompatible persistent storage identity")
        return None

    def database_path(self, path):
        declared = Path(os.path.abspath(path))
        path = declared.resolve()
        if declared.is_relative_to(self.root) and not path.is_relative_to(self.root):
            raise StorageError("persistent database symlink escapes configured state")
        relative = self._relative_source(declared)
        if relative is None:
            relative = self._relative_source(path)
        if relative is not None:
            manifest = self._manifest()
            match = next((entry for entry in manifest["databases"] if entry["relative_source"] == relative.as_posix()), None)
            if not match:
                raise StorageError("historical database is not in the migration manifest: " + str(path))
            return Path(match["destination"])
        if path.is_relative_to(self.root):
            manifest = self._manifest()
            if not any(Path(entry["destination"]) == path for entry in manifest["databases"]):
                raise StorageError("unregistered persistent database: " + str(path))
        return path

    def migrate(self):
        """Explicit first initialization from the verified pre-migration SQLite snapshots."""
        if self.manifest_path.exists():
            return self.verify()
        if self.root.exists() and any(self.root.iterdir()):
            raise StorageError("state exists without a valid manifest; restore or reconcile explicitly")
        inventory = _json(self.config["inventory_path"])
        if not isinstance(inventory, list) or not inventory:
            raise StorageError("verified source inventory required")
        self.root.parent.mkdir(parents=True, exist_ok=True)
        staging = self.root.with_name(self.root.name + ".migrating-" + uuid.uuid4().hex)
        staging.mkdir()
        databases, artifacts = [], []
        seen = set()
        for record in inventory:
            source = Path(record["source"]).resolve()
            try:
                relative = source.relative_to(self.source_root / "runs")
            except ValueError as exc:
                raise StorageError("source inventory outside declared project") from exc
            if relative in seen:
                raise StorageError("duplicate source inventory entry")
            seen.add(relative)
            destination = self._destination(relative)
            snapshot = Path(record["backup"]).resolve()
            if not snapshot.is_relative_to(self.backup_root):
                raise StorageError("source snapshot outside configured backup root")
            if (record.get("integrity") != "ok" or _inspect(snapshot)["counts"] != record["counts"]
                    or not isinstance(record.get("logical_sha256"), str)
                    or _logical_hash(snapshot) != record["logical_sha256"]):
                raise StorageError("source snapshot differs from verified inventory")
            copied_path = staging / destination.relative_to(self.root)
            copied = _copy_database(snapshot, copied_path)
            if copied["counts"] != record["counts"] or _logical_hash(copied_path) != record["logical_sha256"]:
                raise StorageError("migrated database contents differ")
            databases.append({"source": str(source), "relative_source": relative.as_posix(),
                              "destination": str(destination), "required_tables": sorted(record["counts"]),
                              "initial_counts": copied["counts"], "snapshot_sha256": _hash(snapshot)})
        runs = self.source_root / "runs"
        if not runs.is_dir():
            raise StorageError("original artifacts unavailable for initial migration")
        namespaces = sorted({Path(entry["relative_source"]).parent for entry in databases},
                            key=lambda item: len(item.parts), reverse=True)
        for source in sorted(runs.rglob("*")):
            if not source.is_file() or source.suffix.lower() in {".md", ".sqlite", ".sqlite3", ".db"}:
                continue
            if source.name.endswith(("-wal", "-shm", "-journal")):
                continue
            if source.is_symlink():
                raise StorageError("artifact symlink requires explicit review: " + str(source))
            relative = source.relative_to(runs)
            destination = self.root / "history/artifacts" / relative
            target = staging / destination.relative_to(self.root)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
            with target.open("rb") as copied_file:
                os.fsync(copied_file.fileno())
            sha = _hash(source)
            if _hash(target) != sha:
                raise StorageError("artifact copy fingerprint mismatch")
            artifacts.append({"path": str(destination), "sha256": sha, "source": str(source)})
            namespace = next((parent for parent in namespaces if relative.is_relative_to(parent)), None)
            if namespace is not None:
                local = self._destination(namespace / "placeholder.sqlite3").parent / relative.relative_to(namespace)
                active = staging / local.relative_to(self.root)
                active.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(target, active)
                with active.open("rb") as copied_file:
                    os.fsync(copied_file.fileno())
                if (source.name in {"plan.json", "authorization.json", "data_access_consent.json", "raw_result.json"}
                        or source.name.endswith(("_plan.json", "_freeze.json"))):
                    artifacts.append({"path": str(local), "sha256": sha, "source": str(source)})
        manifest = {"schema_version": 1, "project_id": self.config["project_id"], "state_root": str(self.root),
                    "created_at": datetime.now(timezone.utc).isoformat(), "databases": databases, "artifacts": artifacts}
        if not all(any(Path(e["destination"]) == path for e in databases) for path in (self.queue_path, self.memory_path)):
            raise StorageError("active registry and memory are absent from inventory")
        _save(staging / "storage-manifest.json", manifest)
        for directory in sorted((path for path in staging.rglob("*") if path.is_dir()),
                                key=lambda path: len(path.parts), reverse=True):
            _sync_directory(directory)
        _sync_directory(staging)
        if self.root.exists():
            if any(self.root.iterdir()):
                raise StorageError("state changed while migration was running")
            self.root.rmdir()
        os.rename(staging, self.root)
        _sync_directory(self.root.parent)
        return self.verify()

    def verify(self):
        manifest = self._manifest()
        results = []
        for entry in manifest["databases"]:
            result = _inspect(entry["destination"])
            self._validate_counts(entry, result)
            results.append({"path": entry["destination"], **result})
        for artifact in manifest["artifacts"]:
            path = Path(artifact["path"])
            if not path.resolve().is_relative_to(self.root) or not path.is_file() or _hash(path) != artifact["sha256"]:
                raise StorageError("frozen artifact missing or changed: " + str(path))
        return {"project_id": self.config["project_id"], "state": str(self.state), "databases": results,
                "artifact_count": len(manifest["artifacts"]), "integrity": "ok"}

    @staticmethod
    def _validate_counts(entry, result):
        if not set(entry["required_tables"]) <= result["counts"].keys():
            raise StorageError("persistent database lost required tables: " + entry["destination"])
        if any(result["counts"][table] < initial for table, initial in entry["initial_counts"].items()):
            raise StorageError("persistent database lost historical rows: " + entry["destination"])

    def _check_database(self, path):
        manifest = self._manifest()
        entry = next((e for e in manifest["databases"] if Path(e["destination"]) == Path(path)), None)
        if entry is None:
            raise StorageError("unregistered persistent database")
        result = _inspect(path)
        self._validate_counts(entry, result)
        return result

    def backup(self, path=None):
        """A forced, independently verified SQLite backup; never overwrites prior evidence."""
        manifest = self._manifest()
        paths = [self.database_path(path)] if path is not None else [Path(e["destination"]) for e in manifest["databases"]]
        directory = self.backup_root / (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ") + "-" + uuid.uuid4().hex[:8])
        records = []
        for source in paths:
            before = self._check_database(source)
            destination = directory / source.relative_to(self.root)
            result = _copy_database(source, destination)
            if before["counts"] != result["counts"]:
                raise StorageError("backup counts changed; retry from a quiescent writer")
            records.append({"source": str(source), "backup": str(destination), **result, "sha256": _hash(destination)})
        _save(directory / "inventory.json", records)
        for source in paths:
            _save(self._backup_marker(source), {"at": time.time()})
        return {"directory": str(directory), "databases": records, "integrity": "ok"}

    def _backup_marker(self, path):
        return self.root / (".last-backup-" + hashlib.sha256(str(path).encode()).hexdigest()[:16] + ".json")

    def _after_write(self, path):
        self._check_database(path)
        marker = self._backup_marker(path)
        last = _json(marker)["at"] if marker.is_file() else 0
        if time.time() - last >= self.config.get("backup_interval_seconds", 3600):
            self.backup(path)


class _ManagedConnection(sqlite3.Connection):
    def _changed(self):
        return (self.total_changes != self._changes or
                super().execute("PRAGMA schema_version").fetchone()[0] != self._schema)

    def _verified(self):
        if self._manager is not None and not self.in_transaction and self._changed():
            self._manager._after_write(self._path)
            self._changes = self.total_changes
            self._schema = super().execute("PRAGMA schema_version").fetchone()[0]

    def commit(self):
        super().commit()
        self._verified()

    def __exit__(self, *args):
        result = super().__exit__(*args)
        self._verified()
        return result

    def close(self):
        if getattr(self, "_closed", False):
            return
        try:
            self._verified()
        finally:
            self._closed = True
            super().close()


def database_path(path, *, config_path=None):
    return StorageManager(config_path).database_path(path)


def archive_database_path(path, *, config_path=None):
    """New project run archives share the initialized Registry, never create a runs database."""
    manager = StorageManager(config_path)
    declared = Path(os.path.abspath(path))
    relative = manager._relative_source(declared)
    if relative is None:
        relative = manager._relative_source(declared.resolve())
    if relative is not None and not declared.exists() and not declared.is_symlink():
        manifest = manager._manifest()
        if not any(entry["relative_source"] == relative.as_posix() for entry in manifest["databases"]):
            manager._check_database(manager.queue_path)
            return manager.queue_path
    return manager.database_path(path)


def connect_database(path, *, mode=None, config_path=None, **kwargs):
    manager = StorageManager(config_path)
    path = manager.database_path(path)
    managed = path.is_relative_to(manager.root)
    if not managed:
        if mode is None:
            return sqlite3.connect(path, **kwargs)
        return _open(path, mode=mode, **kwargs)
    if mode not in (None, "ro", "rw"):
        raise StorageError("persistent databases cannot be implicitly created")
    manager._check_database(path)
    if "factory" in kwargs or kwargs.pop("uri", False):
        raise StorageError("persistent connection factory and URI are controlled by storage")
    db = _open(path, mode=mode or "rw", factory=_ManagedConnection, **kwargs)
    db._manager, db._path = None, path
    db._changes = db.total_changes
    db._schema = db.execute("PRAGMA schema_version").fetchone()[0]
    try:
        if mode != "ro":
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=FULL")
            db._manager = manager
        return db
    except BaseException:
        db.close()
        raise
