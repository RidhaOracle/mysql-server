# Copyright (c) 2026, Oracle and/or its affiliates.
"""Describe recoverable merge failures on the run and the originating PR."""
import json
import os
from pathlib import Path

from .github import GitHub
from .policy import Blocked, load


def record_recovery(graph, github, number, index, steps, previous, resolutions,
                    directory, *, paths=None, resolution_parents=None, requested=False):
    step = steps[index]
    branch, base = step['branch'], step['base_sha']
    resolution = resolutions.get(branch)
    if requested:
        message = f'Forward merge candidate prepared for {branch}'
    elif paths is not None:
        message = f'Conflict in {branch}'
    else:
        message = f'Resolution PR #{resolution["number"]} has different parents for {branch}'
    report = dict(pr=number, branch=branch, base=base, incoming=previous, message=message,
                  paths=list((paths or ())[:50]), ref=None, prerequisites=[],
                  resolution=resolution['number'] if resolution else None,
                  actual_parents=resolution_parents, requested=requested)
    if index:
        graph.export_candidates(steps[:index], directory / 'conflict.bundle')
        report['ref'] = f'refs/ce-candidates/{index - 1}'
        report['prerequisites'] = [item['branch'] for item in steps[:index + 1]]
    (directory / 'recovery.json').write_text(json.dumps(report), encoding='utf-8')
    github.summary(details(report))
    return Blocked(message)


def details(report):
    headline = report['message']
    if not report['requested']:
        headline = f'Integration blocked. {headline}'
    lines = [
        f'**{headline}.**',
        '',
        f"- Destination tip (first parent): `{report['base']}`",
        f"- Incoming commit (second parent): `{report['incoming']}`",
    ]
    actual = report['actual_parents']
    if actual is not None:
        reasons = []
        if len(actual) != 2:
            reasons.append('expected a two-parent merge commit')
        else:
            if actual[0] != report['base']:
                reasons.append('destination tip differs')
            if actual[1] != report['incoming']:
                reasons.append('incoming candidate differs')
        found = ', '.join(f'`{parent}`' for parent in actual) or 'none'
        lines.append(f"- Resolution PR #{report['resolution']} has different parents "
                     f"({'; '.join(reasons)}). Found {found}. Recreate it and obtain any required approval.")
    if report['paths']:
        lines.extend(('', 'Conflicting paths:', ''))
        lines.extend('    ' + json.dumps(path) for path in report['paths'])
    return '\n'.join(lines)


def retry_command(command, report):
    tokens = command.split()[1:]
    prs = [token for token in tokens if token.startswith('#')]
    reached_preview = f"--prepare-forward={report['branch']}"
    options = [token for token in tokens if not token.startswith('#') and token != reached_preview]
    if report['ref']:
        replaced = f"#{report['resolution']}"
        if replaced in prs:
            prs[prs.index(replaced)] = '#<resolution-PR>'
        else:
            prs.append('#<resolution-PR>')
    return ' '.join(['/integrate', *prs, *options])


def instructions(report, repository, server, run_id, artifact_url, command):
    run_url = f'{server}/{repository}/actions/runs/{run_id}'
    retry = retry_command(command, report)
    if not report['ref']:
        return (f'{details(report)}\n\nResolve the conflict in the original PR and obtain any required '
                f'approval. Then retry with `{retry}`.\n\n[Integration run]({run_url})')
    if not artifact_url:
        return (f'{details(report)}\n\nThe recovery bundle upload failed. Rerun '
                f'`{command.strip()}` to regenerate it.\n\n[Integration run]({run_url})')

    branch = report['branch']
    branch_name = f"ce-resolve/{report['pr']}-{branch}-{report['base'][:12]}-{report['incoming'][:12]}"
    bundle_directory = f'ce-merge-recovery-{run_id}'
    dest_refs = ' '.join('refs/heads/' + name for name in report['prerequisites'])
    repository_name = repository.split('/')[1]
    lines = [
        details(report),
        '',
        f'[Download the conflict bundle]({artifact_url}) · [Integration run]({run_url})',
        '',
        f'From your local clone, use these commands to prepare a merge into `{branch}`:',
        '',
        '```sh',
        f'gh run download {run_id} --repo {repository} --name merge-conflict --dir {bundle_directory}',
        f'git fetch {server}/{repository}.git {dest_refs}',
        f"git fetch ./{bundle_directory}/conflict.bundle {report['ref']}",
        f"git switch -c {branch_name} {report['base']}",
        'git merge --no-ff --no-commit FETCH_HEAD',
        '# Make the intended changes or resolve conflicts, then stage the files.',
        'git commit -m "Resolve forward merge into ' + branch + '"',
        '```',
        '',
        'Push the resolution branch to a personal fork you can write to and open a PR '
        f'against `{branch}`. Replace `YOUR_FORK_OWNER` with the owner of your fork:',
        '',
        '```sh',
        f'git push {server}/YOUR_FORK_OWNER/{repository_name}.git HEAD:refs/heads/{branch_name}',
        f'gh pr create --repo {repository} --base {branch} --head YOUR_FORK_OWNER:{branch_name} --fill',
        '```',
        '',
        f'After any required reviews, comment `{retry}` on the original PR, '
        'substituting the resolution PR number for `<resolution-PR>`.',
    ]
    return '\n'.join(lines)


def main():
    policy = load('.github/ce-merge-policy.json')
    github = GitHub(policy)
    github.verify_identity()
    report = json.loads(Path('pipeline/recovery.json').read_text(encoding='utf-8'))
    event = json.loads(Path(os.environ['GITHUB_EVENT_PATH']).read_text(encoding='utf-8'))
    body = instructions(
        report, policy['repository'], os.environ['GITHUB_SERVER_URL'],
        os.environ['GITHUB_RUN_ID'], os.environ.get('CE_CONFLICT_ARTIFACT_URL'),
        event['comment']['body'],
    )
    github.comment(github.pull(report['pr']), 'recovery', body)


if __name__ == '__main__':
    main()
