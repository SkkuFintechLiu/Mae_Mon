from marketlab.nonbreakout_strategy import _synthetic_bars
from marketlab.synthetic_zscore_research import signals, verify


def test_synthetic_trade_and_zero_variance():
    receipt = verify()
    assert receipt["trade_count"] == 1
    assert receipt["market_backtests"] == receipt["network_calls"] == 0
    entries, exits, trace = signals(_synthetic_bars([100] * 20))
    assert not any(entries) and not any(exits)
    assert all(value is None for value in trace)


def test_zscore_stop_is_exercised_on_invented_path():
    bars = _synthetic_bars([100 + i % 2 for i in range(30)] + [99, 90])
    entries, exits, trace = signals(bars)
    assert entries[-2] and not exits[-2]
    assert trace[-1] < -2.5 and exits[-1]
