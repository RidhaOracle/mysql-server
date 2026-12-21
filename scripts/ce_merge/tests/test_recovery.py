# Copyright (c) 2026, Oracle and/or its affiliates.
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from scripts.ce_merge.recovery import instructions, record_recovery, retry_command


class RecoveryTest(unittest.TestCase):
    def test_forward_conflict_includes_bundle_fork_and_remaining_options(self):
        report = {
            'pr': 100, 'branch': '9.7', 'base': 'a' * 40, 'incoming': 'b' * 40,
            'message': 'Conflict in 9.7', 'paths': ['sql/mysqld.cc'],
            'ref': 'refs/ce-candidates/0', 'prerequisites': ['8.4', '9.7'],
            'resolution': 115, 'actual_parents': ['c' * 40, 'b' * 40], 'requested': False,
        }
        message = instructions(report, 'example/ce', 'https://github.com', '42',
                               'https://github.com/example/ce/actions/runs/42/artifacts/7',
                               '/integrate #115 --null-merge=trunk')
        self.assertIn('destination tip differs', message)
        self.assertIn('sql/mysqld.cc', message)
        self.assertIn('/artifacts/7', message)
        self.assertIn('git fetch ./ce-merge-recovery-42/conflict.bundle refs/ce-candidates/0', message)
        self.assertIn('git push https://github.com/YOUR_FORK_OWNER/ce.git', message)
        self.assertIn('/integrate #<resolution-PR> --null-merge=trunk', message)
        self.assertNotIn('/integrate #115', message)

    def test_requested_preparation_drops_the_flag_from_the_retry(self):
        graph, github = Mock(), Mock()
        steps = [{'branch': '8.4', 'base_sha': 'a' * 40},
                 {'branch': '9.7', 'base_sha': 'b' * 40}]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            reason = record_recovery(graph, github, 100, 1, steps, 'c' * 40, {},
                                     path, requested=True)
            report = json.loads((path / 'recovery.json').read_text(encoding='utf-8'))
            graph.export_candidates.assert_called_once_with(steps[:1], path / 'conflict.bundle')
        message = instructions(report, 'example/ce', 'https://github.com', '42',
                               'https://github.com/example/ce/actions/runs/42/artifacts/7',
                               '/integrate --prepare-forward=9.7')
        self.assertIn('Forward merge candidate prepared for 9.7', str(reason))
        self.assertIn('`/integrate #<resolution-PR>`', message)
        self.assertNotIn('--prepare-forward', message)

    def test_retry_preserves_preview_for_later_branch(self):
        report = {'branch': '9.7', 'ref': 'refs/ce-candidates/0', 'resolution': None}
        self.assertEqual(retry_command('/integrate --prepare-forward=trunk', report),
                         '/integrate #<resolution-PR> --prepare-forward=trunk')
