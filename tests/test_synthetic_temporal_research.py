import pytest

from marketlab.synthetic_temporal_research import split_labels, verify


def test_synthetic_overlap_and_missing_labels_are_excluded():
    receipt = verify()
    assert receipt["counts"] == {"train": 1, "validation": 1, "test": 1, "purged": 2, "missing": 1}
    assert receipt["market_backtests"] == 0


def test_multi_symbol_same_date_is_not_duplicate():
    rows = [{"symbol": symbol, "date": "2030-01-01", "label_end": "2030-01-02"} for symbol in ("A", "B")]
    result = split_labels(rows, validation_start="2030-01-03", test_start="2030-01-05")
    assert len(result["train"]) == 2
    rows.append(dict(rows[0]))
    with pytest.raises(ValueError, match="duplicate"):
        split_labels(rows, validation_start="2030-01-03", test_start="2030-01-05")


@pytest.mark.parametrize("row", [
    {"symbol": "A", "date": "2030-01-02", "label_end": "2030-01-01"},
    {"symbol": "A", "date": "20300101", "label_end": None},
    {"symbol": "", "date": "2030-01-01", "label_end": None},
])
def test_invalid_input_fails_closed(row):
    with pytest.raises(ValueError):
        split_labels([row], validation_start="2030-01-03", test_start="2030-01-05")


def test_boundaries_must_be_ordered():
    with pytest.raises(ValueError, match="validation"):
        split_labels([], validation_start="2030-01-05", test_start="2030-01-05")
