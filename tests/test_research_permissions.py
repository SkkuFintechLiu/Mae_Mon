"""Permission checks must isolate a denied task without broadening an existing grant."""
import json
from pathlib import Path

from marketlab.research_permissions import PermissionManager


def test_inherited_grant_and_independent_denials(tmp_path):
    root = Path(__file__).resolve().parents[1]
    consent = tmp_path / "consent.json"
    grant = tmp_path / "grant.json"
    consent.write_bytes((root / "config/data_access_consent.baostock_etf_research.json").read_bytes())
    grant.write_bytes((root / "config/research_authorization.autonomous_v1.json").read_bytes())
    manager = PermissionManager(grant, consent)
    valid = {"name": "validation_regime_diagnosis", "payload": {
        "symbols": ["sh.510300", "sh.510500"], "start": "2023-01-01", "end": "2023-12-31"}}
    assert manager.check(valid)["allowed"]
    assert not manager.check({**valid, "name": "place_live_order"})["allowed"]
    assert not manager.check({**valid, "payload": {**valid["payload"], "symbols": ["sh.600000"]}})["allowed"]
    assert not manager.check({**valid, "payload": {**valid["payload"], "end": "2025-12-31"}})["allowed"]
    assert not manager.check({**valid, "payload": {**valid["payload"], "start": "2021-12-01"}})["allowed"]
    altered = json.loads(grant.read_text())
    altered["market_data_network_collection"] = True
    grant.write_text(json.dumps(altered))
    try:
        manager.check(valid)
    except ValueError as error:
        assert "authorization" in str(error)
    else:
        raise AssertionError("changed grant must fail closed")


def test_v2_two_disjoint_windows_never_bridge_2022_or_revealed_test():
    root = Path(__file__).resolve().parents[1]
    manager = PermissionManager(root / "config/research_authorization.autonomous_v2.json",
                                root / "config/data_access_consent.baostock_etf_research.json")
    payload = {"symbols": ["sh.510300", "sh.510500"],
               "windows": [["2018-01-01", "2021-12-31"], ["2023-01-01", "2023-12-31"]]}
    task = {"name": "volatility_regime_diagnostic", "payload": payload}
    assert manager.check(task)["allowed"]
    assert not manager.check({**task, "payload": {**payload, "windows": [["2021-01-01", "2023-12-31"]]}})["allowed"]
    assert not manager.check({**task, "payload": {**payload, "windows": [["2024-01-01", "2025-12-31"]]}})["allowed"]
    assert not manager.check({**task, "name": "510500_test_quality_release"})["allowed"]
