import hashlib
import json
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from marketlab import execution
from marketlab.execution import execute_and_save, resume_saved_run
from marketlab.runtime import ModelConfig, ModelRuntime, RuntimeFailure
from test_runtime import ModelServer, source


class ExecutionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), ModelServer)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.url = f"http://127.0.0.1:{cls.server.server_port}/v1"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.server.requests = []
        self.server.http_status = 200
        self.server.message_override = None
        self.server.finish_reason = "stop"
        config = ModelConfig(self.url, "local-model", "internal-test-key")
        self.configs = {role: config for role in ModelRuntime.pipeline_plan("study")}
        self.payload = {"objective": "scope", "sources": [source()]}

    def failed_run(self, *, calls=2):
        runtime = ModelRuntime(self.configs, max_calls=calls)
        with self.assertRaises(RuntimeFailure):
            execute_and_save(runtime, "pipeline", "study", self.payload, self.temp.name)
        return next(Path(self.temp.name).iterdir())

    def test_partial_outputs_survive_and_resume_only_remaining_steps(self):
        root = self.failed_run()
        before = {p.name: p.read_bytes() for p in root.glob("0*.json")}
        state = json.loads((root / "run.json").read_text())
        self.assertEqual(state["status"], "failed")
        self.assertEqual([s["role"] for s in state["completed_steps"]], ["A0", "A1"])
        runtime = ModelRuntime({r: self.configs[r] for r in ("A6", "A2")})
        result = resume_saved_run(runtime, root)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(runtime.calls, 2)
        for name, raw in before.items():
            self.assertEqual((root / name).read_bytes(), raw)
        final = json.loads((root / "result.json").read_text())
        self.assertEqual([r["role"] for r in final["results"]], ModelRuntime.pipeline_plan("study"))
        for entry in result["completed_steps"]:
            self.assertEqual(entry["sha256"], hashlib.sha256((root / entry["file"]).read_bytes()).hexdigest())
        with self.assertRaisesRegex(RuntimeFailure, "completed"):
            resume_saved_run(runtime, root)
        self.assertEqual(runtime.calls, 2)

    def test_second_failure_preserves_progress_and_suppresses_exception_details(self):
        root = self.failed_run(calls=1)
        runtime = ModelRuntime(self.configs, max_calls=1)
        with self.assertRaises(RuntimeFailure):
            resume_saved_run(runtime, root)
        state = json.loads((root / "run.json").read_text())
        self.assertEqual(len(state["completed_steps"]), 2)
        self.assertEqual(state["status"], "failed")
        with patch.object(runtime, "run_pipeline", side_effect=ValueError("provider secret detail")):
            with self.assertRaises(ValueError):
                resume_saved_run(runtime, root)
        self.assertNotIn("secret", (root / "run.json").read_text())
        self.assertEqual(len(json.loads((root / "run.json").read_text())["completed_steps"]), 2)

    def test_corrupted_input_or_step_or_plan_is_rejected_without_calls(self):
        for target in ("input.json", "01-A0.json", "run.json"):
            with self.subTest(target=target), tempfile.TemporaryDirectory() as folder:
                runtime = ModelRuntime(self.configs, max_calls=1)
                with self.assertRaises(RuntimeFailure):
                    execute_and_save(runtime, "pipeline", "study", self.payload, folder)
                root = next(Path(folder).iterdir())
                path = root / target
                obj = json.loads(path.read_text())
                if target == "run.json":
                    obj["plan"] = ["A0", "A2"]
                else:
                    obj["unexpected"] = "changed"
                path.write_text(json.dumps(obj))
                resumed = ModelRuntime(self.configs)
                with self.assertRaises(RuntimeFailure):
                    resume_saved_run(resumed, root)
                self.assertEqual(resumed.calls, 0)

    def test_semantic_checkpoint_validation_survives_recomputed_file_hash(self):
        root = self.failed_run(calls=1)
        step = root / "01-A0.json"
        obj = json.loads(step.read_text())
        obj["input_sha256"] = "different-context"
        raw = json.dumps(obj).encode()
        step.write_bytes(raw)
        state_path = root / "run.json"
        state = json.loads(state_path.read_text())
        state["completed_steps"][0]["sha256"] = hashlib.sha256(raw).hexdigest()
        state_path.write_text(json.dumps(state))
        runtime = ModelRuntime(self.configs)
        with self.assertRaisesRegex(RuntimeFailure, "input"):
            resume_saved_run(runtime, root)
        self.assertEqual(runtime.calls, 0)

    def test_interruption_after_durable_output_recovers_without_repayment(self):
        original = execution._atomic_json

        def interrupt_state(path, value):
            if path.name == "run.json" and len(value.get("completed_steps", [])) == 1:
                raise KeyboardInterrupt()
            return original(path, value)

        first = ModelRuntime(self.configs)
        with patch("marketlab.execution._atomic_json", side_effect=interrupt_state):
            with self.assertRaises(KeyboardInterrupt):
                execute_and_save(first, "pipeline", "study", self.payload, self.temp.name)
        root = next(Path(self.temp.name).iterdir())
        state = json.loads((root / "run.json").read_text())
        self.assertEqual(state["completed_steps"], [])
        self.assertTrue((root / "01-A0.json").is_file())
        resumed = ModelRuntime(self.configs)
        self.assertEqual(resume_saved_run(resumed, root)["status"], "completed")
        self.assertEqual(first.calls + resumed.calls, 4)

    def test_orphan_step_after_state_write_failure_is_recovered_without_repayment(self):
        root = self.failed_run()
        state_path = root / "run.json"
        state = json.loads(state_path.read_text())
        state["completed_steps"].pop()
        state_path.write_text(json.dumps(state))
        runtime = ModelRuntime(self.configs)
        result = resume_saved_run(runtime, root)
        self.assertEqual(runtime.calls, 2)
        self.assertEqual(len(result["completed_steps"]), 4)

    def test_all_saved_steps_finalize_without_model_configuration(self):
        root = self.failed_run()
        resume_saved_run(ModelRuntime(self.configs), root)
        state_path = root / "run.json"
        state = json.loads(state_path.read_text())
        state["status"] = "running"
        state_path.write_text(json.dumps(state))
        runtime = ModelRuntime()
        self.assertEqual(resume_saved_run(runtime, root)["status"], "completed")
        self.assertEqual(runtime.calls, 0)

    def test_concurrent_resume_is_rejected_and_lock_released_after_failure(self):
        root = self.failed_run(calls=1)
        runtime = ModelRuntime(self.configs)
        entered, release = threading.Event(), threading.Event()
        errors = []
        original = runtime.execute

        def blocked(*args, **kwargs):
            entered.set()
            if not release.wait(5):
                raise RuntimeFailure("test deadline")
            return original(*args, **kwargs)

        def resume():
            try:
                resume_saved_run(runtime, root)
            except Exception as error:
                errors.append(error)

        with patch.object(runtime, "execute", side_effect=blocked):
            thread = threading.Thread(target=resume)
            thread.start()
            try:
                self.assertTrue(entered.wait(5))
                second = ModelRuntime(self.configs)
                with self.assertRaisesRegex(RuntimeFailure, "already"):
                    resume_saved_run(second, root)
                self.assertEqual(second.calls, 0)
            finally:
                release.set()
                thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(json.loads((root / "run.json").read_text())["status"], "completed")

    def test_legacy_metadata_path_traversal_and_gapped_steps_fail_closed(self):
        root = self.failed_run()
        state_path = root / "run.json"
        original = json.loads(state_path.read_text())
        runtime = ModelRuntime(self.configs)
        for mutation in ("version", "traversal", "gap"):
            state = json.loads(json.dumps(original))
            if mutation == "version":
                state.pop("format_version")
            elif mutation == "traversal":
                state["completed_steps"][0]["file"] = "../input.json"
            else:
                state["completed_steps"] = []
                (root / "01-A0.json").unlink()
            state_path.write_text(json.dumps(state))
            with self.subTest(mutation=mutation), self.assertRaises((RuntimeFailure, FileNotFoundError)):
                resume_saved_run(runtime, root)
        self.assertEqual(runtime.calls, 0)

    def test_single_role_failed_call_can_resume_and_success_is_not_repeated(self):
        self.server.http_status = 503
        runtime = ModelRuntime(self.configs)
        with self.assertRaises(RuntimeFailure):
            execute_and_save(runtime, "run-agent", "study", self.payload, self.temp.name, role="A1")
        root = next(Path(self.temp.name).iterdir())
        self.server.http_status = 200
        resumed = ModelRuntime(self.configs)
        self.assertEqual(resume_saved_run(resumed, root)["status"], "completed")
        self.assertEqual(resumed.calls, 1)
        state_path = root / "run.json"
        state = json.loads(state_path.read_text())
        state["status"] = "running"
        state_path.write_text(json.dumps(state))
        self.assertEqual(resume_saved_run(ModelRuntime(), root)["status"], "completed")

    def test_direct_x1_saved_execution_rejected_before_any_side_effect(self):
        configs = dict(self.configs, X1=ModelConfig(self.url, "local-model", "own-key", "reviewer"))
        runtime = ModelRuntime(configs)
        output = Path(self.temp.name) / "must-not-exist"
        with patch.object(runtime, "execute") as execute, patch.object(runtime._opener, "open") as request:
            with self.assertRaisesRegex(RuntimeFailure, "staged X1 workflow"):
                execute_and_save(runtime, "run-agent", "review", self.payload, output, role="X1")
            execute.assert_not_called()
            request.assert_not_called()
        self.assertFalse(output.exists())
        self.assertEqual(list(Path(self.temp.name).iterdir()), [])
        self.assertEqual(runtime.calls, 0)
        self.assertEqual(self.server.requests, [])

    def test_legacy_x1_resume_rejected_without_even_creating_a_lock(self):
        configs = dict(self.configs, X1=ModelConfig(self.url, "local-model", "own-key", "reviewer"))
        runtime = ModelRuntime(configs)
        root = Path(self.temp.name) / "old-x1"
        root.mkdir()
        for status in ("failed", "running"):
            for has_output in (False, True):
                for role, plan in (("X1", ["X1"]), ("X1", ["A1"]), ("A1", ["X1"])):
                    state = {"format_version": 1, "run_id": "old-x1", "status": status,
                             "command": "run-agent", "kind": "review", "role": role,
                             "include_external": False, "plan": plan, "completed_steps": []}
                    if has_output:
                        (root / "01-X1.json").write_text('{"role":"X1","status":"completed"}')
                        (root / "result.json").write_text('{"verdict":"return"}')
                    (root / "run.json").write_text(json.dumps(state))
                    before = {p.name: p.read_bytes() for p in root.iterdir()}
                    with self.subTest(status=status, has_output=has_output, role=role, plan=plan), \
                            patch.object(runtime._opener, "open") as request, \
                            self.assertRaisesRegex(RuntimeFailure, "staged X1 workflow"):
                        resume_saved_run(runtime, root)
                    request.assert_not_called()
                    self.assertEqual({p.name: p.read_bytes() for p in root.iterdir()}, before)
                    self.assertFalse((root / ".run.lock").exists())
        self.assertEqual(runtime.calls, 0)
        self.assertEqual(self.server.requests, [])

    def test_external_append_rejected_for_new_and_resumed_runs(self):
        runtime = ModelRuntime(self.configs)
        with self.assertRaisesRegex(RuntimeFailure, "append is disabled"):
            execute_and_save(runtime, "pipeline", "study", self.payload, self.temp.name, include_external=True)
        self.assertEqual(list(Path(self.temp.name).iterdir()), [])
        root = self.failed_run(calls=1)
        path = root / "run.json"
        state = json.loads(path.read_text())
        state["include_external"] = True
        state["plan"].append("X1")
        path.write_text(json.dumps(state))
        with self.assertRaisesRegex(RuntimeFailure, "append is disabled"):
            resume_saved_run(runtime, root)
        self.assertEqual(runtime.calls, 0)
