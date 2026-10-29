"""Normalise volume to shares without touching the archived bytes.

Two providers quote the identical prices but count volume differently: one in lots of
100, one in shares. A derived file records both the factor applied and the original unit,
so a later reader can always recover what the provider actually said.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

DERIVED = "volume_shares.json"
LOT_SHARES = 100


def _manifest(directory: Path) -> dict:
    return json.loads((directory / "manifest.json").read_text(encoding="utf-8"))


def declare_units(directory: str | Path, *, unit: str, lots_of: int | None = None,
                  evidence: str, declared_at: str) -> dict:
    """Record the provider's own volume unit in the manifest; prices are never rewritten."""
    path = Path(directory)
    manifest = _manifest(path)
    if not evidence.strip():
        raise ValueError("a unit declaration needs the evidence that established it")
    if manifest.get("units", {}).get("volume_declared"):
        raise ValueError("volume unit is already declared; declare it once, from the source")
    if unit not in {"shares", "lots"}:
        raise ValueError("volume unit must be shares or lots")
    if (unit == "lots") != (lots_of is not None):
        raise ValueError("lots_of is required exactly when the unit is lots")
    if lots_of is not None and lots_of <= 0:
        raise ValueError("lots_of must be positive")
    manifest.setdefault("units", {})["volume_declared"] = {
        "unit": unit, "lots_of": lots_of, "evidence": evidence, "declared_at": declared_at}
    path.joinpath("manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
                                              encoding="utf-8")
    return manifest["units"]["volume_declared"]


def normalise(directory: str | Path) -> dict:
    """Write a derived volume-in-shares file; the original bars.json and its hash stay as they are."""
    path = Path(directory)
    manifest = _manifest(path)
    declared = (manifest.get("units") or {}).get("volume_declared")
    if not declared:
        raise ValueError("volume unit is not declared in the manifest; refusing to guess the factor")
    factor = float(declared["lots_of"]) if declared["unit"] == "lots" else 1.0
    original = (path / "bars.json").read_bytes()
    if hashlib.sha256(original).hexdigest() != manifest["bars_sha256"]:
        raise ValueError("bars hash mismatch; the snapshot is not the one its manifest describes")
    bars = json.loads(original)
    derived = [{"date": bar["date"], "volume_shares": bar["volume"] * factor} for bar in bars]
    body = (json.dumps(derived, ensure_ascii=False, indent=1) + "\n").encode()
    (path / DERIVED).write_bytes(body)
    return {"directory": str(path), "derived_file": DERIVED,
            "source_bars_sha256": manifest["bars_sha256"],
            "derived_sha256": hashlib.sha256(body).hexdigest(),
            "original_unit": declared["unit"], "lots_of": declared["lots_of"],
            "rows": len(derived),
            "note": "派生文件，不改动原始 bars.json；成交量统一为股，原始数值仍可从原件恢复"}


def verify(directory: str | Path) -> dict:
    """Re-derive from the archive and compare; a tampered derived file is reported, never trusted."""
    path = Path(directory)
    if not (path / DERIVED).exists():
        raise ValueError("derived volume file is missing; run the normalisation first")
    manifest = _manifest(path)
    declared = (manifest.get("units") or {}).get("volume_declared") or {}
    factor = float(declared.get("lots_of") or 1.0) if declared.get("unit") == "lots" else 1.0
    bars = json.loads((path / "bars.json").read_text(encoding="utf-8"))
    expected = hashlib.sha256((json.dumps([{"date": b["date"], "volume_shares": b["volume"] * factor}
                                           for b in bars], ensure_ascii=False, indent=1) + "\n")
                              .encode()).hexdigest()
    actual = hashlib.sha256((path / DERIVED).read_bytes()).hexdigest()
    return {"directory": str(path), "matches": expected == actual,
            "derived_sha256": actual, "original_unit": declared.get("unit"),
            "lots_of": declared.get("lots_of"), "rows": len(bars)}
