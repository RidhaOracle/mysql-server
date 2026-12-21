# Copyright (c) 2026, Oracle and/or its affiliates.
"""Expire integration commands when GitHub records a new PR revision."""
import json
import os
import re
from pathlib import Path

from .github import GitHub
from .policy import Blocked, require, sha


class Actions(GitHub):
    def __init__(self):
        super().__init__({"repository": os.environ["GITHUB_REPOSITORY"]})

    def token(self):
        return os.environ["GH_TOKEN"]

    def runs(self, workflow, query):
        runs = self.pages(f"/actions/workflows/{workflow}.yml/runs?{query}", "workflow_runs")
        require(len(runs) < 1000, "Too many matching workflow runs. Post a fresh /integrate.")
        return runs


def matches_source(run, head):
    return ((run.get("head_repository") or {}).get("id") == head["repo"]["id"]
            and run["head_branch"] == head["ref"])


def check_request(api, github, number, comment):
    # GitHub supplies the revision metadata, even if the cancellation job fails.
    # Do not trust a PR-controlled run title, artifact or commit timestamp.
    head = github.pull(number)["head"]
    current = sha(head["sha"])
    since = comment["created_at"]
    updates = api.runs("ce-merge-revision", f"event=pull_request&created=%3E%3D{since}")
    if any(matches_source(run, head) for run in updates):
        message = ("Integration cancelled because the PR changed after the request. "
                   "Review the latest commit and post a fresh `/integrate` command.")
        github.comment({"number": number}, f"expired-{int(comment['id'])}", message)
        raise Blocked(message)
    revisions = api.runs("ce-merge-revision", f"event=pull_request&head_sha={current}")
    if not any(matches_source(run, head) and run["created_at"] < since
               and run["head_sha"] == current for run in revisions):
        message = ("Integration blocked. No revision record for the current commit predates this request. "
                   "Wait for Integration PR revision or reopen the PR to create a record, "
                   "then post a fresh `/integrate` command.")
        github.comment({"number": number}, f"expired-{int(comment['id'])}", message)
        raise Blocked(message)
    return current


def invalidate(api, run):
    require(run["event"] == "pull_request" and
            run["path"] == ".github/workflows/ce-merge-revision.yml",
            "Unexpected source workflow")
    # The title is only a lookup hint. Verify the source independently,
    # including for forks where workflow_run.pull_requests can be empty.
    match = re.fullmatch(r"PR ([1-9][0-9]*) revision", run["display_title"])
    require(match, "Unexpected revision title")
    number = int(match[1])
    pr = api.repo(f"/pulls/{number}")
    if pr["state"] != "open" or not matches_source(run, pr["head"]):
        return
    after = sha(run["head_sha"])
    cutoff = run["created_at"]
    seen = set()
    for status in ("requested", "waiting", "pending", "queued", "in_progress"):
        for run in api.runs("ce-merge", f"event=issue_comment&status={status}"):
            match = re.fullmatch(fr"PR {number} comment ([0-9]+)", run["display_title"])
            if not match or run["id"] in seen:
                continue
            seen.add(run["id"])
            try:
                comment = api.repo(f"/issues/comments/{match[1]}")
            except Blocked as error:
                if str(error) == "GitHub API returned HTTP 404":
                    continue  # Deleted comments cannot authorize an integration.
                raise
            body = comment["body"].strip()
            if (comment["created_at"] > cutoff or
                    not (body == "/integrate" or body.startswith("/integrate ")) or
                    not api.can_integrate(comment["user"]["login"])):
                continue
            path = f'/actions/runs/{run["id"]}'
            try:
                api.repo(path + "/cancel", "POST")
            except Blocked:
                if api.repo(path)["status"] == "completed":
                    continue
                raise
            body = (f'[Integration cancelled]({run["html_url"]}). PR #{number} was updated '
                    f'to `{after[:12]}`.\n\n'
                    'Review the latest changes and post a fresh `/integrate` command '
                    'with the same options and any refreshed resolution PRs.')
            api.repo(f"/issues/{number}/comments", "POST", {"body": body})


if __name__ == "__main__":
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    require(event["action"] == "requested", "Expected a workflow request")
    invalidate(Actions(), event["workflow_run"])
