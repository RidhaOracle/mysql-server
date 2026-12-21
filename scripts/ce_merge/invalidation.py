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


def check_request(api, github, number, comment):
    # issue_comment carries no head SHA. Use the original comment time even
    # on reruns. Treat ties conservatively because timestamps have second precision.
    since = comment["created_at"]
    updates = api.runs("ce-merge-invalidate", f"event=pull_request_target&created=%3E%3D{since}")
    for update in updates:
        if update["display_title"].startswith(f"PR {number} updated to "):
            message = ("Integration cancelled because the PR changed after the request. "
                       "Review the latest commit and post a fresh `/integrate` command.")
            github.comment({"number": number}, f"expired-{int(comment['id'])}", message)
            raise Blocked(message)


def invalidate(api, event, run_id):
    number = int(event["number"])
    before, after = sha(event["before"]), sha(event["after"])
    cutoff = api.repo(f"/actions/runs/{run_id}")["created_at"]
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
            body = (f'[Integration cancelled]({run["html_url"]}). A push changed PR #{number} '
                    f'from `{before[:12]}` to `{after[:12]}`.\n\n'
                    'Review the latest changes and post a fresh `/integrate` command '
                    'with the same options and any refreshed resolution PRs.')
            api.repo(f"/issues/{number}/comments", "POST", {"body": body})


if __name__ == "__main__":
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    require(event["action"] == "synchronize", "Expected a PR update")
    invalidate(Actions(), event, int(os.environ["GITHUB_RUN_ID"]))
