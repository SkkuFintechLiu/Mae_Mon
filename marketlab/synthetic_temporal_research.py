"""Fictional label-boundary exercise inspired by trade-learn's research guide.

This is not a data loader, model-training pipeline, or a fresh validation window.
"""
from datetime import date

SOURCE = ("https://github.com/MuuYesen/trade-learn/blob/"
          "8cd19ad32a93915b300aa6c6e43bf8ab5cca14ee/docs/guides/research.md")


def _date(value):
    if type(value) is not str:
        raise ValueError("date must be ISO YYYY-MM-DD")
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError("date must be ISO YYYY-MM-DD") from exc
    if parsed.isoformat() != value:
        raise ValueError("date must be ISO YYYY-MM-DD")
    return parsed


def split_labels(rows, *, validation_start, test_start):
    """Partition complete forward labels into half-open daily windows; purge overlaps.

    Callers must establish feature availability, valid label endpoints and data rights.
    This function does not fit transforms, verify labels or grant a test window.
    """
    if type(rows) is not list:
        raise ValueError("rows must be a list")
    val, test = _date(validation_start), _date(test_start)
    if val >= test:
        raise ValueError("validation must start before test")
    result = {"train": [], "validation": [], "test": [], "purged": [], "missing": []}
    keys = set()
    for row in rows:
        if type(row) is not dict or not {"symbol", "date", "label_end"} <= row.keys():
            raise ValueError("each row requires symbol, date and label_end")
        symbol = row["symbol"]
        if type(symbol) is not str or not symbol.strip():
            raise ValueError("symbol must be nonempty")
        start = _date(row["date"])
        key = (symbol, start)
        if key in keys:
            raise ValueError("duplicate symbol/date")
        keys.add(key)
        end = _date(row["label_end"]) if row["label_end"] is not None else None
        if end is None:
            result["missing"].append(dict(row))
        elif end < start:
            raise ValueError("label end precedes observation")
        elif start < val:
            result["train" if end < val else "purged"].append(dict(row))
        elif start < test:
            result["validation" if end < test else "purged"].append(dict(row))
        else:
            result["test"].append(dict(row))
    return result


def verify():
    rows = [
        {"symbol": "SYNTH.A", "date": "2030-01-01", "label_end": "2030-01-02"},
        {"symbol": "SYNTH.A", "date": "2030-01-02", "label_end": "2030-01-03"},
        {"symbol": "SYNTH.A", "date": "2030-01-03", "label_end": "2030-01-04"},
        {"symbol": "SYNTH.A", "date": "2030-01-04", "label_end": "2030-01-05"},
        {"symbol": "SYNTH.A", "date": "2030-01-05", "label_end": "2030-01-06"},
        {"symbol": "SYNTH.A", "date": "2030-01-06", "label_end": None},
    ]
    result = split_labels(rows, validation_start="2030-01-03", test_start="2030-01-05")
    counts = {key: len(value) for key, value in result.items()}
    if counts != {"train": 1, "validation": 1, "test": 1, "purged": 2, "missing": 1}:
        raise ValueError("synthetic temporal split did not exclude boundary overlaps")
    return {"passed": True, "source": SOURCE, "synthetic_only": True, "counts": counts,
            "checks": ["train_boundary_exclusive", "validation_boundary_exclusive",
                       "missing_label_excluded"], "network_calls": 0, "market_backtests": 0,
            "limitations": ["Fixture supplies dates and label endpoints; no feature or endpoint provenance is verified.",
                            "No model training or untouched evaluation window is established."]}


if __name__ == "__main__":
    import json
    print(json.dumps(verify(), ensure_ascii=False, indent=2))
