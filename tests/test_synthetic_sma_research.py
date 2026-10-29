from marketlab.nonbreakout_strategy import _synthetic_bars
from marketlab.synthetic_sma_research import _signals, verify


def test_sma_receipt_is_nonempty_synthetic_and_offline():
    receipt = verify()
    assert receipt["passed"] is True
    assert receipt["trade_count"] == 1
    assert receipt["market_backtests"] == 0
    assert receipt["network_calls"] == 0
    assert "future_path_invariance" in receipt["checks"]


def test_no_signals_before_both_averages_and_previous_sign_exist():
    bars = _synthetic_bars([100] * 30 + [101] * 2)
    entries, exits, trace = _signals(bars)
    assert trace[28]["long"] is None
    assert trace[29]["long"] == 100
    assert not any(entries) and not any(exits)
