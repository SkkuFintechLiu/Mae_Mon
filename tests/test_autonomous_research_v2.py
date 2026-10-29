import json
from unittest.mock import patch

import marketlab.autonomous_research_v2 as agent
from marketlab.autonomous_research_v2 import tick
from marketlab.research_memory import ResearchMemory


def test_paused_tick_is_a_persisted_execution_gate(tmp_path):
    state = tmp_path / "state"
    v1 = tmp_path / "v1.sqlite3"
    ResearchMemory(v1)
    state.mkdir()
    (state / "control.json").write_text(json.dumps({"state": "paused"}))

    report = tick(state, tmp_path / "must-not-read", v1_state=v1)

    assert report["status"] == "paused"
    assert report["control"] == "paused"
    assert report["run"] is None
    assert not (state / "learning_attempt.json").exists()
    assert not (tmp_path / "must-not-read").exists()


def test_service_pauses_resumes_and_stops_between_ticks(tmp_path):
    states = iter(("running", "paused", "running", "stopped"))
    tick_result = {"control": "running", "status": "waiting_no_eligible_task"}
    with patch.object(agent, "_control", side_effect=lambda _state: next(states)), \
         patch.object(agent, "tick", return_value=tick_result) as run_tick, \
         patch.object(agent.time, "sleep"):
        assert agent.serve(tmp_path, tmp_path / "unused", interval_seconds=1) == "stopped"
    assert run_tick.call_count == 3


def test_literature_learning_is_idempotent_across_restart(tmp_path):
    state = tmp_path / "state"
    memory = ResearchMemory(tmp_path / "memory.sqlite3")
    evidence = {"source_url": "https://api.crossref.org/works/10.1111/x",
                "sha256": "a" * 64, "marketlab_evidence_status": "literature_only_unverified_in_marketlab",
                "method": "Crossref metadata", "claim": "Method only"}
    learning = {"evidence": [evidence], "errors": [], "network_status": "ok"}
    with patch.object(agent, "learn", return_value=learning) as learn:
        agent._learn_once(memory, state, knowledge_paths=("docs/V2_LITERATURE_EVIDENCE.md",))
        agent._learn_once(memory, state, knowledge_paths=("docs/V2_LITERATURE_EVIDENCE.md",))
    assert learn.call_count == 1
    assert len(memory.recall("theory")) == 1
    assert json.loads((state / "learning_attempt.json").read_text())["attempts"] == 1
