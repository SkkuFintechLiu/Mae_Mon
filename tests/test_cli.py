import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from marketlab.cli import _read_model_env, main


class ModelEnvFileTests(unittest.TestCase):
    def test_reads_export_assignments_without_shell_execution(self):
        with tempfile.TemporaryDirectory() as folder:
            marker = Path(folder) / "should-not-exist"
            path = Path(folder) / "model.env"
            path.write_text(
                '# comment\n'
                'export MARKETLAB_BASE_URL="https://api.example.com/v1"\n'
                "MARKETLAB_MODEL='test model'\n"
                f'MARKETLAB_API_KEY="$(touch {marker})"\n',
                encoding="utf-8",
            )
            values = _read_model_env(path)
            self.assertEqual(values["MARKETLAB_BASE_URL"], "https://api.example.com/v1")
            self.assertEqual(values["MARKETLAB_MODEL"], "test model")
            self.assertIn("$(touch", values["MARKETLAB_API_KEY"])
            self.assertFalse(marker.exists())

    def test_rejects_unknown_duplicate_and_typographic_values(self):
        cases = (
            "HOME=/tmp/nope\n",
            "MARKETLAB_MODEL=one\nMARKETLAB_MODEL=two\n",
            "MARKETLAB_MODEL=“bad quotes”\n",
        )
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "model.env"
            for content in cases:
                with self.subTest(content=content):
                    path.write_text(content, encoding="utf-8")
                    with self.assertRaises(ValueError):
                        _read_model_env(path)


if __name__ == "__main__":
    unittest.main()


class RefusalExitTests(unittest.TestCase):
    def test_denied_data_access_exits_nonzero_without_creating_a_run(self):
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / "run"
            argv = ["marketlab", "backtest", "--snapshot", "data/tencent/sh510300/2018-2025/bars.json",
                    "--output", str(output)]
            sandbox = os.getcwd()
            os.chdir(Path(__file__).resolve().parents[1])
            try:
                previous, sys.argv = sys.argv, argv
                try:
                    with contextlib.redirect_stderr(io.StringIO()) as stderr:
                        with self.assertRaises(SystemExit) as raised:
                            main()
                finally:
                    sys.argv = previous
            finally:
                os.chdir(sandbox)
            self.assertEqual(raised.exception.code, 1)
            self.assertIn("data access consent is not granted", stderr.getvalue())
            self.assertFalse(output.exists())


REPO = Path(__file__).resolve().parents[1]


def run_main(argv):
    """Run the CLI in-process with the repository as the working directory."""
    sandbox, previous = os.getcwd(), sys.argv
    os.chdir(REPO)
    sys.argv = ["marketlab", *argv]
    try:
        with contextlib.redirect_stderr(io.StringIO()) as stderr, \
                contextlib.redirect_stdout(io.StringIO()):
            main()
        return 0, stderr.getvalue()
    except SystemExit as error:
        return error.code, stderr.getvalue()
    finally:
        sys.argv = previous
        os.chdir(sandbox)


class BacktestConsentFlagTests(unittest.TestCase):
    """--consent on backtest is forwarded, defaults, and never bypasses a refusal."""

    def test_explicit_consent_path_is_forwarded_to_run_research(self):
        with tempfile.TemporaryDirectory() as folder:
            consent = Path(folder) / "consent.json"
            with mock.patch("marketlab.reports.run_research", return_value={}) as research:
                code, _ = run_main(["backtest", "--snapshot", "snap", "--output", folder,
                                    "--consent", str(consent)])
            self.assertEqual(code, 0)
            self.assertEqual(research.call_args.kwargs["consent_path"], str(consent))
            self.assertEqual(research.call_args.args[:3],
                             ("snap", folder, "config/backtest_baseline.json"))

    def test_missing_flag_falls_back_to_the_default_pending_consent(self):
        with tempfile.TemporaryDirectory() as folder:
            with mock.patch("marketlab.reports.run_research", return_value={}) as research:
                code, _ = run_main(["backtest", "--snapshot", "snap", "--output", folder])
            self.assertEqual(code, 0)
            self.assertEqual(research.call_args.kwargs["consent_path"],
                             "config/data_access_consent.json")

    def test_pending_default_consent_refuses_and_creates_no_run(self):
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / "run"
            code, stderr = run_main(["backtest", "--snapshot",
                                     "data/tencent/sh510300/2018-2025", "--output", str(output)])
            self.assertEqual(code, 1)
            self.assertIn("data access consent is not granted", stderr)
            self.assertFalse(output.exists())

    def test_consent_lacking_the_performance_purpose_is_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            consent = Path(folder) / "consent.json"
            consent.write_text(json.dumps({
                "schema_version": 1, "status": "granted",
                "provider": "Tencent public chart endpoint",
                "license_or_permission_reference": "unit-test fixture, not a real permission",
                "symbols": ["sh510300"], "data_start": "2018-01-01", "data_end": "2025-12-31",
                "local_raw_storage": True, "derived_historical_use": True, "redistribution": False,
                "permitted_purposes": ["local_historical_research"],
                "external_model_processing": False, "retention_until": "2099-12-31"}), encoding="utf-8")
            output = Path(folder) / "run"
            code, stderr = run_main(["backtest", "--snapshot",
                                     "data/tencent/sh510300/2018-2025", "--output", str(output),
                                     "--consent", str(consent)])
            self.assertEqual(code, 1)
            self.assertIn("performance", stderr)
            self.assertFalse(output.exists())


if __name__ == "__main__":
    unittest.main()


class OfflineResearchCommandTests(unittest.TestCase):
    def test_demo_runs_but_default_x1_consent_refuses_before_call(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / 'research'
            code, error = run_main(['research-demo', '--output', str(output)])
            self.assertEqual(code, 0, error)
            generated = list(output.iterdir())
            self.assertEqual(len(generated), 1)
            review = Path(directory) / 'reviews'
            code, error = run_main(['x1-code-blind', '--artifact-dir', str(generated[0]),
                                    '--output', str(review)])
            self.assertEqual(code, 1)
            self.assertIn('consent', error)
            self.assertFalse(review.exists())


class ReconcileCommandTests(unittest.TestCase):
    """The reconcile branch must call compare() with the two loaded bar lists."""

    def test_reconcile_passes_both_bar_lists_to_compare(self):
        bars = [{"date": "2020-01-02", "open": 1.0, "high": 1.1, "low": 0.9, "close": 1.0, "volume": 10.0},
                {"date": "2020-01-03", "open": 1.0, "high": 1.1, "low": 0.9, "close": 1.05, "volume": 12.0}]
        manifest = {"symbol": "sh510300", "provider": "Tencent public chart endpoint",
                    "first_date": "2020-01-02", "last_date": "2020-01-03"}
        manifests = dict(manifest, bars_sha256="a" * 64), dict(manifest, bars_sha256="b" * 64)
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / "recon"
            with mock.patch("marketlab.data.read_snapshot_manifest", side_effect=list(manifests)), \
                    mock.patch("marketlab.data.load_snapshot",
                               side_effect=[(bars, manifests[0]), (bars, manifests[1])]), \
                    mock.patch("marketlab.reconciliation.snapshot_declaration",
                               return_value={"sources": []}), \
                    mock.patch("marketlab.reconciliation.evaluate_coverage",
                               return_value={"performance_eligible": False}), \
                    mock.patch("marketlab.reconciliation.compare",
                               return_value={"difference_count": 0}) as compared:
                code, stderr = run_main(["reconcile", "--primary", folder, "--secondary", folder,
                                         "--output", str(output)])
            self.assertEqual(code, 0, stderr)
            self.assertEqual(compared.call_args.args, (bars, bars))
            self.assertEqual(compared.call_args.kwargs["window"],
                             {"start": "2020-01-02", "end": "2020-01-03"})
            saved = json.loads((output / "reconciliation.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["comparison"]["difference_count"], 0)
            self.assertEqual(saved["primary"]["bars_sha256"], "a" * 64)


if __name__ == "__main__":
    unittest.main()
