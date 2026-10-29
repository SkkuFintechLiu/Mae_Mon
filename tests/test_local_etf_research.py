import csv
import hashlib
from unittest.mock import patch

import pytest

from marketlab.local_etf_research import load_etfs


HEADERS = ["symbol", "group", "market", "date", "open", "high", "low", "close", "volume", "tradestatus"]


def test_csv_adapter_rejects_duplicate_and_preserves_raw_scope(tmp_path):
    root = tmp_path / "daily" / "raw"
    root.mkdir(parents=True)
    digests = {}
    for code in ("510300", "510500"):
        path = root / (code + ".csv")
        with path.open("w", newline="", encoding="utf-8") as out:
            writer = csv.writer(out)
            writer.writerow(HEADERS)
            for day in ("2018-01-02", "2022-05-02", "2023-01-03", "2024-01-02"):
                writer.writerow([code, "etf", "SH", day, "2", "3", "1", "2", "100", "1"])
        digests[code] = hashlib.sha256(path.read_bytes()).hexdigest()
    consent = {"provider": "baostock", "symbols": ["sh.510300", "sh.510500"],
               "data_start": "2012-05-28", "data_end": "2025-12-31", "network_collection": False,
               "backtest": True, "optimization": True, "authorization_id": "test"}
    authorization = {"authorization_id": "test", "symbols": ["sh.510300", "sh.510500"],
                     "live_trading": False}
    with patch("marketlab.local_etf_research.EXPECTED_SHA256", digests):
        bars, evidence = load_etfs(tmp_path, consent, authorization)
    assert [bar["date"] for bar in bars["sh.510300"]] == ["2018-01-02", "2023-01-03", "2024-01-02"]
    assert evidence["sh.510500"]["rows_loaded_for_preflight"] == 2
    assert bars["sh.510500"][-1]["date"] == "2023-01-03"
    assert evidence["sh.510500"]["test_status"] == "excluded_due_unresolved_adjustment"
    path = root / "510500.csv"
    with path.open("a", encoding="utf-8") as out:
        out.write("510500,etf,SH,2024-01-02,2,3,1,2,100,1\n")
    with patch("marketlab.local_etf_research.EXPECTED_SHA256", digests):
        with pytest.raises(ValueError, match="SHA256 changed"):
            load_etfs(tmp_path, consent, authorization)
    digests["510500"] = hashlib.sha256(path.read_bytes()).hexdigest()
    with patch("marketlab.local_etf_research.EXPECTED_SHA256", digests):
        with pytest.raises(ValueError, match="date sequence"):
            load_etfs(tmp_path, consent, authorization)
