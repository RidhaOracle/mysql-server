# Copyright (c) 2026, Oracle and/or its affiliates.
"""Exercise trusted review/OCA evidence with API-shaped responses, without network."""
import copy
import os
import unittest
from unittest.mock import MagicMock, patch
from scripts.ce_merge.github import GitHub, OcaVerificationBlocked
from scripts.ce_merge.pipeline import source
from scripts.ce_merge.policy import Blocked


class StartNotificationTests(unittest.TestCase):
    def test_each_request_gets_a_reaction_and_new_run_link(self):
        api = GitHub({})
        api.repo = MagicMock()
        for comment_id in (21, 22):
            url = f"https://github.com/org/ce/actions/runs/{comment_id + 100}"
            api.acknowledge(12, comment_id, url)
            reaction, link = api.repo.call_args_list[-2:]
            self.assertEqual(reaction.args, (f"/issues/comments/{comment_id}/reactions",
                                             "POST", {"content": "rocket"}))
            self.assertEqual(link.args[:2], ("/issues/12/comments", "POST"))
            self.assertIn("Integration requested.", link.args[2]["body"])
            self.assertIn(f"]({url})", link.args[2]["body"])

    def test_reaction_failure_still_posts_link(self):
        api = GitHub({})
        api.repo = MagicMock(side_effect=[Blocked("HTTP 403"), None])
        with self.assertLogs(level="WARNING"):
            api.acknowledge(12, 21, "https://github.com/org/ce/actions/runs/123")
        self.assertEqual(api.repo.call_args.args[:2], ("/issues/12/comments", "POST"))


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.pr = {"number": 12, "base": {"sha": "a" * 40}, "head": {"sha": "b" * 40},
                   "user": {"login": "contributor"}, "labels": [{"name": "OCA Verified"}]}
        self.review_decision = 'APPROVED'
        self.resolved = True
        self.permission = "write"
        self.role = "maintain"
        self.reviews = [{"user": {"login": "owner"}, "state": "APPROVED", "commit_id": "b" * 40}]
        self.events = [{"event": "labeled", "label": {"name": "OCA Verified"}, "actor": {"login": "owner"}}]
        self.api = GitHub({"repository": "org/ce", "oca_label": "OCA Verified"})
        self.api.repo = self.repo
        self.api.pages = lambda suffix: self.reviews if suffix.endswith("/reviews") else self.events
        self.api.request = self.request

    def repo(self, path, *args, **kwargs):
        if path.startswith("/collaborators/"):
            return {"permission": self.permission, "role_name": self.role}
        raise AssertionError(path)

    def request(self, method, path, payload):
        if "reviewThreads" in payload["query"]:
            value = {"reviewDecision": self.review_decision, "reviewThreads": {"nodes": [{"isResolved": self.resolved}],
                     "pageInfo": {"hasNextPage": False, "endCursor": None}}}
        else:
            raise AssertionError(payload["query"])
        return {"data": {"repository": {"pullRequest": value}}}

    def test_current_maintainer_review_passes_without_codeowners(self):
        self.api.reviewed(self.pr)
        self.api.oca(self.pr)

    def test_pull_refreshes_old_base_from_current_target_branch(self):
        self.pr["base"].update(ref="release/lts")
        calls = []
        def repo(path):
            calls.append(path)
            if path == "/pulls/12":
                return copy.deepcopy(self.pr)
            if path == "/branches/release%2Flts":
                return {"commit": {"sha": "c" * 40}}
            raise AssertionError(path)
        self.api.repo = repo
        pr = self.api.pull(12)
        self.assertEqual(pr["base"]["sha"], "c" * 40)
        self.assertEqual(pr["head"], self.pr["head"])
        self.assertEqual(calls, ["/pulls/12", "/branches/release%2Flts"])

    def test_pull_does_not_fall_back_to_old_base_when_branch_unavailable(self):
        self.pr["base"]["ref"] = "lts"
        def repo(path):
            if path == "/pulls/12":
                return copy.deepcopy(self.pr)
            raise Blocked("GitHub API returned HTTP 404")
        self.api.repo = repo
        with self.assertRaisesRegex(Blocked, "404"):
            self.api.pull(12)

    def test_pull_rejects_invalid_current_branch_sha(self):
        self.pr["base"]["ref"] = "lts"
        self.api.repo = lambda path: copy.deepcopy(self.pr) if path == "/pulls/12" else {"commit": {"sha": "invalid"}}
        with self.assertRaisesRegex(Blocked, "Invalid commit SHA"):
            self.api.pull(12)


    def test_no_review_exception_still_checks_change_requests_and_threads(self):
        self.reviews = []
        self.api.reviewed(self.pr, require_approval=False)
        self.reviews = [{"user": {"login": "owner"}, "state": "CHANGES_REQUESTED", "commit_id": "b" * 40}]
        with self.assertRaisesRegex(Blocked, 'requested changes'):
            self.api.reviewed(self.pr, require_approval=False)
        self.reviews = []
        self.resolved = False
        with self.assertRaisesRegex(Blocked, 'Unresolved'):
            self.api.reviewed(self.pr, require_approval=False)

    def test_resolved_threads_required(self):
        self.resolved = False
        with self.assertRaises(Blocked):
            self.api.reviewed(self.pr)

    def test_stale_and_dismissed_approvals_rejected(self):
        valid = copy.deepcopy(self.reviews)
        for update in ({"commit_id": "c" * 40}, {"state": "DISMISSED"}):
            self.reviews = copy.deepcopy(valid)
            self.reviews[0].update(update)
            with self.subTest(update=update), self.assertRaises(Blocked):
                self.api.reviewed(self.pr)

    def test_bot_does_not_filter_author_reviews(self):
        # Synthetic evidence: GitHub itself prevents author APPROVE reviews.
        self.reviews[0]["user"]["login"] = self.pr["user"]["login"]
        self.api.reviewed(self.pr)
        self.role = "read"
        with self.assertRaises(Blocked):
            self.api.reviewed(self.pr)

    def test_latest_change_request_revokes_approval(self):
        self.reviews.append(dict(self.reviews[0], state="CHANGES_REQUESTED"))
        with self.assertRaises(Blocked):
            self.api.reviewed(self.pr)

    def test_admin_reviewer_passes(self):
        self.role, self.permission = "admin", "admin"
        self.api.reviewed(self.pr)

    def test_integration_requires_write_access_or_higher(self):
        for role in ("write", "maintain", "admin"):
            self.role = role
            with self.subTest(role=role):
                self.assertTrue(self.api.can_integrate("collaborator"))
        for role in ("triage", "read", "none", None):
            self.role = role
            with self.subTest(role=role):
                self.assertFalse(self.api.can_integrate("collaborator"))

    def test_read_only_or_missing_role_cannot_approve(self):
        for role in ("triage", "read", "none", None):
            self.role = role
            with self.subTest(role=role), self.assertRaises(Blocked):
                self.api.reviewed(self.pr)

    def test_current_role_is_rechecked(self):
        self.api.reviewed(self.pr)
        self.role = "read"
        with self.assertRaises(Blocked):
            self.api.reviewed(self.pr)

    def test_another_maintainer_change_request_blocks_approval(self):
        self.reviews.append(dict(self.reviews[0], user={"login": "second-maintainer"}, state="CHANGES_REQUESTED"))
        with self.assertRaisesRegex(Blocked, "requested changes"):
            self.api.reviewed(self.pr)

    def test_write_collaborator_change_request_blocks_approval(self):
        self.role = "write"
        self.reviews.append(dict(self.reviews[0], user={"login": "collaborator"}, state="CHANGES_REQUESTED"))
        with self.assertRaisesRegex(Blocked, "requested changes"):
            self.api.reviewed(self.pr)

    def test_dismissed_change_request_no_longer_blocks(self):
        request = dict(self.reviews[0], user={"login": "second-maintainer"}, state="CHANGES_REQUESTED")
        self.reviews.extend([request, dict(request, state="DISMISSED")])
        self.api.reviewed(self.pr)

    def test_oca_label_requires_latest_trusted_verification(self):
        self.events[0]["actor"]["login"] = "collaborator"
        self.role = "write"
        self.api.oca(self.pr)
        self.role = "read"
        with self.assertRaisesRegex(OcaVerificationBlocked, r"Untrusted `OCA Verified`.*remove and reapply.*`/integrate`"):
            self.api.oca(self.pr)
        self.role = "write"
        self.events.append(dict(self.events[0], event="unlabeled"))
        with self.assertRaisesRegex(OcaVerificationBlocked, "Untrusted `OCA Verified`"):
            self.api.oca(self.pr)

    def test_legacy_oca_label_does_not_count(self):
        self.pr["labels"] = [{"name": "oca:verified"}]
        with self.assertRaisesRegex(OcaVerificationBlocked, r"Missing `OCA Verified`.*apply the label.*`/integrate`"):
            self.api.oca(self.pr)

    def test_oca_blocker_posts_recovery_on_the_original_pr(self):
        self.pr.update(state="open", draft=False, labels=[])
        self.pr["base"].update(ref="trunk", repo={"full_name": "org/ce"})
        self.api.pull = MagicMock(return_value=self.pr)
        self.api.comment = MagicMock()
        policy = {**self.api.policy, "branches": ["trunk"]}
        with patch.dict(os.environ, {"GITHUB_RUN_ID": "123"}):
            with self.assertRaises(OcaVerificationBlocked):
                source(self.api, policy, 12)
        pr, key, body = self.api.comment.call_args.args
        self.assertEqual(pr["number"], 12)
        self.assertEqual(key, "oca-verification")
        self.assertEqual(body, (
            "⚠️ **Integration blocked — OCA verification required.**\n\n"
            "Please ensure you have signed the [Oracle Contributor Agreement (OCA)]"
            "(https://oca.opensource.oracle.com) before retrying `/integrate`.\n\n"
            "[Integration run](https://github.com/org/ce/actions/runs/123)"
        ))


class IdentityAndReportingTests(unittest.TestCase):
    def setUp(self):
        environment = patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop("GITHUB_RUN_ID", None)
        self.api = GitHub({"repository": "example/ce", "bot_user_id": 42})
        self.api.repo = MagicMock()
        self.api.pages = MagicMock(return_value=[])
        self.pr = {"number": 1, "head": {"sha": "a" * 40}}

    def test_token_must_belong_to_the_configured_automation_account(self):
        self.api.request = MagicMock(return_value={"id": 42})
        self.api.verify_identity()
        self.api.request.return_value = {"id": 99}
        with self.assertRaisesRegex(Blocked, "configured automation account"):
            self.api.verify_identity()

    def test_status_uses_commit_statuses_and_deduplicates_unchanged_results(self):
        self.api.status(self.pr, "Merge check", "failure", "CI did not pass")
        self.api.repo.assert_called_once_with("/statuses/" + "a" * 40, "POST", {
            "context": "Merge check", "state": "failure", "description": "CI did not pass"})
        self.api.repo.reset_mock()
        status = {"context": "Merge check", "state": "failure", "description": "CI did not pass",
                  "creator": {"id": 42}, "created_at": "2026-10-01T10:00:00Z"}
        self.api.pages.return_value = [status]
        self.assertEqual(self.api.status(self.pr, "Merge check", "failure", "CI did not pass"), status)
        self.api.repo.assert_not_called()

    def test_bot_only_updates_its_own_progress_comments(self):
        marker = "<!-- ce-merge:readiness -->\n"
        spoof = {"id": 1, "body": marker + "Spoof", "user": {"id": 99}}
        self.api.pages.return_value = [spoof]
        self.api.comment(self.pr, "readiness", "Ready")
        self.api.repo.assert_called_once_with("/issues/1/comments", "POST", {"body": marker + "Ready"})
        self.api.repo.reset_mock()
        self.api.pages.return_value = [spoof, {"id": 2, "body": marker + "Old", "user": {"id": 42}}]
        self.api.comment(self.pr, "readiness", "Ready")
        self.api.repo.assert_called_once_with("/issues/comments/2", "PATCH", {"body": marker + "Ready"})

    def test_new_commands_and_reruns_preserve_previous_failure_comments(self):
        comments = [{"user": {"id": 42}, "body": "<!-- ce-merge:oca-verification -->\nOld"}]
        self.api.pages.return_value = comments
        for run, attempt in [("101", "1"), ("102", "1"), ("102", "2")]:
            with patch.dict(os.environ, GITHUB_RUN_ID=run, GITHUB_RUN_ATTEMPT=attempt):
                self.api.repo.reset_mock()
                self.api.comment(self.pr, "oca-verification", "OCA required")
                path, method, payload = self.api.repo.call_args.args
                self.assertEqual((path, method), ("/issues/1/comments", "POST"))
                comments.append({"id": len(comments), "user": {"id": 42}, **payload})
                self.api.comment(self.pr, "oca-verification", "OCA required")
                self.api.comment(self.pr, "failure", "Failed", fallback=True)
                self.api.repo.assert_called_once()

    def test_fallback_ignores_other_runs_and_non_bot_comments(self):
        with patch.dict(os.environ, GITHUB_RUN_ID="102", GITHUB_RUN_ATTEMPT="1"):
            self.api.pages.return_value = [
                {"user": {"id": 42}, "body": "<!-- ce-merge:101:1:preparation -->\nOld"},
                {"user": {"id": 99}, "body": "<!-- ce-merge:102:1:recovery -->\nSpoof"},
            ]
            self.api.comment(self.pr, "failure", "Failed", fallback=True)
            self.api.repo.assert_called_once_with("/issues/1/comments", "POST", {
                "body": "<!-- ce-merge:102:1:failure -->\nFailed"})

    def test_lost_comment_response_is_recovered_by_lookup(self):
        body = "<!-- ce-merge:operation:test -->\nComplete"
        self.api.repo.side_effect = ConnectionError("Lost response")
        with self.assertRaises(ConnectionError):
            self.api.comment(self.pr, "operation:test", "Complete")
        self.api.repo.reset_mock()
        self.api.pages.return_value = [{"id": 2, "body": body, "user": {"id": 42}}]
        self.api.comment(self.pr, "operation:test", "Complete")
        self.api.repo.assert_not_called()


if __name__ == "__main__":
    unittest.main()
