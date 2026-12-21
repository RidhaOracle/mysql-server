# Copyright (c) 2026, Oracle and/or its affiliates.
"""Check cancellation boundaries without issuing GitHub requests."""
import unittest
from unittest.mock import MagicMock, call

from scripts.ce_merge.invalidation import check_request, invalidate
from scripts.ce_merge.policy import Blocked


class InvalidationTests(unittest.TestCase):
    def setUp(self):
        self.api = MagicMock()
        self.event = dict(event="pull_request", path=".github/workflows/ce-merge-revision.yml",
                          display_title="PR 12 revision", head_repository={"id": 99},
                          head_branch="feature", head_sha="b" * 40, created_at="2026-12-21T10:00:01Z")
        self.pr = dict(state="open", head=dict(repo={"id": 99}, ref="feature", sha="b" * 40))
        self.comment = dict(id=42, created_at="2026-12-21T10:00:00Z",
                            body=" /integrate #44 ", user={"login": "owner"})
        self.run = dict(id=7, display_title="PR 12 comment 42", html_url="https://example/run/7")
        self.api.runs.side_effect = lambda workflow, query: [
            dict(self.run, display_title="PR 123 comment 42"), self.run
        ] if query.endswith(("queued", "in_progress")) else []
        self.api.repo.side_effect = lambda path, *args: (
            self.comment if path.startswith("/issues/comments/") else
            self.pr)

    def test_cancel_once_if_queued_run_starts_during_scan(self):
        invalidate(self.api, self.event)
        writes = [c.args for c in self.api.repo.call_args_list if len(c.args) > 1]
        self.assertEqual(len(writes), 2)
        self.assertEqual(writes[0], ("/actions/runs/7/cancel", "POST"))
        self.assertEqual(writes[1][:2], ("/issues/12/comments", "POST"))
        for text in ("bbbbbbbbbbbb", self.run["html_url"], "fresh `/integrate`"):
            self.assertIn(text, writes[1][2]["body"])

    def test_cancel_stale_null_merge_request(self):
        self.comment["body"] = "/integrate --null-merge=9.7,trunk"
        invalidate(self.api, self.event)
        self.api.repo.assert_any_call("/actions/runs/7/cancel", "POST")

    def test_run_completed_before_cancellation(self):
        self.api.repo.side_effect = [
            self.pr, self.comment,
            Blocked("GitHub API returned HTTP 409"), {"status": "completed"},
        ]
        invalidate(self.api, self.event)
        self.assertEqual(self.api.repo.call_args_list, [
            call("/pulls/12"), call("/issues/comments/42"),
            call("/actions/runs/7/cancel", "POST"), call("/actions/runs/7"),
        ])

    def test_ignore_fresh_unrelated_or_unauthorized_comments(self):
        for changes in (dict(created_at="2026-12-21T10:00:02Z"), dict(body="try /integrate"), {}):
            with self.subTest(changes=changes):
                self.api.can_integrate.return_value = bool(changes)
                original = self.comment
                self.comment = dict(original, **changes)
                invalidate(self.api, self.event)
                self.assertNotIn(call("/actions/runs/7/cancel", "POST"), self.api.repo.call_args_list)
                self.comment = original

    def test_forged_title_cannot_cancel_another_source(self):
        for changes in (dict(head_repository={"id": 100}), dict(head_branch="other")):
            invalidate(self.api, dict(self.event, **changes))
        self.api.runs.assert_not_called()

    def test_wrong_workflow_is_rejected(self):
        with self.assertRaises(Blocked):
            invalidate(self.api, dict(self.event, path=".github/workflows/other.yml"))
        self.api.repo.assert_not_called()

    def test_preexisting_head_and_unrelated_updates_allow_fresh_command(self):
        api, github = MagicMock(), MagicMock()
        github.pull.return_value = self.pr
        api.runs.side_effect = [[dict(self.event, head_repository={"id": 100})],
                                [dict(self.event, created_at="2026-12-21T09:59:59Z")]]
        self.assertEqual(check_request(api, github, 12, self.comment), "b" * 40)
        github.comment.assert_not_called()

    def test_missing_or_late_record_cannot_authorize_current_head(self):
        for records in ([], [self.event], [dict(self.event, created_at=self.comment["created_at"])]):
            api, github = MagicMock(), MagicMock()
            github.pull.return_value = self.pr
            api.runs.side_effect = [[], records]
            with self.assertRaisesRegex(Blocked, "fresh"):
                check_request(api, github, 12, self.comment)
            github.comment.assert_called_once()

    def test_rerun_after_force_push_back_blocks_even_if_cancellation_failed(self):
        api, github = MagicMock(), MagicMock()
        github.pull.return_value = self.pr
        api.runs.return_value = [dict(self.event, display_title="Untrusted", conclusion="failure")]
        with self.assertRaisesRegex(Blocked, "fresh"):
            check_request(api, github, 12, self.comment)
        self.assertIn("created=%3E%3D2026-12-21T10:00:00Z", api.runs.call_args.args[1])
        github.comment.assert_called_once()
