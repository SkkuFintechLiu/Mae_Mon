from contextlib import closing
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from marketlab.artifact_hygiene import cleanup_temporary, resolve_reference, scan_artifacts


class ArtifactHygieneTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def put(self, path, text='evidence'):
        p = self.root / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        return p

    def test_hash_duplicates_references_and_no_mutation(self):
        self.put('docs/a.md', '[plan](../runs/v4/plan.json#L2)\n[x][ref]\n[ref]: <space%20name.txt>\n`../tmp/file.txt`')
        self.put('docs/space name.txt', 'same')
        self.put('docs/copy.txt', 'same')
        self.put('runs/v4/plan.json', '{}')
        target = self.put('tmp/file.txt')
        report = scan_artifacts(self.root)
        rows = {x['path']: x for x in report['artifacts']}
        self.assertEqual(rows['runs/v4/plan.json']['classification'], 'preserve')
        self.assertIn('docs/a.md', rows['runs/v4/plan.json']['referenced_by'])
        self.assertIn('docs/a.md', rows['docs/space name.txt']['referenced_by'])
        self.assertEqual(rows['docs/copy.txt']['duplicates'], ['docs/space name.txt'])
        self.assertEqual(rows['tmp/file.txt']['sha256'], hashlib.sha256(target.read_bytes()).hexdigest())
        self.assertTrue(target.exists())
        self.assertEqual(report['deleted'], [])

    def test_csv_never_opened_and_retention_never_overridden(self):
        for p in ['data/market.csv', 'runs/raw_result.json', 'config/plan.json', 'audit/log.json', 'state.db', 'grants/x.json']:
            self.put(p)
        from marketlab import artifact_hygiene as module
        original = module._read
        def guarded(root, relative):
            self.assertFalse(relative.endswith('.csv'))
            return original(root, relative)
        decisions = {p.relative_to(self.root).as_posix(): {'classification': 'cleanup_candidate', 'confirmed_no_dependencies': True, 'confirmed_no_retention': True} for p in self.root.rglob('*') if p.is_file()}
        with patch.object(module, '_read', side_effect=guarded):
            rows = scan_artifacts(self.root, decisions=decisions)['artifacts']
        self.assertTrue(all(x['classification'] == 'preserve' for x in rows))
        self.assertIsNone(next(x for x in rows if x['path'].endswith('.csv'))['sha256'])

    def test_raw_data_only_inventory_and_protected_payloads_not_reference_parsed(self):
        import json
        from marketlab import artifact_hygiene as module
        secret = 'RAW_MARKET_SENTINEL_123.45'
        for path in ('data/payload.json', 'data/nested/quotes.txt', 'data/readme.md', 'data/value.csv'):
            self.put(path, secret + ' [leak](../tmp/target.txt)')
        self.put('runs/raw_result.json', '{"value": "' + secret + '", "ref": "../tmp/target.txt"}')
        self.put('config/plan.json', '{"ref": "../tmp/target.txt"}')
        self.put('runs/notes.md', '[target](../tmp/target.txt)')
        self.put('tmp/target.txt')
        original = module._read
        def guarded(root, relative):
            self.assertFalse(relative.startswith('data/'))
            return original(root, relative)
        with patch.object(module, '_read', side_effect=guarded):
            report = scan_artifacts(self.root, decisions={'data/payload.json': {'classification': 'merge'}})
        raw = [row for row in report['artifacts'] if row['path'].startswith('data/')]
        self.assertEqual(len(raw), 4)
        self.assertTrue(all(row['sha256'] is None and row['classification'] == 'preserve' and row['reason'] == 'raw_data_not_read' for row in raw))
        self.assertNotIn(secret, json.dumps(report))
        self.assertFalse(any(ref['source'].startswith(('data/', 'config/')) or ref['source'] == 'runs/raw_result.json' for ref in report['references']))
        self.assertTrue(any(ref['source'] == 'runs/notes.md' for ref in report['references']))
        self.assertTrue(next(row for row in report['artifacts'] if row['path'] == 'runs/raw_result.json')['sha256'])

    def test_decisions_require_both_clearances_and_no_incoming_reference(self):
        self.put('docs/a.md', '[x](../tmp/a.txt)')
        self.put('tmp/a.txt')
        self.put('tmp/b.txt')
        self.put('docs/old.md')
        clear = {'classification': 'cleanup_candidate', 'confirmed_no_dependencies': True, 'confirmed_no_retention': True}
        decisions = {'tmp/a.txt': clear, 'tmp/b.txt': clear, 'docs/old.md': {'classification': 'archive'}}
        rows = {x['path']: x for x in scan_artifacts(self.root, decisions=decisions)['artifacts']}
        self.assertEqual(rows['tmp/a.txt']['classification'], 'manual_review')
        self.assertEqual(rows['tmp/b.txt']['classification'], 'cleanup_candidate')
        self.assertEqual(rows['docs/old.md']['classification'], 'archive')
        decisions['tmp/b.txt'] = {'classification': 'cleanup_candidate', 'confirmed_no_dependencies': True}
        self.assertEqual(next(x for x in scan_artifacts(self.root, decisions=decisions)['artifacts'] if x['path'] == 'tmp/b.txt')['classification'], 'manual_review')

    def test_reference_and_scan_symlink_escape(self):
        with TemporaryDirectory() as outside:
            secret = Path(outside) / 'secret.txt'
            secret.write_text('do not read')
            (self.root / 'link.txt').symlink_to(secret)
            (self.root / 'dir').symlink_to(outside, target_is_directory=True)
            self.assertEqual(resolve_reference(self.root, 'docs/a.md', '../../outside.txt')['status'], 'escape')
            self.assertEqual(resolve_reference(self.root, 'a.md', 'link.txt')['status'], 'escape')
            self.assertEqual(resolve_reference(self.root, 'a.md', 'https://example.org/a')['status'], 'external')
            self.assertEqual(resolve_reference(self.root, 'a.md', '#heading')['status'], 'anchor')
            rows = scan_artifacts(self.root)['artifacts']
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]['reason'], 'symlink_not_read')
            self.assertIsNone(rows[0]['sha256'])

    def test_registry_tasks_effects_and_recovery_references_block_cleanup(self):
        import json
        import sqlite3
        target = self.put('tmp/debug.txt')
        digest = hashlib.sha256(target.read_bytes()).hexdigest()
        kwargs = dict(confirmed_no_dependencies=True, confirmed_no_retention=True, expected_sha256=digest, dry_run=False)
        database = self.root / 'registry.sqlite3'
        with closing(sqlite3.connect(database)) as db, db:
            db.execute('CREATE TABLE research_tasks(status TEXT, payload TEXT, checkpoint TEXT, execution_contract TEXT)')
            db.execute('CREATE TABLE tasks(status TEXT, payload TEXT, checkpoint TEXT)')
            db.execute('CREATE TABLE execution_effects(state TEXT)')
        cases = [
            ('research_tasks', 'running', '{}', None, None, 'active_registry_task'),
            ('research_tasks', 'claimed', '{}', None, None, 'active_registry_task'),
            ('tasks', 'leased', '{}', None, None, 'active_registry_task'),
            ('research_tasks', 'blocked', '{}', json.dumps({'recovery': 'tmp/debug.txt'}), None, 'registry_recovery_reference'),
            ('research_tasks', 'completed', '{}', None, json.dumps({'artifact': str(target)}), 'registry_recovery_reference'),
            ('tasks', 'done', json.dumps({'path': 'tmp/debug.txt'}), None, None, 'registry_recovery_reference'),
            ('research_tasks', 'blocked', 'not JSON', None, None, 'registry_inspection_failed'),
            ('research_tasks', 'mystery', '{}', None, None, 'unknown_registry_task_state'),
        ]
        for table, status, payload, checkpoint, contract, reason in cases:
            with self.subTest(table=table, status=status, reason=reason):
                with closing(sqlite3.connect(database)) as db, db:
                    db.execute('DELETE FROM research_tasks')
                    db.execute('DELETE FROM tasks')
                    if table == 'tasks':
                        db.execute('INSERT INTO tasks VALUES(?,?,?)', (status, payload, checkpoint))
                    else:
                        db.execute('INSERT INTO research_tasks VALUES(?,?,?,?)', (status, payload, checkpoint, contract))
                before = database.read_bytes()
                report = cleanup_temporary(self.root, 'tmp/debug.txt', **kwargs)
                self.assertFalse(report['deleted'])
                self.assertEqual(report['reason'], reason)
                self.assertEqual(database.read_bytes(), before)
                self.assertTrue(target.exists())
        with closing(sqlite3.connect(database)) as db, db:
            db.execute('DELETE FROM research_tasks')
            db.execute('DELETE FROM tasks')
            db.execute("INSERT INTO execution_effects VALUES('prepared')")
        self.assertEqual(cleanup_temporary(self.root, 'tmp/debug.txt', **kwargs)['reason'], 'uncertain_execution_effect')
        with closing(sqlite3.connect(database)) as db, db:
            db.execute("UPDATE execution_effects SET state='done'")
            db.execute("INSERT INTO research_tasks VALUES('ready','{}',NULL,NULL)")
        self.assertTrue(cleanup_temporary(self.root, 'tmp/debug.txt', **kwargs)['deleted'])

    def test_registry_inspection_error_fails_closed(self):
        target = self.put('tmp/debug.txt')
        self.put('broken.db', 'not sqlite')
        report = cleanup_temporary(self.root, 'tmp/debug.txt', confirmed_no_dependencies=True,
                                   confirmed_no_retention=True, expected_sha256=hashlib.sha256(target.read_bytes()).hexdigest(), dry_run=False)
        self.assertFalse(report['deleted'])
        self.assertEqual(report['reason'], 'registry_inspection_failed')
        self.assertTrue(target.exists())

    def test_controlled_cleanup_dry_run_hash_and_symlinks(self):
        target = self.put('tmp/scratch.txt')
        digest = hashlib.sha256(target.read_bytes()).hexdigest()
        kwargs = dict(confirmed_no_dependencies=True, confirmed_no_retention=True, expected_sha256=digest)
        self.assertEqual(cleanup_temporary(self.root, 'tmp/scratch.txt', **kwargs)['status'], 'dry_run')
        self.assertTrue(target.exists())
        self.assertFalse(cleanup_temporary(self.root, 'tmp/scratch.txt', expected_sha256=digest, dry_run=False)['deleted'])
        self.assertFalse(cleanup_temporary(self.root, 'tmp/scratch.txt', **{**kwargs, 'expected_sha256': 'wrong'}, dry_run=False)['deleted'])
        for path in ['tmp/../tmp/scratch.txt', str(target), 'config/plan.json']:
            self.assertFalse(cleanup_temporary(self.root, path, **kwargs, dry_run=False)['deleted'])
        with TemporaryDirectory() as outside:
            other = Path(outside) / 'scratch.txt'
            other.write_text('evidence')
            (self.root / 'tmp/link').symlink_to(outside, target_is_directory=True)
            self.assertFalse(cleanup_temporary(self.root, 'tmp/link/scratch.txt', **kwargs, dry_run=False)['deleted'])
            (self.root / 'tmp/filelink.txt').symlink_to(other)
            self.assertFalse(cleanup_temporary(self.root, 'tmp/filelink.txt', **kwargs, dry_run=False)['deleted'])
            self.assertTrue(other.exists())
        self.put('docs/dependency.md', '[scratch](../tmp/scratch.txt)')
        self.assertFalse(cleanup_temporary(self.root, 'tmp/scratch.txt', **kwargs, dry_run=False)['deleted'])
        self.put('docs/dependency.md', 'reference removed after review')
        self.assertTrue(cleanup_temporary(self.root, 'tmp/scratch.txt', **kwargs, dry_run=False)['deleted'])
        self.assertFalse(target.exists())
