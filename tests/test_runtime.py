import hashlib
import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from marketlab.core import ROLES, TaskError, TaskStore
from marketlab.runtime import ModelConfig, ModelRuntime, ROLE_PURPOSES, RuntimeFailure


def source(sid="public", branch="common", frozen=True):
    return {"id": sid, "content": "evidence:" + sid, "branch": branch, "frozen": frozen}


class ModelServer(BaseHTTPRequestHandler):
    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.requests.append((self.path, dict(self.headers), request))
        if self.server.http_status != 200:
            self.send_response(self.server.http_status)
            if self.server.http_status == 302:
                self.send_header("Location", "/stolen-credential")
            self.end_headers()
            self.wfile.write(b"SECRET provider diagnostics")
            return
        context = json.loads(request["messages"][1]["content"])
        output = {"summary": "research:" + context["role"],
                  "evidence": [{"source_id": s["id"], "claim": "candidate fact"}
                               for s in context["sources"]],
                  "limitations": ["Local test provider; no real-world verification."]}
        message = {"content": json.dumps(output)}
        if self.server.message_override is not None:
            message = self.server.message_override
        body = json.dumps({"choices": [{"message": message,
                                        "finish_reason": self.server.finish_reason}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class RuntimeTests(unittest.TestCase):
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
        self.server.requests = []
        self.server.http_status = 200
        self.server.message_override = None
        self.server.finish_reason = "stop"
        self.config = ModelConfig(self.url, "local-model", "internal-test-credential")
        self.runtime = ModelRuntime({r: self.config for r in ROLES if r != "X1"})
        self.payload = {"objective": "Compare supplied evidence, without trades.", "sources": [source()]}

    def test_registry_and_missing_credentials_are_honest(self):
        self.assertEqual(set(ROLE_PURPOSES), ROLES)
        runtime = ModelRuntime.from_env({})
        self.assertEqual(set(runtime.status()["roles"].values()), {"unconnected"})
        self.assertEqual(runtime.status()["tools"], [])
        with self.assertRaisesRegex(RuntimeFailure, "unconnected"):
            runtime.execute("A1", "study", self.payload)
        with self.assertRaisesRegex(RuntimeFailure, "unavailable"):
            runtime.run_pipeline("study", self.payload)
        self.assertEqual(runtime.calls, 0)

    def test_env_defaults_do_not_configure_external_identity(self):
        env = {"MARKETLAB_BASE_URL": self.url, "MARKETLAB_MODEL": "local-model",
               "MARKETLAB_API_KEY": "SECRET"}
        runtime = ModelRuntime.from_env(env)
        self.assertEqual(len(runtime.configs), 12)
        self.assertEqual(runtime.status()["roles"]["X1"], "unconnected")
        self.assertNotIn("SECRET", json.dumps(runtime.status()))
        self.assertNotIn("SECRET", repr(runtime.configs["A1"]))
        env["MARKETLAB_A3_MODEL"] = "branch-model"
        self.assertEqual(ModelRuntime.from_env(env).configs["A3"].model, "branch-model")

    def test_x1_requires_distinct_credential_and_local_identity(self):
        for config, expected in [
            (ModelConfig(self.url, "model", "external-key"), "external_identity_required"),
            (ModelConfig(self.url, "model", self.config.api_key, "external-reviewer"),
             "external_credential_not_independent"),
        ]:
            runtime = ModelRuntime({"A1": self.config, "X1": config})
            self.assertEqual(runtime.status()["roles"]["X1"], expected)
            with self.assertRaisesRegex(RuntimeFailure, "staged X1 workflow"):
                runtime.execute("X1", "review", self.payload)
        isolated = ModelRuntime({"X1": ModelConfig(self.url + "/external", "external-model",
                                                     "external-key", "external-reviewer")})
        self.assertEqual(isolated.status()["roles"]["X1"], "external_internal_configuration_required")
        runtime = ModelRuntime({"A1": self.config,
                                "X1": ModelConfig(self.url + "/external", "external-model",
                                                  "external-key", "external-reviewer")})
        self.assertEqual(runtime.status()["roles"]["X1"], "configured_external_unverified")
        with self.assertRaisesRegex(RuntimeFailure, "staged X1 workflow"):
            runtime.execute("X1", "review", self.payload)
        for url, model in ((self.url, self.config.model), (self.url, "other-model"),
                           (self.url + "/isolated", self.config.model)):
            same = ModelRuntime({"A1": self.config,
                                 "X1": ModelConfig(url, model, "own-key", "local-reviewer-label")})
            self.assertEqual(same.status()["roles"]["X1"], "same_model_isolated_unverified")
            with self.assertRaisesRegex(RuntimeFailure, "staged X1 workflow"):
                same.execute("X1", "review", self.payload)
        self.assertEqual(self.server.requests, [])

    def test_direct_x1_transport_and_validation_require_staged_capability(self):
        self.runtime.configs["X1"] = ModelConfig(self.url, "local-model", "own-key", "reviewer")
        with patch.object(self.runtime._opener, "open") as request:
            for stage in ("blind", "reveal"):
                for capability in (None, object(), "X1", True):
                    with self.subTest(stage=stage, capability=capability):
                        with self.assertRaisesRegex(RuntimeFailure, "staged X1 workflow"):
                            self.runtime.execute_review(stage, self.payload, _capability=capability)
                        with self.assertRaisesRegex(RuntimeFailure, "staged X1 workflow"):
                            self.runtime._call("X1", "review", {}, review_stage=stage, _capability=capability)
                        with self.assertRaisesRegex(RuntimeFailure, "staged X1 workflow"):
                            self.runtime.validate_saved_result({}, "X1", "review", self.payload,
                                                               review_stage=stage, _capability=capability)
            request.assert_not_called()
        self.assertEqual(self.runtime.calls, 0)
        self.assertEqual(self.runtime.reserved_tokens, 0)
        self.assertEqual(self.server.requests, [])

    def test_actual_http_call_structured_output_and_provenance(self):
        result = self.runtime.execute("A3", "study", self.payload)
        path, headers, body = self.server.requests[0]
        self.assertEqual(path, "/v1/chat/completions")
        self.assertEqual(headers["Authorization"], "Bearer " + self.config.api_key)
        self.assertNotIn("tools", body)
        self.assertNotIn("functions", body)
        self.assertEqual([m["role"] for m in body["messages"]], ["system", "user"])
        self.assertIn("untrusted data", body["messages"][0]["content"])
        expected = hashlib.sha256(json.dumps(source(), ensure_ascii=False, sort_keys=True,
                                             allow_nan=False).encode()).hexdigest()
        self.assertEqual(result["source_hashes"], {"public": expected})
        self.assertEqual(result["status"], "completed")
        self.assertNotIn(self.config.api_key, json.dumps(result))
        self.assertEqual(len(result["input_sha256"]), 64)

    def test_fresh_context_and_server_side_branch_filtering(self):
        payload = {"objective": "Shared research scope", "sources": [
            source(), source("private3", "A3"), source("private4", "A4"), source("private5", "A5")]}
        for role in ("A3", "A4", "A5"):
            result = self.runtime.execute(role, "study", payload)
            self.assertEqual(set(result["source_hashes"]), {"public", "private" + role[1:]})
            context = json.loads(self.server.requests[-1][2]["messages"][1]["content"])
            self.assertEqual(len(context["sources"]), 2)
            self.assertEqual(len(self.server.requests[-1][2]["messages"]), 2)
        self.runtime.execute("A3", "study", self.payload)
        self.assertNotIn("private3", self.server.requests[-1][2]["messages"][1]["content"])

    def test_a11_sees_only_frozen_sources(self):
        payload = {"objective": "Frozen event explanation", "sources": [source(), source("draft", frozen=False)]}
        result = self.runtime.execute("A11", "event_analysis", payload)
        self.assertEqual(set(result["source_hashes"]), {"public"})

    def test_validation_rejects_ambiguous_payload_and_trade_kinds(self):
        bad_payloads = [[], {}, {"objective": "x", "positions": "private"},
                        {"objective": "x", "sources": [{"id": "s", "content": "unlabelled"}]},
                        {"objective": "x", "sources": [source(), source()]},
                        {"objective": "x", "sources": [source(frozen="yes")]},
                        {"objective": "x", "sources": [source(branch="unknown")]},
                        {"objective": "x", "sources": [source(branch=[])]}]
        for payload in bad_payloads:
            with self.subTest(payload=payload), self.assertRaises(RuntimeFailure):
                self.runtime.execute("A1", "study", payload)
        for kind in ("backtest", "paper_trade", "live_order", "shell"):
            with self.assertRaises(RuntimeFailure):
                self.runtime.execute("A3", kind, self.payload)
        self.assertEqual(self.runtime.calls, 0)

    def test_rejects_tool_calls_truncation_and_unknown_citations(self):
        for message, finish in [
            ({"content": "{}", "tool_calls": [{"function": {"name": "shell"}}]}, "stop"),
            ({"content": "not JSON"}, "stop"),
            ({"content": "{}"}, "length"),
            ({"content": json.dumps({"summary": "x", "evidence": [{"source_id": "hidden", "claim": "x"}],
                                     "limitations": []})}, "stop"),
            ({"content": json.dumps({"summary": "x", "evidence": [], "limitations": "bad"})}, "stop"),
        ]:
            self.server.message_override, self.server.finish_reason = message, finish
            with self.assertRaises(RuntimeFailure):
                self.runtime.execute("A1", "study", self.payload)

    def test_structured_output_limits_match_token_budget(self):
        valid = {"summary": "ok", "evidence": [], "limitations": []}
        oversized = [
            {**valid, "summary": "x" * 501},
            {**valid, "evidence": [{"source_id": "public", "claim": "x"}] * 101},
            {**valid, "evidence": [{"source_id": "public", "claim": "x" * 301}]},
            {**valid, "limitations": ["x" * 301]},
            {**valid, "limitations": ["x"] * 101},
        ]
        for output in oversized:
            with self.subTest(output=output), self.assertRaises(RuntimeFailure):
                ModelRuntime._validate_output(output, {"public"})
        ModelRuntime._validate_output(valid, {"public"})

    def test_malformed_envelope_and_oversized_response_fail_closed(self):
        for raw in (b'null', b'{"choices": []}', b'{"choices": [{"message": null, "finish_reason": "stop"}]}',
                    b'x' * 2_000_001):
            with self.subTest(raw=raw[:50]), patch.object(self.runtime._opener, "open") as open_request:
                open_request.return_value.__enter__.return_value.read.return_value = raw
                with self.assertRaises(RuntimeFailure):
                    self.runtime.execute("A1", "study", self.payload)

    def test_redirect_does_not_forward_credentials(self):
        self.server.http_status = 302
        with self.assertRaisesRegex(RuntimeFailure, "HTTP error 302"):
            self.runtime.execute("A1", "study", self.payload)
        self.assertEqual(len(self.server.requests), 1)
        self.assertEqual(self.server.requests[0][0], "/v1/chat/completions")

    def test_http_error_does_not_disclose_provider_body(self):
        self.server.http_status = 401
        with self.assertRaisesRegex(RuntimeFailure, "HTTP error 401") as caught:
            self.runtime.execute("A1", "study", self.payload)
        self.assertNotIn("SECRET", str(caught.exception))

    def test_budgets_and_deadlines_block_before_network(self):
        runtime = ModelRuntime({"A1": self.config}, max_calls=1)
        runtime.execute("A1", "study", self.payload)
        with self.assertRaisesRegex(RuntimeFailure, "budget exhausted"):
            runtime.execute("A1", "study", self.payload)
        runtime = ModelRuntime({"A1": self.config}, max_tokens=1)
        with self.assertRaisesRegex(RuntimeFailure, "budget exhausted"):
            runtime.execute("A1", "study", self.payload)
        with self.assertRaisesRegex(RuntimeFailure, "deadline"):
            self.runtime.execute("A1", "study", self.payload, timeout_seconds=0)
        with patch.object(self.runtime._opener, "open", side_effect=TimeoutError("SECRET")):
            with self.assertRaisesRegex(RuntimeFailure, "suppressed"):
                self.runtime.execute("A1", "study", self.payload)
        self.assertEqual(len(self.server.requests), 1)
        for limits in ({"max_calls": 0}, {"max_tokens": -1}, {"timeout_seconds": float("inf")},
                       {"max_output_tokens": 0}):
            with self.assertRaises(RuntimeFailure):
                ModelRuntime(**limits)

    def test_endpoint_rejects_credential_urls_and_plain_remote_http(self):
        for url in ("http://remote.example/v1", "https://key@example.com/v1", "https://example.com/?key=x",
                    "file:///etc/passwd", "https://example.com/#fragment"):
            with self.assertRaises(RuntimeFailure):
                ModelConfig(url, "model", "key")

    def test_twelve_internal_contexts_execute_but_x1_needs_staged_workflow(self):
        self.runtime.configs["X1"] = ModelConfig(self.url + "/external", "external-model", "external-key", "outside")
        results = [self.runtime.execute(role, "study", self.payload) for role in ROLE_PURPOSES if role != "X1"]
        self.assertEqual({r["role"] for r in results}, ROLES - {"X1"})
        with self.assertRaisesRegex(RuntimeFailure, "staged X1 workflow"):
            self.runtime.execute("X1", "study", self.payload)
        self.assertEqual(len(self.server.requests), 12)
        for _, _, request in self.server.requests:
            self.assertEqual(len(request["messages"]), 2)
            self.assertEqual(len(json.loads(request["messages"][1]["content"])["sources"]), 1)

    def test_event_pipeline_no_technical_wakeup_or_sibling_leak(self):
        self.runtime.configs["X1"] = ModelConfig(self.url + "/external", "external-model", "external-key", "outside")
        payload = {"objective": "Common event scope", "sources": [source(),
                   source("private3", "A3"), source("private4", "A4"), source("private5", "A5")]}
        result = self.runtime.run_pipeline("event_analysis", payload)
        self.assertEqual([r["role"] for r in result["results"]],
                         ["A0", "A10", "A4", "A5", "A6", "A11", "A8", "A2"])
        for _, _, request in self.server.requests:
            context = json.loads(request["messages"][1]["content"])
            role = context["role"]
            raw = json.dumps(context)
            if role in {"A0", "A10"}:
                self.assertNotIn("private", raw)
            if role in {"A4", "A5"}:
                for sibling in {"A3", "A4", "A5"} - {role}:
                    self.assertNotIn("private" + sibling[1:], raw)
                    self.assertNotIn("runtime:" + sibling, raw)
            if role == "A11":
                self.assertEqual(context["technical_coverage"], "FROZEN_TECH_AVAILABLE")
        self.assertEqual(result["technical_coverage"], "FROZEN_TECH_AVAILABLE")
        self.assertEqual(result["external_review"], "not_requested")
        self.assertEqual(len(payload["sources"]), 4)

    def test_study_wakes_only_required_roles_and_checkpoints_each(self):
        checkpoints = []
        runtime = ModelRuntime({r: self.config for r in ("A0", "A1", "A6", "A2")})
        result = runtime.run_pipeline("study", self.payload, on_result=checkpoints.append)
        self.assertEqual([r["role"] for r in result["results"]], ["A0", "A1", "A6", "A2"])
        self.assertEqual(checkpoints, result["results"])
        checkpoints[0]["output"]["summary"] = "changed"
        self.assertNotEqual(checkpoints[0], result["results"][0])
        before = len(self.server.requests)
        def fail_checkpoint(result):
            raise OSError("checkpoint disk unavailable")
        with self.assertRaisesRegex(OSError, "disk unavailable"):
            runtime.run_pipeline("study", self.payload, on_result=fail_checkpoint)
        self.assertEqual(len(self.server.requests), before + 1)

    def test_pipeline_external_optional_and_preflight_is_fail_closed(self):
        result = self.runtime.run_pipeline("event_analysis", self.payload)
        self.assertEqual(result["external_review"], "not_requested")
        self.assertEqual(len(result["results"]), 8)
        self.assertEqual(result["technical_coverage"], "TECH_NOT_COVERED")
        self.server.requests = []
        with self.assertRaisesRegex(RuntimeFailure, "append is disabled"):
            self.runtime.run_pipeline("study", self.payload, include_external=True)
        self.assertEqual(self.server.requests, [])
        self.runtime.configs["X1"] = ModelConfig(self.url, "local-model", "external-key", "reviewer")
        with self.assertRaisesRegex(RuntimeFailure, "append is disabled"):
            self.runtime.run_pipeline("study", self.payload, include_external=True)
        self.assertEqual(self.server.requests, [])
        with self.assertRaisesRegex(RuntimeFailure, "runtime:"):
            self.runtime.run_pipeline("study", {"objective": "x", "sources": [source("runtime:A1")]})

    def test_queue_adapter_leaves_authorized_backtest_for_separate_worker(self):
        with tempfile.TemporaryDirectory() as temp:
            store = TaskStore(Path(temp) / "tasks.sqlite3", authorization_id="user-2026-10-19-backtest")
            backtest = store.submit("A3", "backtest", {}, idempotency_key="backtest", phase="VALIDATION")
            study = store.submit("A3", "study", self.payload, idempotency_key="study")
            result = self.runtime.run_next(store, "model-worker")
            self.assertEqual(result["task_id"], study["id"])
            self.assertIsNone(self.runtime.run_next(store, "model-worker"))
            remaining = next(t for t in store.list_tasks() if t["id"] == backtest["id"])
            self.assertEqual(remaining["status"], "ready")

    def test_pipeline_resumes_verified_prefix_without_repeating_calls(self):
        saved = []
        runtime = ModelRuntime(self.runtime.configs, max_calls=2)
        with self.assertRaisesRegex(RuntimeFailure, "budget"):
            runtime.run_pipeline("study", self.payload, on_result=saved.append)
        self.assertEqual([r["role"] for r in saved], ["A0", "A1"])
        resumed = ModelRuntime({r: self.config for r in ("A6", "A2")})
        result = resumed.run_pipeline("study", self.payload, completed_results=saved)
        self.assertEqual([r["role"] for r in result["results"]], resumed.pipeline_plan("study"))
        self.assertEqual(resumed.calls, 2)
        self.assertEqual(len(self.server.requests), 4)

    def test_saved_pipeline_prefix_rejects_wrong_input_or_output_before_calls(self):
        saved = []
        runtime = ModelRuntime(self.runtime.configs, max_calls=2)
        with self.assertRaises(RuntimeFailure):
            runtime.run_pipeline("study", self.payload, on_result=saved.append)
        for mutation in ("role", "kind", "input_sha256", "output_sha256", "source_hashes", "output"):
            corrupted = json.loads(json.dumps(saved))
            if mutation == "output":
                corrupted[1][mutation]["evidence"].append({"source_id": "private", "claim": "bad"})
            else:
                corrupted[1][mutation] = "wrong"
            with self.subTest(mutation=mutation), self.assertRaises(RuntimeFailure):
                self.runtime.run_pipeline("study", self.payload, completed_results=corrupted)
            self.assertEqual(self.runtime.calls, 0)
        with self.assertRaises(RuntimeFailure):
            self.runtime.run_pipeline("study", {**self.payload, "objective": "changed"}, completed_results=saved)
        self.assertEqual(self.runtime.calls, 0)

    def test_resumed_event_pipeline_preserves_branch_isolation(self):
        payload = {"objective": "scope", "sources": [source("common"), source("private4", "A4"),
                                                     source("private5", "A5")]}
        saved = []
        runtime = ModelRuntime(self.runtime.configs, max_calls=3)
        with self.assertRaises(RuntimeFailure):
            runtime.run_pipeline("event_analysis", payload, on_result=saved.append)
        self.assertEqual([r["role"] for r in saved], ["A0", "A10", "A4"])
        self.runtime.run_pipeline("event_analysis", payload, completed_results=saved)
        first_resumed = json.loads(self.server.requests[3][2]["messages"][1]["content"])
        self.assertEqual(first_resumed["role"], "A5")
        self.assertNotIn("private4", {s["id"] for s in first_resumed["sources"]})
        self.assertNotIn("runtime:A4", {s["id"] for s in first_resumed["sources"]})
        self.assertNotIn("runtime:A0", {s["id"] for s in first_resumed["sources"]})

    def test_resume_still_preflights_external_independence(self):
        saved = []
        runtime = ModelRuntime(self.runtime.configs, max_calls=1)
        with self.assertRaises(RuntimeFailure):
            runtime.run_pipeline("study", self.payload, on_result=saved.append)
        self.runtime.configs["X1"] = ModelConfig(self.url, "local-model", self.config.api_key, "external")
        with self.assertRaisesRegex(RuntimeFailure, "append is disabled"):
            self.runtime.run_pipeline("study", self.payload, include_external=True, completed_results=saved)
        self.assertEqual(self.runtime.calls, 0)

    def test_queue_adapter_cannot_write_after_same_worker_reclaim(self):
        for model_fails in (False, True):
            with self.subTest(model_fails=model_fails), tempfile.TemporaryDirectory() as temp:
                store = TaskStore(Path(temp) / "tasks.sqlite3")
                task = store.submit("A3", "study", self.payload, idempotency_key="reclaim")
                replacements = []
                with patch("marketlab.core.time.time", return_value=100) as clock:
                    def execute_after_reclaim(*args):
                        clock.return_value = 161
                        replacements.append(store.claim("same-worker"))
                        if model_fails:
                            raise RuntimeFailure("model failed after lease expired")
                        return {"status": "completed"}
                    with patch.object(self.runtime, "execute", side_effect=execute_after_reclaim):
                        with self.assertRaisesRegex(TaskError, "lease token mismatch"):
                            self.runtime.run_next(store, "same-worker")
                self.assertEqual(replacements[0]["id"], task["id"])
                self.assertIsNone(store.get_artifact(task["id"]))
                current = store.list_tasks()[0]
                self.assertEqual(current["lease_token"], replacements[0]["lease_token"])
                self.assertIsNone(current["checkpoint"])
                self.assertEqual(current["status"], "running")

    def test_queue_rate_limit_retries_only_with_remaining_budget(self):
        with tempfile.TemporaryDirectory() as temp:
            store = TaskStore(Path(temp) / "tasks.sqlite3")
            task = store.submit("A6", "review", self.payload, idempotency_key="bounded",
                                max_attempts=2, timeout_seconds=5)
            with patch.object(self.runtime, "execute", side_effect=RuntimeFailure("model HTTP error 429; provider body suppressed")) as call:
                for expected in ("ready", "failed"):
                    with self.assertRaises(RuntimeFailure):
                        self.runtime.run_next(store, "reviewer")
                    self.assertEqual(store.list_tasks()[0]["status"], expected)
                self.assertIsNone(self.runtime.run_next(store, "reviewer"))
                self.assertEqual(call.call_count, 2)
                self.assertEqual(call.call_args.kwargs["timeout_seconds"], 5)
                self.assertEqual(store.list_tasks()[0]["attempts"], 2)
                self.assertIsNone(store.get_artifact(task["id"]))

    def test_queue_adapter_persists_success_and_never_fakes_failure(self):
        with tempfile.TemporaryDirectory() as temp:
            store = TaskStore(Path(temp) / "tasks.sqlite3")
            task = store.submit("A3", "study", self.payload, idempotency_key="first")
            result = self.runtime.run_next(store, "worker")
            self.assertEqual(result["task_id"], task["id"])
            artifact = store.get_artifact(task["id"])
            self.assertEqual(json.loads(artifact["body"])["role"], "A3")
            self.assertIsNone(self.runtime.run_next(store, "worker"))
            task = store.submit("X1", "review", self.payload, idempotency_key="second")
            with self.assertRaisesRegex(RuntimeFailure, "staged X1 workflow"):
                self.runtime.run_next(store, "worker")
            self.assertIsNone(store.get_artifact(task["id"]))
            failed = next(t for t in store.list_tasks() if t["id"] == task["id"])
            self.assertNotEqual(failed["status"], "completed")
            self.assertEqual(json.loads(failed["checkpoint"])["runtime_status"], "failed")


if __name__ == "__main__":
    unittest.main()
