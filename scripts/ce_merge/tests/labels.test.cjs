// Copyright (c) 2026, Oracle and/or its affiliates.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const root = path.resolve(__dirname, '../../..');
const load = require('node:module').createRequire(path.join(root, 'workflow.cjs'));
const { branches } = load('./.github/ce-merge-policy.json');
const AsyncFunction = Object.getPrototypeOf(async () => {}).constructor;

function script(name) {
  const text = fs.readFileSync(path.join(root, '.github/workflows', name + '.yml'), 'utf8');
  assert.match(text, /workflow_run:\s+workflows: \[Integration PR revision\]\s+types: \[requested\]/);
  assert.doesNotMatch(text, /pull_request_target|head_sha|head_branch/);
  assert.ok(text.includes('ref: ${{ github.sha }}'));
  if (name === 'labeler') assert.ok(text.includes('pr-number: ${{ steps.target.outputs.number }}'));
  const body = text.match(/script: \|\n((?: {12}.*\n|\n)+)/)[1];
  return new AsyncFunction('context', 'github', 'core', 'require', body);
}

const label = script('labeler');
const reset = script('reset-pr-head-state');

async function exercise(action, { base = 'trunk', changes = {}, statuses = [] } = {}) {
  const repository = { id: 1 };
  const head = { repo: { id: 2 }, sha: 'a'.repeat(40), ref: 'feature' };
  const pull = { number: 7, state: 'open', base: { repo: repository, ref: base }, head };
  const run = {
    event: 'pull_request', path: '.github/workflows/ce-merge-revision.yml',
    repository, display_title: 'PR 7 revision', head_repository: head.repo,
    head_branch: head.ref, head_sha: head.sha, pull_requests: [], ...changes,
  };
  const context = { repo: { owner: 'org', repo: 'server' }, payload: { repository, workflow_run: run } };
  const removed = [], created = [], outputs = {};
  const core = { info() {}, setOutput(key, value) { outputs[key] = value; } };
  const github = {
    rest: {
      pulls: { get({pull_number}) { assert.equal(pull_number, 7); return { data: pull }; } },
      repos: { listCommitStatusesForRef: 'statuses' },
      issues: {
        listLabelsForRepo: 'labels',
        createLabel({name}) { created.push(name); },
        removeLabel({issue_number, name}) {
          assert.equal(issue_number, 7);
          removed.push(name);
          if (name === 'Build Passed') throw { status: 404 };
        },
      },
    },
    paginate(method, params) {
      if (method === 'labels') return [];
      assert.equal(params.ref, head.sha);
      return statuses;
    },
  };
  await action(context, github, core, load);
  return { removed, created, outputs };
}

test('area labeling accepts fork PRs on all policy branches', async () => {
  for (const base of branches) {
    const result = await exercise(label, { base });
    assert.deepEqual(result.outputs, { number: 7 });
    assert.deepEqual(result.created, ['InnoDB', 'Optimizer', 'Replication', 'Client',
                                      'Pluggable', 'Build', 'Tests', 'Docs']);
    assert.deepEqual(result.removed, []);
  }
});

test('stale, spoofed or unsupported PRs produce no label writes', async () => {
  for (const action of [label, reset]) {
    for (const options of [{base: 'unsupported'}, ...[
      {head_sha: 'b'.repeat(40)}, {head_repository: {id: 3}}, {head_branch: 'other'},
      {path: 'other.yml'}, {event: 'push'}, {display_title: 'invalid'}, {repository: {id: 2}},
    ].map(changes => ({changes}))]) {
      assert.deepEqual(await exercise(action, options), {removed: [], created: [], outputs: {}});
    }
  }
});

test('reset removes only previous build and MTR labels, tolerating missing labels', async () => {
  assert.deepEqual((await exercise(reset)).removed,
                   ['Build Passed', 'Build Failed', 'MTR Passed', 'MTR Failed']);
});

test('a delayed reset keeps the newest results on the current head', async () => {
  const statuses = [{context: 'MTR', state: 'failure'}, {context: 'MTR', state: 'success'},
                    {context: 'PR Build', state: 'success'}];
  assert.deepEqual((await exercise(reset, {statuses})).removed, ['Build Failed', 'MTR Passed']);
});
