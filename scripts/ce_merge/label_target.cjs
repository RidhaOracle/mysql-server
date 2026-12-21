// Copyright (c) 2026, Oracle and/or its affiliates.
// Called only from the default branch. A PR can choose its run title, so
// use the number as a lookup hint and check GitHub's source metadata.
const { branches } = require('../../.github/ce-merge-policy.json');

module.exports = async function labelTarget(context, github) {
  const { workflow_run: run, repository } = context.payload;
  if (run.event !== 'pull_request' ||
      run.path !== '.github/workflows/ce-merge-revision.yml' ||
      run.repository?.id !== repository.id || !run.head_repository?.id) return null;

  const match = /^PR ([1-9][0-9]*) revision$/.exec(run.display_title);
  if (!match || !Number.isSafeInteger(Number(match[1]))) return null;
  const { data: pull } = await github.rest.pulls.get({
    ...context.repo, pull_number: Number(match[1]),
  });
  if (pull.state !== 'open' || pull.base.repo.id !== repository.id ||
      !branches.includes(pull.base.ref) || pull.head.repo?.id !== run.head_repository.id ||
      pull.head.ref !== run.head_branch || pull.head.sha !== run.head_sha) return null;
  return pull;
};
