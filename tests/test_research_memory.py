from marketlab.research_memory import ResearchMemory


def test_memory_survives_reopen_and_rejects_mutation(tmp_path):
    path = tmp_path / "memory.sqlite3"
    record = dict.fromkeys(("data_version", "source", "hypothesis", "design", "parameters",
                            "result", "independent_evaluation", "failure_reason", "recommendations",
                            "code_fingerprints", "data_fingerprints", "permission"), None)
    ResearchMemory(path).save("task-1", "diagnosis", record)
    memory = ResearchMemory(path)
    assert memory.history()[0]["task_id"] == "task-1"
    memory.save("task-1", "diagnosis", record)
    try:
        memory.save("task-1", "diagnosis", {**record, "result": "changed"})
    except ValueError:
        pass
    else:
        raise AssertionError("prior result may not be silently rewritten")


def test_layered_knowledge_deduplicates_and_retains_failure(tmp_path):
    memory = ResearchMemory(tmp_path / "memory.sqlite3")
    failure = {"source": "run-a", "claim": "no fresh holdout", "status": "failed",
               "reason": "2023 already revealed"}
    assert memory.remember("experience", "no-new-holdout-v1", failure)
    assert not ResearchMemory(memory.path).remember("experience", "no-new-holdout-v1", failure)
    assert memory.recall("experience")[0]["reason"] == "2023 already revealed"
    try:
        memory.remember("experience", "no-new-holdout-v1", {**failure, "status": "success"})
    except ValueError:
        pass
    else:
        raise AssertionError("failed direction must not be silently rewritten")
