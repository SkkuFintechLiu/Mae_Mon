import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from marketlab.runtime import ModelConfig, ModelRuntime, RuntimeFailure
from marketlab.research_loop import run_offline_research
from marketlab.x1_code_review import begin_x1_code_review, reveal_x1_code_review


class X1CodeReviewTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / "source"
        self.source.mkdir()
        self.consent = self.root / "consent.json"
        self.grant = {"schema_version": 1, "status": "granted", "provider": "synthetic-test-provider",
                      "symbols": ["synthetic"], "data_start": "2020-01-01", "data_end": "2030-01-01",
                      "local_raw_storage": True, "derived_historical_use": True, "redistribution": False,
                      "external_model_processing": True, "license_or_permission_reference": "synthetic fixture only",
                      "permitted_purposes": ["local_historical_research", "isolated_x1_review"],
                      "retention_until": "2099-12-31"}
        self.consent.write_text(json.dumps(self.grant))
        generated = Path(run_offline_research(self.root / 'generated')['directory'])
        for name in ('task.json', 'a9.json', 'a6.json', 'validation.json'):
            (self.source / name).write_bytes((generated / name).read_bytes())
        self.task = json.loads((self.source / 'task.json').read_text())
        self.artifact = json.loads((self.source / 'a9.json').read_text())
        self.audit = json.loads((self.source / 'a6.json').read_text())
        self.validation = json.loads((self.source / 'validation.json').read_text())
        url = "http://127.0.0.1:9999/v1"
        self.runtime = ModelRuntime({"A9": ModelConfig(url, "local", "internal"),
                                     "X1": ModelConfig(url, "local", "separate-key", "local-label")})
        self.seen = []

    def save(self, name, value):
        (self.source / name).write_text(json.dumps(value))

    def sha(self, name):
        return hashlib.sha256((self.source / name).read_bytes()).hexdigest()

    def begin(self):
        return begin_x1_code_review(self.runtime, self.source, self.root / "reviews", consent_path=self.consent)

    def reveal(self, directory):
        return reveal_x1_code_review(self.runtime, directory, consent_path=self.consent)

    def fake(self, stage, payload, *, _capability=None):
        self.seen.append((stage, payload))
        context = self.runtime._context("X1", "review", payload)
        from marketlab.runtime import _digest
        output = {"summary": "Synthetic assessment", "evidence": [], "limitations": ["Not independent"]}
        if stage == "reveal":
            output["verdict"] = "cannot_verify"
        return {"status": "completed", "role": "X1", "kind": "review", "model": "local",
                "connection": "same_model_isolated_unverified", "input_sha256": _digest(context),
                "source_hashes": {s["id"]: _digest(s) for s in context["sources"]},
                "output_sha256": _digest(output), "output": output, "review_stage": stage}

    def test_two_stages_frozen_binding_and_append_only_verdict(self):
        with patch.object(self.runtime, "execute_review", side_effect=self.fake):
            directory = Path(self.begin()["directory"])
            self.assertEqual([s["id"] for s in self.seen[0][1]["sources"]],
                             ["synthetic:invented-bars", "validation:trusted"])
            self.assertNotIn("Changing a later close", json.dumps(self.seen[0]))
            self.assertNotIn("Local deterministic audit", json.dumps(self.seen[0]))
            self.assertNotIn('Review only: this text is not executed', json.dumps(self.seen[0]))
            self.assertTrue((directory / "blind-freeze.json").is_file())
            result = self.reveal(directory)
            self.assertEqual(result["verdict"], "cannot_verify")
            self.assertIn('Review only: this text is not executed', json.dumps(self.seen[1]))
            self.assertEqual([s["id"] for s in self.seen[1][1]["sources"]],
                             ["synthetic:invented-bars", "validation:trusted", "review:blind", "review:A9", "review:A6"])
            self.assertEqual(json.loads((directory / "verdict.json").read_text())["binding"]["a9.json"],
                             self.sha("a9.json"))
            with self.assertRaisesRegex(RuntimeFailure, "already frozen"):
                self.reveal(directory)
            self.assertEqual(len(self.seen), 2)

    def test_pending_default_denies_before_call_or_directory(self):
        with patch.object(self.runtime, "execute_review", side_effect=self.fake):
            with self.assertRaisesRegex(RuntimeFailure, "consent"):
                begin_x1_code_review(self.runtime, self.source, self.root / "reviews")
            with self.assertRaisesRegex(RuntimeFailure, "consent"):
                reveal_x1_code_review(self.runtime, self.root / "reviews")
        self.assertEqual(self.seen, [])
        self.assertFalse((self.root / "reviews").exists())

    def test_mutated_source_consent_and_blind_archive_stop_reveal(self):
        with patch.object(self.runtime, "execute_review", side_effect=self.fake):
            directory = Path(self.begin()["directory"])
            for name in ("task.json", "a9.json", "validation.json", "a6.json"):
                file = self.source / name
                before = file.read_bytes()
                file.write_bytes(before + b" ")
                with self.subTest(name=name), self.assertRaises(RuntimeFailure):
                    self.reveal(directory)
                file.write_bytes(before)
            blind = directory / "blind.json"
            before = blind.read_bytes()
            blind.chmod(0o600)
            blind.write_bytes(before + b" ")
            with self.assertRaises(RuntimeFailure):
                self.reveal(directory)
            blind.write_bytes(before)
            self.consent.write_text(json.dumps(dict(self.grant, status="pending")))
            with self.assertRaisesRegex(RuntimeFailure, "consent"):
                self.reveal(directory)
        self.assertEqual(len(self.seen), 1)
        self.assertFalse((directory / "verdict.json").exists())

    def test_forged_source_checks_and_broader_consent_never_reach_model(self):
        with patch.object(self.runtime, 'execute_review', side_effect=self.fake):
            self.validation['checks'].append('A9 hypothesis and A6 opinion in blind stage')
            self.save('validation.json', self.validation)
            with self.assertRaisesRegex(RuntimeFailure, 'validation'):
                self.begin()
            self.validation['checks'].pop()
            self.save('validation.json', self.validation)
            self.task['sources'][0]['content'] = 'real行情 masquerading as invented bars'
            self.save('task.json', self.task)
            with self.assertRaisesRegex(RuntimeFailure, 'fixed invented task'):
                self.begin()
            self.task['sources'][0]['content'] = 'Invented 24-session path; no downloaded observations.'
            self.save('task.json', self.task)
            self.consent.write_text(json.dumps(dict(self.grant, symbols=['synthetic', '510300'])))
            with self.assertRaisesRegex(RuntimeFailure, 'synthetic fixture-only consent'):
                self.begin()
        self.assertEqual(self.seen, [])
        self.assertFalse((self.root / 'reviews').exists())

    def test_reject_links_traversal_and_unbound_validation_before_call(self):
        with patch.object(self.runtime, "execute_review", side_effect=self.fake):
            for change in ("https://bad.invalid/data", "../private", "/private"):
                self.artifact["method"] = change
                self.save("a9.json", self.artifact)
                self.validation["artifact_sha256"] = self.sha("a9.json")
                self.save("validation.json", self.validation)
                with self.subTest(change=change), self.assertRaisesRegex(RuntimeFailure, "links and file paths"):
                    self.begin()
            self.artifact["method"] = "Trusted future_path_invariance validator, future_close 9; code is review-only."
            self.save("a9.json", self.artifact)
            with self.assertRaisesRegex(RuntimeFailure, "validation"):
                self.begin()
            self.validation["artifact_sha256"] = self.sha("a9.json")
            self.save("validation.json", self.validation)
            self.task["sources"][0]["url"] = "https://bad.invalid"
            self.save("task.json", self.task)
            with self.assertRaisesRegex(RuntimeFailure, "links and file paths"):
                self.begin()
            self.task["sources"][0].pop("url")
            self.save("task.json", self.task)
            (self.source / "a9.json").unlink()
            (self.source / "a9.json").symlink_to(self.root / "private.json")
            with self.assertRaises(RuntimeFailure):
                self.begin()
        self.assertEqual(self.seen, [])
        self.assertFalse((self.root / "reviews").exists())


if __name__ == "__main__":
    unittest.main()
