import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from marketlab.automation_compatibility import OBSERVED_CONTRACTS, probe_compatibility


class AutomationCompatibilityTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / 'src').mkdir()

    def put(self, path, text):
        (self.root / path).write_text(text)

    def test_actual_inspected_rpc_contract_rejects_old_authority_call(self):
        # This fixture exercises detection, not a running plugin or a genuine source checkout.
        rpc = "return ctx.connection.rpc.handle('/dsh-automation', async (endpoint, payload, signal) => { return {} }, { authority: 'loopback' })"
        self.put('package.json', '{"version":"0.1.7"}')
        self.put('src/rpc.ts', rpc)
        self.put('src/index.ts', "export const inject = ['connection', 'tools']")
        result = probe_compatibility(self.root)
        self.assertEqual(result['status'], 'incompatible')
        self.assertEqual(result['blockers'], ['rpc'])
        self.assertEqual(result['end_to_end'], 'unverified')
        self.assertFalse(result['commit_identity_verified'])
        self.assertEqual(result['contracts'], OBSERVED_CONTRACTS)
        self.assertIn('peer: PeerScope', result['contracts']['connection'])
        evidence = next(x for x in result['sources'] if x['path'] == 'src/rpc.ts')
        self.assertEqual(evidence['sha256'], hashlib.sha256(rpc.encode()).hexdigest())
        self.assertIn('local_input', evidence['provenance'])

    def test_missing_contract_is_not_inferred_as_compatible(self):
        self.put('src/rpc.ts', "rpc.handle('x', f, { authority: 'loopback' })")
        result = probe_compatibility(self.root, contracts={})
        self.assertEqual(result['status'], 'unverified')
        self.assertIsNone(result['runtime_version'])
        self.assertTrue(all(c['status'] == 'unverified' for c in result['checks']))
        self.assertTrue(result['errors'])

    def test_all_required_domains_observed_without_runtime_passes(self):
        self.put('src/index.ts', "export const inject = ['webServer']; ctx.effect; 'agent/created'; 'agent/disposed'; service.dispose; loader.await")
        self.put('src/tools.ts', 'tools.register parameters execute')
        self.put('src/executor.ts', "setSandboxMode setApprovalPolicy tools.guard run_in_background sessions.flush 'turn/end' clearTimeout removeCancellationListener dispose")
        self.put('src/service.ts', 'resolveScope session.header.cwd workspaceRegistry.resolveByPath')
        result = probe_compatibility(self.root)
        self.assertEqual({c['category'] for c in result['checks']}, {'rpc', 'webServer_inject', 'lifecycle', 'tool', 'session_workspace', 'permissions', 'log_stop'})
        self.assertEqual(result['status'], 'unverified')
        self.assertTrue(all(c['status'] != 'passed' for c in result['checks']))
        self.assertEqual(result['runtime_execution'], 'not_performed')
        self.assertEqual(result['historical_observation']['activation'], 'failed')

    def test_webserver_direct_access_needs_inject_and_symlink_source_refused(self):
        self.put('src/index.ts', "export const inject = ['connection']; ctx.webServer.getOrigin()")
        self.assertIn('webServer_inject', probe_compatibility(self.root)['blockers'])
        with TemporaryDirectory() as outside:
            secret = Path(outside) / 'rpc.ts'
            secret.write_text('private source')
            (self.root / 'src/rpc.ts').symlink_to(secret)
            result = probe_compatibility(self.root)
            self.assertFalse(any(x['path'] == 'src/rpc.ts' for x in result['sources']))
            self.assertTrue(any('symlink' in x['error'] for x in result['errors']))

    def test_source_root_alias_resolved_before_bounded_symlink_checks(self):
        self.put('package.json', '{"version":"0.1.7"}')
        with TemporaryDirectory() as outside:
            alias = Path(outside) / 'source-alias'
            alias.symlink_to(self.root, target_is_directory=True)
            result = probe_compatibility(alias)
            self.assertEqual(result['plugin_version_claim'], '0.1.7')
            self.assertTrue(any(row['path'] == 'package.json' for row in result['sources']))

    def test_independent_executable_cli_reads_real_local_input(self):
        self.put('package.json', '{"version":"0.1.7"}')
        root = Path(__file__).resolve().parents[1]
        process = subprocess.run([sys.executable, '-B', '-m', 'marketlab.automation_compatibility', str(self.root)],
                                 cwd=root, capture_output=True, text=True, check=True,
                                 env={**os.environ, 'PYTHONDONTWRITEBYTECODE': '1'})
        report = json.loads(process.stdout)
        self.assertEqual(report['plugin_version_claim'], '0.1.7')
        self.assertEqual(report['end_to_end'], 'unverified')
        self.assertEqual(report['sources'][0]['path'], 'package.json')
