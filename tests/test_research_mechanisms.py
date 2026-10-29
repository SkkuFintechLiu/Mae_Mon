"""Only generated closes and OHLC: no market files, fills, or databases."""
from datetime import date, timedelta
import copy
import math

import pytest

from marketlab.research_mechanisms import SPECS, signals, verify_causality


def bars(closes, lows=None):
    return [{"date": (date(2020, 1, 1) + timedelta(days=i)).isoformat(),
             "open": close, "high": close + 2,
             "low": min(close - 1, (lows or {}).get(i, close - 1)), "close": close}
            for i, close in enumerate(closes)]


def indices(rows, name):
    return [i for i, flag in enumerate(signals(rows, name)) if flag]


def test_retest_requires_separate_breakout_touch_and_reclaim_within_five_sessions():
    name = "breakout_retest_reclaim"
    source = bars([100] * 25 + [102, 100.4, 103, 103])
    original = copy.deepcopy(source)
    assert indices(source, name) == [27]
    assert source == original
    assert indices(bars([100] * 25 + [102, 103, 103, 103]), name) == []
    assert indices(bars([100] * 25 + [102, 100.4, 100.4, 100.4, 100.4, 100.4, 103]), name) == []
    assert not signals(source[:26], name)[-1]  # breakout bar cannot be an entry


def test_range_requires_stable_prior_regime_and_bounded_reclaim():
    name = "range_downside_reclaim"
    assert indices(bars([100] * 70 + [98, 100.2]), name) == [71]
    assert indices(bars([100] * 70 + [98, 98, 98, 98, 101]), name) == []
    assert indices(bars([100] * 70 + [98, 107, 107]), name) == []  # current return invalidates
    assert indices(bars([100] * 10 + [110] * 60 + [107, 111]), name) == []  # prior regime > 5%


def test_momentum_hysteresis_rearms_only_after_nonpositive_sixty_return():
    name = "momentum_hysteresis"
    source = bars([100] * 70 + [106] * 4 + [100] + [107] * 4)
    assert indices(source, name) == [72, 77]
    assert indices(bars([100] * 70 + [106] * 20), name) == [72]
    assert indices(bars([100] * 70 + [104] * 5), name) == []


def test_evaluation_start_resets_state_but_keeps_sixty_day_feature_warmup():
    source = bars([100] * 60 + [106] * 10)
    name = "momentum_hysteresis"
    assert indices(source, name) == [62]
    start = source[67]["date"]
    frozen = copy.deepcopy(source)
    started = signals(source, name, evaluation_start=start)
    assert [i for i, active in enumerate(started) if active] == [69]
    assert signals(source, name, evaluation_start=source[-1]["date"]) == [False] * len(source)
    assert source == frozen
    for invalid in ("2020-02-30", "2020-1-1", "", 20200101):
        with pytest.raises(ValueError):
            signals(source, name, evaluation_start=invalid)


def test_prefix_causality_fixed_specs_and_validation_rejections():
    receipt = verify_causality()
    assert receipt["status"] == "passed"
    assert receipt["synthetic_only"] and not receipt["market_performance_evaluated"]
    assert receipt["fold_start_reset"]["signal_indices"] == [69]
    assert set(receipt["cases"]) == {spec["name"] for spec in SPECS}
    assert all(case["signal_indices"] and case["prefix_invariant"] for case in receipt["cases"].values())
    assert all(spec["execution"] == "next_open" and spec["exit_lookback"] == 10
               and spec["max_holding_days"] == 20 for spec in SPECS)
    rows = bars([100] * 65)
    for malformed in ([{**rows[0], "close": math.nan}], [{**rows[0], "low": 101}],
                      [{**rows[0], "close": True}], rows[:1] * 2, rows * 19):
        with pytest.raises(ValueError):
            signals(malformed, SPECS[0]["name"])
    for mechanism in ("unknown", {"name": "momentum_hysteresis", "return_sessions": 10}):
        with pytest.raises(ValueError):
            signals([], mechanism)
    assert signals([], SPECS[0]["name"]) == []
