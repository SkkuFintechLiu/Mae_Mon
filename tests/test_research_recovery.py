"""Small checks for recovery's semantic loss detection and fail-closed CLI."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from marketlab import research_recovery as recovery
from marketlab.storage import StorageError, StorageManager


class ResearchRecoveryTests(unittest.TestCase):
    def test_retained_history_detects_equal_count_replacement(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            original, live = root / 'backup.sqlite3', root / 'live.sqlite3'
            for path in (original, live):
                with closing(sqlite3.connect(path)) as db, db:
                    db.execute('CREATE TABLE research (id TEXT PRIMARY KEY, record TEXT)')
                    db.execute("INSERT INTO research VALUES ('historical', 'original evidence')")
            inventory = root / 'inventory.json'
            inventory.write_text(json.dumps([{'source': 'old-path', 'backup': str(original)}]))
            storage = SimpleNamespace(config={'inventory_path': str(inventory)}, database_path=lambda _: live)
            self.assertEqual(recovery._retained_history(storage), {'old-path:research': 1})
            with closing(sqlite3.connect(live)) as db, db:
                db.execute("UPDATE research SET record='same count, different evidence'")
            with self.assertRaisesRegex(ValueError, 'historical rows missing or changed'):
                recovery._retained_history(storage)

    def test_identity_survives_independent_connections_but_not_lost_records(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            queue, memory = root / 'queue.sqlite3', root / 'memory.sqlite3'
            for path, names in ((queue, ('research_tasks', 'strategy_registry', 'strategy_reproductions')),
                                (memory, ('research', 'knowledge'))):
                with closing(sqlite3.connect(path)) as db, db:
                    for table in names:
                        db.execute('CREATE TABLE ' + table + ' (id TEXT)')
                        db.execute('INSERT INTO ' + table + " VALUES ('retained')")
            storage = SimpleNamespace(queue_path=queue, memory_path=memory)
            before = recovery._identity(storage)
            self.assertEqual(recovery._identity(storage), before)
            with closing(sqlite3.connect(memory)) as db, db:
                db.execute('DELETE FROM research')
            self.assertNotEqual(recovery._identity(storage), before)

    def test_cli_missing_storage_does_not_create_database_to_record_its_own_loss(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / 'storage.json'
            config.write_text(json.dumps({'schema_version': 1, 'project_id': 'missing',
                'source_root': str(root / 'project'), 'state_root': str(root / 'state'),
                'backup_root': str(root / 'backups'), 'inventory_path': str(root / 'backups/inventory.json'),
                'active_namespace': 'v4'}))
            storage = StorageManager(config)
            with patch.object(recovery, 'StorageManager', return_value=storage), \
                    patch('sys.argv', ['recovery', 'status']), patch('builtins.print'):
                with self.assertRaises(SystemExit) as raised:
                    recovery.main()
            self.assertEqual(raised.exception.code, 2)
            self.assertFalse(storage.root.exists())
            self.assertFalse(storage.queue_path.exists())
            with self.assertRaises(StorageError):
                storage.verify()


if __name__ == '__main__':
    unittest.main()
