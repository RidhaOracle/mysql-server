// Copyright (c) 2026, Oracle and/or its affiliates.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const workflow = name => fs.readFileSync(
  path.resolve(__dirname, '../../../.github/workflows', name + '.yml'), 'utf8');
const warmer = workflow('cache-warmer');
const AsyncFunction = Object.getPrototypeOf(async () => {}).constructor;
const plan = new AsyncFunction('github', 'context',
  warmer.split('script: |\n')[1].split('\n  warm:')[0]);

async function run(eventName, keys = [], changed = '') {
  const github = {
    paginate: async (_, options) => {
      assert.equal(options.ref, 'refs/heads/trunk');
      return keys.map(key => ({ key }));
    },
    rest: { actions: {}, git: { getRef: async ({ref}) => ({
      data: { object: {sha: ref === 'heads/' + changed ? 'b'.repeat(40) : 'a'.repeat(40)} }
    }) } },
  };
  return plan(github, {eventName, repo: {}});
}

test('only missing trusted branch and compiler pairs are built', async () => {
  const jobs = await run('schedule');
  assert.deepEqual(jobs.map(j => j.branch + '/' + j.compiler),
    ['trunk/gcc', 'trunk/clang', '8.0/gcc', '8.4/gcc', '9.7/gcc']);
  assert.deepEqual(await run('push'), jobs.slice(0, 2));
  const keys = jobs.map(j => j.prefix + j.sha);
  assert.deepEqual(await run('schedule', keys), []);
  const next = await run('schedule', keys, '8.4');
  assert.equal(next.length, 1);
  assert.equal(next[0].prefix, 'ce-ubuntu24-gcc-8.4-');
  assert.equal(next[0].sha, 'b'.repeat(40));
});

test('consumer keys match the warmer, without writes from PR or candidate jobs', async () => {
  for (const job of await run('schedule')) {
    for (const name of ['pr-build', 'merge-version-tests', 'mtr', 'daily-mtr']) {
      if (name === 'daily-mtr' && job.branch !== 'trunk') continue;
      if (['daily-mtr', 'mtr'].includes(name) && job.compiler !== 'gcc') continue;
      const source = workflow(name)
        .replaceAll('${{ matrix.compiler }}', job.compiler)
        .replaceAll('${{ github.base_ref }}', job.branch)
        .replaceAll('${{ inputs.branch }}', job.branch)
        .replaceAll('${{ github.sha }}', job.sha)
        .replaceAll('${{ inputs.base }}', job.sha)
        .replaceAll('${{ github.event.pull_request.base.sha }}', job.sha);
      assert.ok(source.includes('key: ' + job.prefix + job.sha), name);
      assert.ok(source.includes('ce-ubuntu24-' + job.compiler + '-trunk-'));
      assert.match(source, /runs-on: ubuntu-24\.04/);
      assert.match(source, /ccache --zero-stats/);
      assert.doesNotMatch(source, /CCACHE_DISABLE|actions\/cache(@|\/save)/);
    }
  }
});
