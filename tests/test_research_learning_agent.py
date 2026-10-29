import hashlib
import json

import pytest

from marketlab import research_learning_agent as agent


def test_local_fallback_does_not_claim_network_success(tmp_path, monkeypatch):
    monkeypatch.setattr(agent, "ROOT", tmp_path)
    note = tmp_path / "note.md"
    note.write_text("# Existing project note\nSignals are descriptive, not an order.\n", encoding="utf-8")

    def offline(url, timeout):
        raise TimeoutError("offline")

    result = agent.learn([note], dois=["10.1111/0022-1082.00163"], fetcher=offline)
    assert result["network_status"] == "unavailable"
    assert len(result["errors"]) == 1
    assert len(result["evidence"]) == 1
    local = result["evidence"][0]
    assert local["source_url"] == note.as_uri()
    assert local["sha256"] == hashlib.sha256(note.read_bytes()).hexdigest()
    assert local["marketlab_evidence_status"] == "project_context_not_independent_evidence"


def test_crossref_evidence_is_attributed_not_an_etf_performance_claim():
    raw = json.dumps({"message": {"DOI": "10.1111/0022-1082.00163",
                                  "title": ["Data Snooping Study"],
                                  "abstract": "<jats:p>Test of multiple technical rules on DJIA data.</jats:p>"}}).encode()
    result = agent.learn(dois=["10.1111/0022-1082.00163"],
                         fetcher=lambda url, timeout: raw)
    assert result["network_status"] == "ok" and result["errors"] == []
    entry = result["evidence"][0]
    assert entry["source_url"] == "https://api.crossref.org/works/10.1111/0022-1082.00163"
    assert entry["claim"] == "Test of multiple technical rules on DJIA data."
    assert entry["sha256"] == hashlib.sha256(raw).hexdigest()
    assert entry["marketlab_evidence_status"] == "literature_only_unverified_in_marketlab"
    assert "不代表" in entry["agent_inference"]


def test_crossref_search_and_invalid_path_fail_closed(tmp_path, monkeypatch):
    monkeypatch.setattr(agent, "ROOT", tmp_path / "project")
    (tmp_path / "project").mkdir()
    outside = tmp_path / "outside.md"
    outside.write_text("# outside", encoding="utf-8")
    with pytest.raises(ValueError, match="local project"):
        agent.load([outside])
    with pytest.raises(ValueError, match="DOI"):
        agent.learn(dois=["https://attacker.invalid/a"])
    urls = []

    def search(url, timeout):
        urls.append(url)
        return json.dumps({"message": {"items": [{"DOI": "10.1111/0022-1082.00265",
                                                     "title": ["A study"]}]}}).encode()

    result = agent.learn(queries=["technical analysis DJIA"], fetcher=search)
    assert result["network_status"] == "ok"
    assert urls[0].startswith("https://api.crossref.org/works?query.bibliographic=")
    assert "未提供摘要" in result["evidence"][0]["claim"]


def test_bad_crossref_payload_is_visible_failure():
    result = agent.learn(dois=["10.1111/0022-1082.00265"],
                         fetcher=lambda url, timeout: b'{"message":{"DOI":"10.1111/0022-1082.00163","title":["wrong"]}}')
    assert result["network_status"] == "unavailable"
    assert result["evidence"] == [] and "mismatch" in result["errors"][0]["error"]
