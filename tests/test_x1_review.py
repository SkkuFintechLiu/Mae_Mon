import contextlib
import io
import hashlib
import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from marketlab.cli import main
from marketlab.execution import execute_and_save
from marketlab.runtime import ModelConfig, ModelRuntime, RuntimeFailure
from marketlab.x1_review import begin_x1_review, reveal_x1_review


class ReviewServer(BaseHTTPRequestHandler):
    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        context = json.loads(request["messages"][1]["content"])
        stage = "reveal" if "Reveal stage:" in request["messages"][0]["content"] else "blind"
        self.server.requests.append((stage, context, request))
        if stage == "reveal":
            self.server.freeze_seen = (self.server.review_root / "blind-freeze.json").is_file()
        output = {"summary": "local mock assessment " + context["role"],
                  "evidence": [{"source_id": s["id"], "claim": "supplied evidence only"}
                               for s in context["sources"]],
                  "limitations": ["No independent verification."]}
        if stage == "reveal":
            output["verdict"] = self.server.verdict
        body = json.dumps({"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(output)}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class X1ReviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), ReviewServer)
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
        self.root = Path(self.temp.name)
        self.consent_path = self.root / "synthetic-consent.json"
        self.grant = {"schema_version": 1, "status": "granted", "provider": "synthetic-test-provider",
                      "symbols": ["synthetic"], "data_start": "2020-01-01", "data_end": "2030-01-01",
                      "local_raw_storage": True, "derived_historical_use": True, "redistribution": False,
                      "external_model_processing": True, "license_or_permission_reference": "synthetic fixture only",
                      "permitted_purposes": ["local_historical_research", "isolated_x1_review"],
                      "retention_until": "2099-12-31"}
        self.consent_path.write_text(json.dumps(self.grant))
        self.config = ModelConfig(self.url, "same-model", "internal-mock-key")
        self.configs = {r: self.config for r in ModelRuntime.pipeline_plan("study")}
        self.configs["X1"] = ModelConfig(self.url, "same-model", "distinct-x1-mock-key", "local-X1-label")
        self.payload = {"objective": "Assess supplied raw evidence, no trading.", "sources": [
            {"id": "issuer-filing", "content": "Raw frozen issuer evidence.", "branch": "common", "frozen": True}]}
        self.server.requests = []
        self.server.verdict = "limited_pass"
        self.server.freeze_seen = False
        self.run = self.make_run()
        self.runtime = ModelRuntime(self.configs)
        self.server.requests = []

    def begin(self, runtime, run_directory, output):
        return begin_x1_review(runtime, run_directory, output, consent_path=self.consent_path)

    def reveal(self, runtime, root):
        return reveal_x1_review(runtime, root, consent_path=self.consent_path)

    def make_run(self, payload=None):
        result = execute_and_save(ModelRuntime(self.configs), "pipeline", "study",
                                  self.payload if payload is None else payload, self.root / "internal")
        return Path(result["directory"])

    def blind(self):
        result = self.begin(self.runtime, self.run, self.root / "reviews")
        root = Path(result["directory"])
        self.server.review_root = root
        return root

    def test_same_model_two_fresh_contexts_and_durable_blind_freeze(self):
        root = self.blind()
        original_blind = (root / "blind.json").read_bytes()
        self.assertEqual(self.runtime.status()["roles"]["X1"], "same_model_isolated_unverified")
        stage, context, request = self.server.requests[0]
        self.assertEqual(stage, "blind")
        self.assertEqual(context["sources"], self.payload["sources"])
        self.assertEqual(len(request["messages"]), 2)
        self.assertNotIn("tools", request)
        self.assertIn("not verified your role", request["messages"][0]["content"])
        result = self.reveal(self.runtime, root)
        self.assertEqual(result["verdict"], "limited_pass")
        self.assertTrue(self.server.freeze_seen)
        self.assertEqual((root / "blind.json").read_bytes(), original_blind)
        stage, context, request = self.server.requests[1]
        self.assertEqual(stage, "reveal")
        self.assertEqual({s["id"] for s in context["sources"]},
                         {"issuer-filing", "review:blind", "review:author", "review:A6"})
        self.assertEqual(len(request["messages"]), 2)
        verdict = json.loads((root / "verdict.json").read_text())
        target = json.loads((self.run / "run.json").read_text())
        self.assertEqual(verdict["run_id"], target["run_id"])
        self.assertEqual(verdict["binding"]["steps"], target["completed_steps"])
        self.assertEqual(verdict["reviewer"]["identity"], "local-X1-label")
        self.assertNotIn("distinct-x1-mock-key", (root / "review.json").read_text())
        consent_sha = hashlib.sha256(self.consent_path.read_bytes()).hexdigest()
        for name in ("review.json", "blind-freeze.json", "verdict.json"):
            self.assertEqual(json.loads((root / name).read_text())["consent_sha256"], consent_sha)

    def test_default_pending_policy_blocks_both_stages_before_side_effects(self):
        output = self.root / "no-default-consent"
        with patch.object(self.runtime._opener, "open") as request:
            with self.assertRaisesRegex(RuntimeFailure, "consent"):
                begin_x1_review(self.runtime, self.run, output)
            with self.assertRaisesRegex(RuntimeFailure, "consent"):
                reveal_x1_review(self.runtime, output)
            request.assert_not_called()
        self.assertFalse(output.exists())
        self.assertEqual(self.runtime.calls, 0)

    def test_blind_requires_granted_and_explicit_external_processing_boolean(self):
        changes = ({"status": "pending"}, {"status": "deny"}, {"external_model_processing": False},
                   {"external_model_processing": "true"}, {"external_model_processing": 1},
                   {"external_model_processing": None})
        for change in changes:
            consent = dict(self.grant, **change)
            if change == {"external_model_processing": None}:
                consent.pop("external_model_processing")
            self.consent_path.write_text(json.dumps(consent))
            output = self.root / "no-consent"
            with self.subTest(change=change), patch.object(self.runtime._opener, "open") as request:
                with self.assertRaisesRegex(RuntimeFailure, "consent"):
                    self.begin(self.runtime, self.run, output)
                request.assert_not_called()
            self.assertFalse(output.exists())
        self.assertEqual(self.runtime.calls, 0)
        self.assertEqual(self.server.requests, [])

    def test_missing_x1_purpose_blocks_both_stages_before_network_or_side_effects(self):
        root = self.blind()
        frozen = {p.name: p.read_bytes() for p in root.iterdir()}
        output = self.root / "missing-x1-purpose"
        for external in (False, True):
            consent = dict(self.grant, permitted_purposes=["local_historical_research"],
                           external_model_processing=external)
            self.consent_path.write_text(json.dumps(consent))
            with self.subTest(external=external), patch.object(self.runtime._opener, "open") as request:
                with self.assertRaisesRegex(RuntimeFailure, "isolated_x1_review"):
                    self.begin(self.runtime, self.run, output)
                with self.assertRaisesRegex(RuntimeFailure, "isolated_x1_review"):
                    self.reveal(self.runtime, root)
                request.assert_not_called()
            self.assertFalse(output.exists())
            self.assertEqual({p.name: p.read_bytes() for p in root.iterdir()}, frozen)
            self.assertEqual(self.runtime.calls, 1)
            self.assertEqual(len(self.server.requests), 1)

    def test_changed_or_revoked_consent_blocks_reveal_and_preserves_blind(self):
        root = self.blind()
        original = self.consent_path.read_bytes()
        before = {p.name: p.read_bytes() for p in root.iterdir()}
        for change in ({"status": "pending"}, {"status": "deny"}, {"external_model_processing": False},
                       {"license_or_permission_reference": "different local assertion"}):
            self.consent_path.write_text(json.dumps(dict(self.grant, **change)))
            with self.subTest(change=change), patch.object(self.runtime._opener, "open") as request:
                with self.assertRaisesRegex(RuntimeFailure, "consent"):
                    self.reveal(self.runtime, root)
                request.assert_not_called()
            self.assertEqual({p.name: p.read_bytes() for p in root.iterdir()}, before)
            self.assertEqual(self.runtime.calls, 1)
        self.consent_path.write_bytes(original + b" ")
        with self.assertRaisesRegex(RuntimeFailure, "consent"):
            self.reveal(self.runtime, root)
        self.assertEqual(self.runtime.calls, 1)
        self.consent_path.write_bytes(original)
        self.assertEqual(self.reveal(self.runtime, root)["status"], "completed")

    def test_missing_consent_blocks_both_stages_without_network(self):
        root = self.blind()
        self.consent_path.unlink()
        before = self.runtime.calls
        with patch.object(self.runtime._opener, "open") as request:
            with self.assertRaisesRegex(RuntimeFailure, "consent"):
                self.begin(self.runtime, self.run, self.root / "missing-consent")
            with self.assertRaisesRegex(RuntimeFailure, "consent"):
                self.reveal(self.runtime, root)
            request.assert_not_called()
        self.assertEqual(self.runtime.calls, before)
        self.assertFalse((root / "verdict.json").exists())
        self.assertFalse((self.root / "missing-consent").exists())

    def test_consent_rechecked_immediately_before_blind_provider_call(self):
        from marketlab import x1_review
        real_freeze = x1_review._freeze
        def revoke(path, value):
            result = real_freeze(path, value)
            if path.name == "review.json":
                self.consent_path.write_text(json.dumps(dict(self.grant, status="deny")))
            return result
        with patch("marketlab.x1_review._freeze", side_effect=revoke), \
                patch.object(self.runtime._opener, "open") as request:
            with self.assertRaisesRegex(RuntimeFailure, "consent"):
                self.begin(self.runtime, self.run, self.root / "revoked")
            request.assert_not_called()
        self.assertEqual(self.runtime.calls, 0)
        root = next((self.root / "revoked").iterdir())
        self.assertFalse((root / "blind.json").exists())
        self.assertFalse((root / "blind-freeze.json").exists())

    def test_consent_rechecked_immediately_before_reveal_provider_call(self):
        root = self.blind()
        validate = self.runtime.validate_saved_result
        def revoke(result, role, *args, **kwargs):
            validate(result, role, *args, **kwargs)
            if role == "X1":
                self.consent_path.write_text(json.dumps(dict(self.grant, status="deny")))
        with patch.object(self.runtime, "validate_saved_result", side_effect=revoke), \
                patch.object(self.runtime._opener, "open") as request:
            with self.assertRaisesRegex(RuntimeFailure, "consent"):
                self.reveal(self.runtime, root)
            request.assert_not_called()
        self.assertEqual(self.runtime.calls, 1)
        self.assertFalse((root / "verdict.json").exists())

    def test_every_verdict_is_immutable_including_return_and_cannot_verify(self):
        for outcome in ("pass", "limited_pass", "return", "cannot_verify"):
            with self.subTest(outcome=outcome):
                root = self.blind()
                self.server.verdict = outcome
                result = self.reveal(self.runtime, root)
                self.assertEqual(result["verdict"], outcome)
                raw = (root / "verdict.json").read_bytes()
                before = self.runtime.calls
                self.server.verdict = "pass"
                with self.assertRaisesRegex(RuntimeFailure, "already frozen"):
                    self.reveal(self.runtime, root)
                self.assertEqual(self.runtime.calls, before)
                self.assertEqual((root / "verdict.json").read_bytes(), raw)

    def test_missing_blind_freeze_fails_before_reveal_network(self):
        root = self.blind()
        (root / "blind-freeze.json").unlink()
        before = self.runtime.calls
        with self.assertRaises(OSError):
            self.reveal(self.runtime, root)
        self.assertEqual(self.runtime.calls, before)
        self.assertFalse((root / "verdict.json").exists())

    def test_changed_x1_identity_key_or_model_rejected_before_network(self):
        root = self.blind()
        for identity, key, model in (("changed", "distinct-x1-mock-key", "same-model"),
                                     ("local-X1-label", "changed-key", "same-model"),
                                     ("local-X1-label", "distinct-x1-mock-key", "changed-model")):
            configs = dict(self.configs, X1=ModelConfig(self.url, model, key, identity))
            runtime = ModelRuntime(configs)
            with self.subTest(identity=identity, model=model), self.assertRaisesRegex(RuntimeFailure, "identity/configuration"):
                self.reveal(runtime, root)
            self.assertEqual(runtime.calls, 0)

    def test_missing_identity_key_or_same_internal_key_never_starts_blind(self):
        configs = [dict(self.configs, X1=ModelConfig(self.url, "same-model", "own-key")),
                   dict(self.configs, X1=ModelConfig(self.url, "same-model", self.config.api_key, "X1")),
                   {r: c for r, c in self.configs.items() if r != "X1"}]
        for config in configs:
            runtime = ModelRuntime(config)
            with self.assertRaises(RuntimeFailure):
                self.begin(runtime, self.run, self.root / "no-review")
            self.assertEqual(runtime.calls, 0)
        self.assertFalse((self.root / "no-review").exists())
        with self.assertRaises(RuntimeFailure):
            ModelConfig(self.url, "same-model", "", "X1")

    def test_nonraw_unfrozen_branch_and_agent_ids_rejected_before_blind_call(self):
        for change in ({"frozen": False}, {"branch": "A3"}, {"id": "runtime:A1"},
                       {"id": "A0"}, {"id": "author:A1"}, {"id": "A2:archive"}):
            with self.subTest(change=change):
                payload = json.loads(json.dumps(self.payload))
                payload["sources"][0].update(change)
                if change == {"id": "runtime:A1"}:
                    # Simulate an invalid archived input; no pipeline call is needed to test rejection.
                    raw = json.dumps(payload).encode()
                    input_path = self.run / "input.json"
                    old_input = input_path.read_bytes()
                    state_path = self.run / "run.json"
                    old_state = state_path.read_bytes()
                    state = json.loads(old_state)
                    state["input_sha256"] = hashlib.sha256(raw).hexdigest()
                    input_path.write_bytes(raw)
                    state_path.write_text(json.dumps(state))
                    run = self.run
                else:
                    run = self.make_run(payload)
                before = self.runtime.calls
                with self.assertRaisesRegex(RuntimeFailure, "raw common frozen"):
                    self.begin(self.runtime, run, self.root / "rejected")
                self.assertEqual(self.runtime.calls, before)
                if change == {"id": "runtime:A1"}:
                    input_path.write_bytes(old_input)
                    state_path.write_bytes(old_state)

    def test_run_input_step_blind_and_receipt_tampering_rejected_before_reveal(self):
        for target in ("run.json", "input.json", "03-A6.json", "blind.json", "blind-freeze.json", "review.json"):
            with self.subTest(target=target):
                root = self.blind()
                path = (self.run if target in {"run.json", "input.json", "03-A6.json"} else root) / target
                raw = path.read_bytes()
                path.chmod(0o600)
                path.write_bytes(raw + b" ")
                before = self.runtime.calls
                with self.assertRaises(RuntimeFailure):
                    self.reveal(self.runtime, root)
                self.assertEqual(self.runtime.calls, before)
                self.assertFalse((root / "verdict.json").exists())
                path.write_bytes(raw)

    def test_incomplete_run_or_missing_a6_is_not_reviewable(self):
        path = self.run / "run.json"
        state = json.loads(path.read_text())
        for mutation in ("incomplete", "missing-a6"):
            changed = json.loads(json.dumps(state))
            if mutation == "incomplete":
                changed["status"] = "failed"
            else:
                changed["completed_steps"].pop(2)
            path.write_text(json.dumps(changed))
            with self.assertRaises(RuntimeFailure):
                self.begin(self.runtime, self.run, self.root / "bad")
        self.assertEqual(self.runtime.calls, 0)

    def test_invalid_verdict_never_freezes_completion_and_keeps_blind(self):
        root = self.blind()
        blind = (root / "blind.json").read_bytes()
        self.server.verdict = "approved-by-server"
        with self.assertRaisesRegex(RuntimeFailure, "verdict"):
            self.reveal(self.runtime, root)
        self.assertFalse((root / "verdict.json").exists())
        self.assertEqual((root / "blind.json").read_bytes(), blind)
        self.server.verdict = "cannot_verify"
        self.assertEqual(self.reveal(self.runtime, root)["verdict"], "cannot_verify")

    def test_invalid_step_identity_even_with_updated_file_hash_fails_before_blind(self):
        path = self.run / "03-A6.json"
        artifact = json.loads(path.read_text())
        artifact["role"] = "A1"
        raw = json.dumps(artifact).encode()
        path.write_bytes(raw)
        state_path = self.run / "run.json"
        state = json.loads(state_path.read_text())
        state["completed_steps"][2]["sha256"] = hashlib.sha256(raw).hexdigest()
        state_path.write_text(json.dumps(state))
        with self.assertRaisesRegex(RuntimeFailure, "saved result"):
            self.begin(self.runtime, self.run, self.root / "invalid")
        self.assertEqual(self.runtime.calls, 0)
        self.assertFalse((self.root / "invalid").exists())

    def test_concurrent_reveal_cannot_overwrite_or_make_second_call(self):
        root = self.blind()
        entered = threading.Event()
        release = threading.Event()
        real_execute = self.runtime.execute_review
        errors = []
        def blocked(stage, payload, **kwargs):
            entered.set()
            if not release.wait(3):
                raise AssertionError("test reveal was not released")
            return real_execute(stage, payload, **kwargs)
        def reveal():
            try:
                self.reveal(self.runtime, root)
            except Exception as error:
                errors.append(error)
        with patch.object(self.runtime, "execute_review", side_effect=blocked):
            worker = threading.Thread(target=reveal)
            worker.start()
            try:
                self.assertTrue(entered.wait(3))
                with self.assertRaisesRegex(RuntimeFailure, "already being executed"):
                    self.reveal(self.runtime, root)
                self.assertEqual(self.runtime.calls, 1)
            finally:
                release.set()
                worker.join(3)
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(self.runtime.calls, 2)
        self.assertTrue((root / "verdict.json").is_file())

    def test_synthetic_consent_cannot_cover_real_symbols(self):
        root = self.blind()
        frozen = {p.name: p.read_bytes() for p in root.iterdir()}
        self.consent_path.write_text(json.dumps(dict(self.grant, symbols=["sh510300"])))
        with patch.object(self.runtime._opener, "open") as request:
            with self.assertRaisesRegex(RuntimeFailure, "synthetic X1 consent cannot cover real symbols"):
                self.begin(self.runtime, self.run, self.root / "real-symbol")
            with self.assertRaisesRegex(RuntimeFailure, "synthetic X1 consent cannot cover real symbols"):
                self.reveal(self.runtime, root)
            request.assert_not_called()
        self.assertFalse((self.root / "real-symbol").exists())
        self.assertEqual({p.name: p.read_bytes() for p in root.iterdir()}, frozen)

    def test_cli_routes_two_stages_and_rejects_old_append(self):
        marker = {"directory": "mock-only", "status": "blind_frozen"}
        with patch("marketlab.runtime.ModelRuntime.from_env", return_value=self.runtime), \
                patch("marketlab.x1_review.begin_x1_review", return_value=marker) as begin, \
                patch("sys.argv", ["marketlab", "x1-blind", "--run-dir", "target", "--output", "out"]), \
                contextlib.redirect_stdout(io.StringIO()):
            main()
            begin.assert_called_once_with(self.runtime, "target", "out",
                                          consent_path="config/data_access_consent.json")
        with patch("marketlab.runtime.ModelRuntime.from_env", return_value=self.runtime), \
                patch("marketlab.x1_review.reveal_x1_review", return_value=marker) as reveal, \
                patch("sys.argv", ["marketlab", "x1-reveal", "--review-dir", "review", "--consent", "c.json"]), \
                contextlib.redirect_stdout(io.StringIO()):
            main()
            reveal.assert_called_once_with(self.runtime, "review", consent_path="c.json")
        with patch("sys.argv", ["marketlab", "pipeline", "--input", "not-read", "--external-review"]), \
                patch("marketlab.runtime.ModelRuntime.from_env") as load, \
                contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            main()
        load.assert_not_called()
