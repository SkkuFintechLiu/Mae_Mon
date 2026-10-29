from pathlib import Path
from unittest.mock import patch

from marketlab.research_design import design
from marketlab.local_etf_research import EXPECTED_SHA256
from marketlab.research_experiments_v2 import run_frozen_diagnostic


class Permit:
    consent_path = Path(__file__).resolve().parents[1] / "config/data_access_consent.baostock_etf_research.json"

    def check(self, task):
        return {"allowed": True, "reason": "existing local scope", "authorization_id": "v2",
                "scope": task["payload"]}


def _bars(n, start, symbol):
    from datetime import date, timedelta
    origin = date.fromisoformat(start)
    return [{"date": (origin + timedelta(days=i)).isoformat(), "symbol": symbol,
             "open": 10 + i * .001, "high": 10 + i * .001 + .1,
             "low": 10 + i * .001 - .1, "close": 10 + i * .001, "volume": 1}
            for i in range(n)]


def test_plan_is_frozen_and_excludes_revealed_test(tmp_path):
    candidate = {"id": "direction-a", "kind": "volatility_regime_diagnostic",
                 "hypothesis": {"statement": "test", "evidence_sources": ["mem-1"],
                                "mechanism": "mechanism", "falsification": "falsify", "metrics": ["x"]},
                 "scope": {"symbols": ["sh.510300", "sh.510500"],
                           "windows": [["2018-01-01", "2021-12-31"], ["2023-01-01", "2023-12-31"]]}}
    data = {}
    ev = {}
    for symbol in candidate["scope"]["symbols"]:
        data[symbol] = _bars(250, "2018-01-01", symbol) + _bars(120, "2023-01-01", symbol)
        ev[symbol] = {"raw_sha256": EXPECTED_SHA256[symbol[-6:]]}
    with patch("marketlab.research_design.load_etfs", return_value=(data, ev)), \
         patch("marketlab.research_design.read_consent", return_value=(b"consent", {})):
        plan = design(candidate, Permit(), tmp_path)
    assert plan["parameter_search"] is False
    assert plan["windows"]["revealed_test_forbidden"] == ["2024-01-01", "2025-12-31"]
    assert plan["out_of_sample_rule"].startswith("No untouched independent")
    assert plan["resource_budget"]["max_trials"] == 1
    plan["data_availability"]["consent_sha256"] = "bad"
    try:
        run_frozen_diagnostic(plan, tmp_path)
    except ValueError as exc:
        assert "consent changed" in str(exc)
    else:
        raise AssertionError("tampered frozen consent should fail")
