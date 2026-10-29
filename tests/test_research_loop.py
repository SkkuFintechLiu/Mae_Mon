"""Offline research cycle is bounded, archived, and cannot call a model or real data."""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from marketlab.core import TaskStore
from marketlab.research_loop import run_offline_research


class OfflineResearchTests(unittest.TestCase):
    def test_generated_cycle_archives_bound_validation_and_ordered_tasks(self):
        with tempfile.TemporaryDirectory() as directory, \
             patch('marketlab.learning.load_snapshot', side_effect=AssertionError('real data')), \
             patch('socket.socket', side_effect=AssertionError('network')), \
             patch('marketlab.runtime.ModelRuntime._call', side_effect=AssertionError('model')):
            output = run_offline_research(Path(directory) / 'research')
            root = Path(output['directory'])
            self.assertEqual(output['status'], 'offline_complete')
            self.assertEqual(output['validation'], 'passed')
            self.assertEqual(output['x1_status'], 'not_run')
            self.assertEqual(output['model_roles_called'], [])
            task = (root / 'task.json').read_bytes()
            artifact = (root / 'a9.json').read_bytes()
            validation = json.loads((root / 'validation.json').read_text())
            self.assertEqual(validation['task_sha256'], hashlib.sha256(task).hexdigest())
            self.assertEqual(validation['artifact_sha256'], hashlib.sha256(artifact).hexdigest())
            self.assertEqual(json.loads(artifact)['spec'],
                             {'version': 1, 'experiment': 'future_path_invariance', 'future_close': 9})
            self.assertEqual(json.loads((root / 'code-review.txt.json').read_text())['mode'],
                             'REVIEW_ONLY_NOT_EXECUTED')
            evidence = json.loads((root / 'evidence.json').read_text())
            self.assertTrue(evidence['validator']['verified'])
            self.assertFalse(evidence['validator']['model_code_executed'])
            self.assertFalse(evidence['validator']['performance_computed'])
            self.assertEqual(evidence['validator']['network_calls'], 0)
            self.assertEqual(json.loads((root / 'next.json').read_text())['selection'],
                             'manual_review_required')
            rows = TaskStore(root / 'tasks.sqlite3').list_tasks()
            self.assertEqual([row['role'] for row in rows],
                             ['A0', 'A0', 'A9', 'A9', 'A9', 'A6', 'A2', 'A0'])
            self.assertEqual({row['status'] for row in rows}, {'completed'})
            self.assertEqual([json.loads(row['depends_on']) for row in rows],
                             [[]] + [[row['id']] for row in rows[:-1]])
            self.assertTrue(all(row['max_attempts'] == 1 and row['timeout_seconds'] == 30
                                for row in rows))
            self.assertEqual({row['name'] for row in (TaskStore(root / 'tasks.sqlite3').get_artifact(
                             task['id']) for task in rows)},
                             {'task.json', 'feasibility.json', 'a9.json', 'code-review.txt.json',
                              'validation.json', 'a6.json', 'evidence.json', 'next.json'})


if __name__ == '__main__':
    unittest.main()
