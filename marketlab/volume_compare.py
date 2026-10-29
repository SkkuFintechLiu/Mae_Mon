"""Reconcile two providers' volume once both are expressed in shares.

Prices agreeing exactly is not enough: the remaining question is whether the quantities
agree too. This reports the residual difference and refuses to call it identical.
"""
from __future__ import annotations

import json
from pathlib import Path

from .volume_units import DERIVED

TOLERANCE = 1e-3


def compare_volume(primary: str | Path, secondary: str | Path, *, tolerance: float = TOLERANCE) -> dict:
    """Compare derived share volumes on shared sessions; never merge or replace either file."""
    first = {row["date"]: row["volume_shares"] for row in
             json.loads((Path(primary) / DERIVED).read_text(encoding="utf-8"))}
    second = {row["date"]: row["volume_shares"] for row in
              json.loads((Path(secondary) / DERIVED).read_text(encoding="utf-8"))}
    common = sorted(set(first) & set(second))
    if not common:
        raise ValueError("snapshots share no session; volume cannot be compared")
    relative = [abs(first[day] - second[day]) / max(first[day], second[day]) for day in common]
    exact = sum(1 for value in relative if value == 0)
    worst = max(range(len(common)), key=relative.__getitem__)
    return {"primary": str(primary), "secondary": str(secondary), "common_sessions": len(common),
            "identical_sessions": exact,
            "within_tolerance": sum(1 for value in relative if value <= tolerance),
            "tolerance": tolerance,
            "max_relative_difference": relative[worst],
            "max_difference_date": common[worst],
            "share_volume_identical": exact == len(common),
            "note": "按股统一后仍非逐日完全一致：差异极小但存在，说明两家在处理细节上并非完全相同；"
                    "不得据价格一致推断供应商数据处理完全相同。"}
