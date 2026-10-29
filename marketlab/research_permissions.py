"""Task-level fail-closed permission checks for offline autonomous ETF research."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import date, datetime, timezone
import hashlib
import json
from pathlib import Path

from .data_authorization import check_data_access, read_consent
from .storage import StorageError, StorageManager, connect_database, database_path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_GRANT = ROOT / "config/research_authorization.autonomous_v1.json"
DEFAULT_CONSENT = ROOT / "config/data_access_consent.baostock_etf_research.json"
DEFAULT_LEDGER = ROOT / "runs/autonomous_strategy_optimization_v4_20261025/queue.sqlite3"


def _day(value):
    try:
        if isinstance(value, str) and date.fromisoformat(value).isoformat() == value:
            return value
    except ValueError:
        pass
    raise ValueError("authorization requires ISO YYYY-MM-DD dates")


def _windows(windows):
    if not isinstance(windows, list) or not windows:
        raise ValueError("authorization requires nonempty windows")
    for window in windows:
        if (not isinstance(window, list) or len(window) != 2
                or _day(window[0]) > _day(window[1])):
            raise ValueError("authorization requires ordered date windows")
    return windows


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


class AuthorizationLedger:
    """Operator assertions only; never substitutes for Harness, OS or provider permission."""

    def __init__(self, path: str | Path, *, require_existing: bool = False):
        self.path = Path(path)
        self.require_existing = require_existing
        with self._connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS authorization_ledger (
                authorization_id TEXT PRIMARY KEY, document TEXT NOT NULL,
                revoked_reason TEXT, version INTEGER NOT NULL DEFAULT 1)""")

    @contextmanager
    def _connect(self):
        db = connect_database(self.path, mode="rw" if self.require_existing else None)
        try:
            with db:
                yield db
        finally:
            db.close()

    def record_grant(self, grant: dict) -> dict:
        if not isinstance(grant, dict):
            raise ValueError("authorization must be an object")
        grant = json.loads(_canonical(grant))
        for field in ("authorization_id", "project", "source", "operation", "purpose", "basis"):
            if not isinstance(grant.get(field), str) or not grant[field].strip():
                raise ValueError(f"authorization requires {field}")
        grant.setdefault("status", "granted")
        if grant["status"] not in {"granted", "pending"}:
            raise ValueError("authorization status must be granted or pending")
        if _day(grant.get("valid_from")) >= _day(grant.get("valid_until")):
            raise ValueError("authorization requires valid_from before exclusive valid_until")
        paths = grant.get("paths")
        if (not isinstance(paths, list) or not paths
                or any(not isinstance(path, str) or not path for path in paths)):
            raise ValueError("authorization requires explicit paths")
        grant["paths"] = sorted({str(Path(path).resolve()) for path in paths})
        scope = grant.get("scope", {})
        if not isinstance(scope, dict) or set(scope) - {"symbols", "windows"}:
            raise ValueError("unsupported authorization scope")
        if "symbols" in scope:
            symbols = scope["symbols"]
            if (not isinstance(symbols, list) or not symbols
                    or any(not isinstance(symbol, str) or not symbol for symbol in symbols)):
                raise ValueError("authorization requires explicit symbols")
        if "windows" in scope:
            _windows(scope["windows"])
        document = _canonical(grant)
        with self._connect() as db:
            db.execute("INSERT OR IGNORE INTO authorization_ledger (authorization_id, document) VALUES (?, ?)",
                       (grant["authorization_id"], document))
            prior = db.execute("SELECT document FROM authorization_ledger WHERE authorization_id=?",
                               (grant["authorization_id"],)).fetchone()
            if prior[0] != document:
                raise ValueError("authorization id already records a different grant; use a new id")
        return grant

    def revoke(self, authorization_id: str, reason: str = "revoked") -> bool:
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("revocation requires a reason")
        with self._connect() as db:
            result = db.execute("""UPDATE authorization_ledger SET revoked_reason=?, version=version+1
                WHERE authorization_id=? AND revoked_reason IS NULL""", (reason, authorization_id))
            return result.rowcount == 1

    def fingerprint(self) -> str:
        with self._connect() as db:
            rows = db.execute("SELECT authorization_id, document, revoked_reason, version "
                              "FROM authorization_ledger ORDER BY authorization_id").fetchall()
        today = datetime.now(timezone.utc).date().isoformat()
        validity = []
        for _, document, _, _ in rows:
            grant = json.loads(document)
            validity.append(grant["valid_from"] <= today < grant["valid_until"])
        return hashlib.sha256(_canonical([rows, validity]).encode()).hexdigest()

    def check(self, request: dict) -> dict:
        if not isinstance(request, dict):
            return {"allowed": False, "reason": "missing_scope"}
        for boundary in ("harness_allowed", "os_allowed", "provider_allowed"):
            if boundary in request and request[boundary] is not True:
                return {"allowed": False, "reason": boundary + "_denied"}
        fields = ("project", "source", "operation", "purpose")
        if any(not isinstance(request.get(key), str) or not request[key].strip() for key in fields):
            return {"allowed": False, "reason": "missing_scope"}
        paths = request.get("paths")
        if (not isinstance(paths, list) or not paths
                or any(not isinstance(path, str) or not path for path in paths)):
            return {"allowed": False, "reason": "missing_scope"}
        scope = request.get("scope", {})
        if not isinstance(scope, dict) or set(scope) - {"symbols", "windows"}:
            return {"allowed": False, "reason": "missing_scope"}
        try:
            if "windows" in scope:
                _windows(scope["windows"])
        except ValueError:
            return {"allowed": False, "reason": "invalid_dates"}
        if "symbols" in scope and (not isinstance(scope["symbols"], list) or not scope["symbols"]
                                   or any(not isinstance(s, str) for s in scope["symbols"])):
            return {"allowed": False, "reason": "missing_scope"}
        today = datetime.now(timezone.utc).date().isoformat()
        with self._connect() as db:
            rows = db.execute("SELECT document FROM authorization_ledger WHERE revoked_reason IS NULL "
                              "ORDER BY authorization_id").fetchall()
        for (document,) in rows:
            grant = json.loads(document)
            if (request.get("authorization_id", grant["authorization_id"]) != grant["authorization_id"]
                    or grant["status"] != "granted" or any(grant[key] != request[key] for key in fields)
                    or not grant["valid_from"] <= today < grant["valid_until"]):
                continue
            if not all(any(Path(path).resolve().is_relative_to(Path(root)) for root in grant["paths"])
                       for path in paths):
                continue
            granted_scope = grant.get("scope", {})
            if ("symbols" in granted_scope and (not scope.get("symbols")
                    or not set(scope["symbols"]) <= set(granted_scope["symbols"]))):
                continue
            if "windows" in granted_scope and (not scope.get("windows") or not all(
                    any(first <= start <= end <= last for first, last in granted_scope["windows"])
                    for start, end in scope["windows"])):
                continue
            return {"allowed": True, "reason": "existing_authorization",
                    "authorization_id": grant["authorization_id"]}
        return {"allowed": False, "reason": "authorization_required"}

    def authorize(self, request: dict) -> dict:
        return self.check(request)


class PermissionManager:
    def __init__(self, grant_path: Path = DEFAULT_GRANT, consent_path: Path = DEFAULT_CONSENT,
                 *, ledger_path: str | Path | None = "auto"):
        self.grant_path, self.consent_path = Path(grant_path), Path(consent_path)
        auto = ledger_path == "auto" and all(path.resolve().is_relative_to((ROOT / "config").resolve())
                                            for path in (self.grant_path, self.consent_path))
        if ledger_path == "auto":
            ledger_path = DEFAULT_LEDGER if auto else None
            if auto:
                try:
                    available = database_path(ledger_path).is_file()
                except StorageError:
                    available = False
                if not available:
                    raise ValueError("shared project authorization ledger is unavailable")
        self.ledger = (AuthorizationLedger(ledger_path, require_existing=auto)
                       if ledger_path is not None else None)

    def fingerprint(self) -> str:
        parts = [hashlib.sha256(path.read_bytes()).hexdigest()
                 for path in (self.grant_path, self.consent_path)]
        if self.ledger is not None:
            parts.append(self.ledger.fingerprint())
        return hashlib.sha256(_canonical(parts).encode()).hexdigest()

    def check(self, task: dict) -> dict:
        """Return a persisted-ready decision before any market-data payload is opened."""
        raw_consent, consent = read_consent(self.consent_path)
        raw_grant = self.grant_path.read_bytes()
        if len(raw_grant) > 1_000_000:
            raise ValueError("research authorization exceeds 1 MB")
        def unique(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError("duplicate research authorization key")
                result[key] = value
            return result
        grant = json.loads(raw_grant.decode("utf-8"), object_pairs_hook=unique)
        if (not isinstance(grant, dict) or grant.get("status") != "granted"
                or grant.get("consent_authorization_id") != consent.get("authorization_id")
                or grant.get("provider") != consent.get("provider")
                or grant.get("symbols") != consent.get("symbols")
                or grant.get("market_data_network_collection") is not False
                or consent.get("network_collection") is not False
                or grant.get("redistribution") is not False
                or grant.get("paper_trading") is not False
                or grant.get("live_trading") is not False
                or grant.get("revealed_test_2024_2025_reoptimization") is not False
                or consent.get("derived_historical_use") is not True):
            raise ValueError("no valid autonomous local ETF authorization")
        kind = task.get("name") or task.get("kind")
        payload = task.get("payload")
        if isinstance(payload, str):
            payload = json.loads(payload)
        if not isinstance(payload, dict):
            return {"allowed": False, "reason": "invalid_task_payload"}
        if kind == "510500_test_quality_release":
            # The issuer dividend explains raw preclose, not BaoStock's adjusted-price discontinuity.
            return {"allowed": False, "reason": "adjustment_method_unresolved_test_remains_frozen"}
        if kind not in grant.get("allowed_tasks", []):
            return {"allowed": False, "reason": "task_kind_not_authorized"}
        symbols = payload.get("symbols")
        windows = payload.get("windows")
        if windows is None:
            windows = [[payload.get("start"), payload.get("end")]]
        if (not isinstance(symbols, list) or not symbols
                or any(not isinstance(symbol, str) for symbol in symbols)
                or len(symbols) != len(set(symbols))
                or not isinstance(windows, list) or not windows
                or any(not isinstance(item, list) or len(item) != 2
                       or any(not isinstance(day, str) for day in item) for item in windows)):
            return {"allowed": False, "reason": "missing_scope"}
        permitted = grant.get("permitted_windows")
        try:
            _windows(windows)
            if _day(grant["local_research_start"]) > _day(grant["local_research_end"]):
                raise ValueError("invalid grant window")
            if permitted is not None:
                _windows(permitted)
        except (ValueError, KeyError):
            return {"allowed": False, "reason": "outside_frozen_research_window"}
        for start, end in windows:
            if (start < grant["local_research_start"] or end > grant["local_research_end"]
                    or start > end or start <= "2022-12-31" and end >= "2022-01-01"
                    or permitted is not None and not any(first <= start <= end <= last
                                                          for first, last in permitted)):
                return {"allowed": False, "reason": "outside_frozen_research_window"}
        try:
            for symbol in symbols:
                if symbol not in grant["symbols"]:
                    raise ValueError("symbol not authorized")
                for start, end in windows:
                    check_data_access(consent, grant["provider"], symbol, start, end)
        except (ValueError, TypeError):
            return {"allowed": False, "reason": "outside_data_consent_scope"}
        if self.ledger is not None:
            authorization_id = grant["authorization_id"] + ":" + hashlib.sha256(
                raw_grant + raw_consent + kind.encode()).hexdigest()
            paths = [self.grant_path.resolve(), self.consent_path.resolve()]
            config_root = (ROOT / "config").resolve()
            managed = all(path.is_relative_to(config_root) for path in paths)
            project = StorageManager().source_root if managed else ROOT
            if managed:
                paths = [project / "config" / path.relative_to(config_root) for path in paths]
            request = {"project": str(project), "source": grant["provider"], "operation": kind,
                       "purpose": "derived_historical_use",
                       "paths": [str(path) for path in paths],
                       "scope": {"symbols": symbols, "windows": windows}}
            inherited_windows = []
            for first, last in permitted or [[grant["local_research_start"], grant["local_research_end"]]]:
                for lower, upper in (("0001-01-01", "2021-12-31"), ("2023-01-01", "9999-12-31")):
                    start = max(first, lower, grant["local_research_start"], consent["data_start"])
                    end = min(last, upper, grant["local_research_end"], consent["data_end"])
                    if start <= end:
                        inherited_windows.append([start, end])
            self.ledger.record_grant({**request, "authorization_id": authorization_id,
                "resource_type": "research_policy_scope",
                "basis": grant.get("basis") or grant["authorization_id"],
                "valid_from": "0001-01-01", "valid_until": consent["retention_until"],
                "scope": {"symbols": grant["symbols"], "windows": inherited_windows}})
            # Check this exact inherited grant: another grant cannot undo its revocation.
            if not self.ledger.check({**request, "authorization_id": authorization_id})["allowed"]:
                return {"allowed": False, "reason": "authorization_revoked_or_expired"}
        return {"allowed": True, "reason": "inherited_existing_local_grant",
                "authorization_id": grant["authorization_id"],
                "authorization_sha256": hashlib.sha256(raw_grant).hexdigest(),
                "consent_sha256": hashlib.sha256(raw_consent).hexdigest(),
                "scope": {"symbols": symbols, "windows": windows,
                          "purpose": "derived_historical_use", "source": "local_baostock_only"}}
