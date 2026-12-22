# Copyright (c) 2026, Oracle and/or its affiliates.
"""A single Actions run: prepare, test every version, then publish atomically."""
import argparse
import json
import logging
import os
import re
from pathlib import Path

from .git import MergeConflict, PublicGraph
from .github import GitHub, OcaVerificationBlocked, authorization_identity
from .invalidation import Actions, check_request
from .policy import Blocked, require, load, sha
from .recovery import record_recovery


SUITES = {
    'replication': 'binlog,binlog_gtid,binlog_nogtid,clone,federated,group_replication,rpl,rpl_gtid,rpl_nogtid',
    'storage': 'encryption,innodb,innodb_fts,innodb_gis,innodb_undo,innodb_zip,parts',
    'core': 'auth_sec,collations,component_connection_control,component_keyring_file,connection_control,funcs_2,gcol,gis,information_schema,interactive_utilities,jdv,json,main,opt_trace,query_rewrite_plugins,x',
    'services': 'perfschema,router,secondary_engine,service_status_var_registration,service_sys_var_registration,service_udf_registration,sys_vars,sysschema,test_service_sql_api,test_services',
}


def source(github, policy, number, identity=None):
    pr = github.pull(number)
    require(pr['base']['repo']['full_name'] == policy['repository'], 'Wrong repository')
    require(pr['base']['ref'] in policy['branches'], 'Unsupported target branch')
    require(pr['state'] == 'open' and not pr['draft'],
            'Source PR is not in the expected state')
    require(identity is None or authorization_identity(pr) == identity, 'Source PR changed; start a new run')
    body = re.sub(r'<!--.*?-->', '', pr.get('body') or '', flags=re.S)
    require(not re.search(r'^\s*(?:Resolution-PR|Merge-Through|Merge-Reason|Upmerge[^:]*|Backport[^:]*):',
                          body, re.M | re.I), 'Remove obsolete merge metadata; this pipeline uses only the fixed branch chain')
    try:
        github.oca(pr)
    except OcaVerificationBlocked:
        message = ("⚠️ **Integration blocked — OCA verification required.**\n\n"
                   "Please ensure you have signed the [Oracle Contributor Agreement (OCA)]"
                   "(https://oca.opensource.oracle.com) before retrying `/integrate`.")
        if run_id := os.environ.get('GITHUB_RUN_ID'):
            message += f"\n\n[Integration run](https://github.com/{policy['repository']}/actions/runs/{run_id})"
        try:
            github.comment(pr, 'oca-verification', message)
        except (Blocked, ConnectionError) as report_error:
            logging.warning("Could not report the OCA blocker on the PR: %s", report_error)
        raise
    github.reviewed(pr, require_approval=policy.get("require_approval", True))
    return pr


def authorize(github, policy, event):
    require(os.environ['GITHUB_REPOSITORY'] == policy['repository'], 'Wrong workflow repository')
    require(event.get('action') == 'created' and event.get('issue', {}).get('pull_request'),
            'A new PR comment is required')
    comment = event['comment']
    body = comment['body'].strip()
    command = re.fullmatch(
        r'/integrate((?: #[1-9][0-9]{0,9})*)'
        r'((?: --(?:prepare-forward=[A-Za-z0-9._/-]+|'
        r'null-merge=[A-Za-z0-9._/-]+(?:,[A-Za-z0-9._/-]+)*)){0,2})', body)
    require(command, 'Use /integrate [#<resolution-PR> ...] [--prepare-forward=<branch>] '
            '[--null-merge=<branch>,...] on the original PR')
    resolutions = [int(word[1:]) for word in command[1].split()]
    options = command[2].split()
    values = dict(option.split('=', 1) for option in options)
    require(len(values) == len(options), 'Each integration option may appear only once')
    null_merge = tuple(values['--null-merge'].split(',')) if '--null-merge' in values else ()
    require(len(set(null_merge)) == len(null_merge), 'Null-merge targets must be distinct')
    require(len(resolutions) < len(policy['branches']) and len(set(resolutions)) == len(resolutions),
            'Specify at most one resolution PR per forward merge')
    live = github.repo(f'/issues/comments/{int(comment["id"])}')
    require(live['body'] == comment['body'] and live['created_at'] == live['updated_at']
            and live['created_at'] == comment['created_at'] and live['user']['id'] == comment['user']['id'],
            'Integration comment changed')
    require(live['issue_url'].endswith(f'/repos/{policy["repository"]}/issues/{event["issue"]["number"]}'),
            'Wrong PR comment')
    require(github.can_integrate(live['user']['login']), 'Only a collaborator with Write, Maintain, or Admin access may integrate')
    return (int(event['issue']['number']), live['user']['login'], resolutions,
            values.get('--prepare-forward'), null_merge)


def reviewed_resolution(github, policy, number):
    pr = github.pull(number)
    require(pr['base']['repo']['full_name'] == policy['repository'],
            f'Resolution PR #{number} targets another repository')
    require(pr['state'] == 'open' and not pr['draft'],
            f'Resolution PR #{number} must be open and ready for review')
    github.reviewed(pr, require_approval=policy.get("require_approval", True))
    return dict(number=number, branch=pr['base']['ref'], head=sha(pr['head']['sha']),
                identity=authorization_identity(pr))


def build_candidates(graph, github, number, head, steps, resolutions, directory,
                     prepare_forward, null_merge):
    previous = head
    for index, step in enumerate(steps):
        branch, base = step['branch'], step['base_sha']
        resolution = resolutions.get(branch)
        graph.inspect(base, previous)
        parents = graph.parents(resolution['head']) if resolution else None
        if branch in null_merge:
            tree = graph.tree(base)
            candidate = graph.commit(tree, [base, previous], f'CE integration #{number}: null merge into {branch}')
        elif parents == [base, previous]:
            candidate = resolution['head']
            tree = graph.tree(candidate)
        else:
            try:
                tree = graph.merge_tree(base, previous)
            except MergeConflict as conflict:
                raise record_recovery(graph, github, number, index, steps, previous, resolutions,
                                      directory, paths=conflict.paths, resolution_parents=parents) from None
            if branch == prepare_forward:
                raise record_recovery(graph, github, number, index, steps, previous, resolutions,
                                      directory, requested=True)
            if resolution:
                raise record_recovery(graph, github, number, index, steps, previous, resolutions,
                                      directory, resolution_parents=parents)
            candidate = graph.commit(tree, [base, previous], f'CE integration #{number} into {branch}')
        graph.inspect(base, candidate)
        step.update(tree=tree, after=candidate)
        previous = candidate


def prepare(github, policy, number, directory, actor, resolution_numbers=(), *,
            prepare_forward=None, null_merge=(), requested_head=None):
    pr = source(github, policy, number)
    require(requested_head is None or pr['head']['sha'] == requested_head,
            'PR changed during authorization. Post a fresh /integrate.')
    chain = policy['branches']
    affected = chain[chain.index(pr['base']['ref']):]
    resolutions = {}
    for resolution_number in resolution_numbers:
        resolution = reviewed_resolution(github, policy, resolution_number)
        branch = resolution['branch']
        require(branch in affected[1:] and branch not in resolutions,
                f'Resolution PR #{resolution_number} must target a distinct later branch')
        resolutions[branch] = resolution
    if prepare_forward is not None:
        require(prepare_forward in affected[1:] and prepare_forward not in resolutions,
                '--prepare-forward must target a later branch without a supplied resolution PR')
    require(len(null_merge) == len(set(null_merge)) and set(null_merge) <= set(affected[1:]),
            '--null-merge must name distinct later branches')
    require(not set(null_merge).intersection(resolutions) and prepare_forward not in null_merge,
            '--null-merge cannot target a branch with a resolution PR or --prepare-forward')
    pr_heads = {number: pr['head']['sha']}
    pr_heads.update((resolution['number'], resolution['head']) for resolution in resolutions.values())
    with PublicGraph(policy) as graph:
        heads = {b: sha(github.branch(b)) for b in affected}
        refs = {f'refs/pull/{pr_number}/head': head for pr_number, head in pr_heads.items()}
        graph.fetch([*heads.values(), *refs])
        for pr_number, expected in pr_heads.items():
            ref = graph.cache_ref(f'refs/pull/{pr_number}/head')
            current = sha(graph.run('rev-parse', ref))
            require(current == expected,
                    f'PR #{pr_number} changed during preparation from {expected[:12]} '
                    f'to {current[:12]}. Review the updated PR and retry the original command.')
        for lower, higher in zip(affected, affected[1:]):
            require(graph.ancestor(heads[lower], heads[higher]), 'Version branches need forward merging first')
        steps = [{'branch': b, 'base_sha': heads[b]} for b in affected]
        build_candidates(graph, github, number, pr['head']['sha'], steps, resolutions, directory,
                         prepare_forward, null_merge)
        require(steps[0]['tree'] != graph.tree(steps[0]['base_sha']), 'Source has no changes')
        graph.export_candidates(steps, directory / 'candidates.bundle')
    for step in steps:
        step['suites'] = policy.get('ci_suites', {}).get(step['branch'], SUITES)
    plan = dict(pr=number, actor=actor, identity=authorization_identity(pr), head=pr['head']['sha'],
                steps=steps, resolutions=list(resolutions.values()), null_merge=list(null_merge))
    (directory / 'plan.json').write_text(json.dumps(plan, indent=2))
    return steps


def publish(github, policy, plan, directory):
    require(github.can_integrate(plan['actor']), 'Integration maintainer no longer has access')
    pr = source(github, policy, plan['pr'], plan['identity'])
    chain = policy['branches']
    steps = plan['steps']
    require([step['branch'] for step in steps] == chain[chain.index(pr['base']['ref']):],
            'Test plan does not match the release branches')
    require(plan['head'] == pr['head']['sha'], 'Test plan does not match the reviewed PR head')
    null_merge = set(plan.get('null_merge', ()))
    with PublicGraph(policy) as graph:
        graph.restore_candidates(steps, directory / 'candidates.bundle')
        previous = plan['head']
        for step in steps:
            base, candidate = step['base_sha'], step['after']
            require(graph.parents(candidate) == [base, previous]
                    and graph.tree(candidate) == step['tree'],
                    'Candidate differs from the tested merge plan')
            if step['branch'] in null_merge:
                require(step['tree'] == graph.tree(base), 'Null merge changed the destination tree')
            previous = candidate
        source(github, policy, plan['pr'], plan['identity'])
        candidates = {step['branch']: step['after'] for step in steps[1:]}
        for resolution in plan['resolutions']:
            require(candidates.get(resolution['branch']) == resolution['head']
                    and reviewed_resolution(github, policy, resolution['number']) == resolution,
                    f'Resolution PR #{resolution["number"]} changed; start a new run')
        require(github.can_integrate(plan['actor']), 'Integration maintainer no longer has access')
        moved = []
        affected = set()
        for step in steps:
            branch, expected = step['branch'], step['base_sha']
            current = sha(github.branch(branch))
            if current != expected:
                moved.append(f'- `{branch}` moved from `{expected[:12]}` to `{current[:12]}`.')
            if moved:
                affected.add(branch)
        if moved:
            resolutions = [f'#{res["number"]}' for res in plan['resolutions']
                           if res['branch'] in affected]
            details = ('A target moved during testing. Retry the original `/integrate` command '
                       'with the same options against the current branch tips.')
            if resolutions:
                details += f' Refresh affected resolution PRs as needed: {", ".join(resolutions)}.'
            raise Blocked(details + '\n\n' + '\n'.join(moved))
        graph.push_candidates(steps, github.token())

    links = [f'- `{step["branch"]}` [`{step["after"][:12]}`]'
             f'(https://github.com/{policy["repository"]}/commit/{step["after"]})' for step in steps]
    summary = 'Published all tested commits in one atomic push.\n\n' + '\n'.join(links)
    github.summary(summary)
    github.status(pr, 'Merge check', 'success', 'All version jobs passed and the tested commits were published')
    github.comment(pr, 'publication', summary)


def report_blocker(github, number, key, run_url, error):
    if isinstance(error, OcaVerificationBlocked):
        return
    try:
        github.comment({'number': number}, key,
                       f'Integration needs attention. [View the run]({run_url})\n\n{error}')
    except (Blocked, ConnectionError) as report_error:
        logging.warning('Could not report integration failure: %s', report_error)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('phase', choices=['acknowledge', 'prepare', 'publish', 'failure'])
    parser.add_argument('--directory', default='pipeline')
    args = parser.parse_args()
    policy = load('.github/ce-merge-policy.json')
    github = GitHub(policy)
    github.verify_identity()
    directory = Path(args.directory)
    run_url = (f"{os.environ['GITHUB_SERVER_URL']}/{policy['repository']}"
               f"/actions/runs/{os.environ['GITHUB_RUN_ID']}")
    event = json.loads(Path(os.environ['GITHUB_EVENT_PATH']).read_text())
    if args.phase == 'failure':
        github.comment({'number': int(event['issue']['number'])}, 'failure',
                       f'Integration failed. [View the failed run]({run_url})', fallback=True)
        return
    if args.phase == 'acknowledge':
        number, *_ = authorize(github, policy, event)
        github.acknowledge(number, int(event['comment']['id']), run_url)
        return
    if args.phase == 'prepare':
        # The request or maintainer permissions may have changed in the queue.
        number, actor, resolutions, prepare_forward, null_merge = authorize(github, policy, event)
        requested_head = check_request(Actions(), github, number, event['comment'])
        directory.mkdir(parents=True, exist_ok=True)
        try:
            steps = prepare(github, policy, number, directory, actor, resolutions,
                            prepare_forward=prepare_forward, null_merge=null_merge,
                            requested_head=requested_head)
        except Blocked as error:
            if not (directory / 'recovery.json').is_file():
                report_blocker(github, number, 'preparation', run_url, error)
            raise
        with open(os.environ['GITHUB_OUTPUT'], 'a') as output:
            output.write('versions=' + json.dumps(steps) + '\n')
    else:
        plan = json.loads((directory / 'plan.json').read_text())
        check_request(Actions(), github, plan['pr'], event['comment'])
        try:
            publish(github, policy, plan, directory)
        except Blocked as error:
            report_blocker(github, plan['pr'], 'publication', run_url, error)
            raise


if __name__ == '__main__':
    try:
        main()
    except Blocked as error:
        raise SystemExit(str(error)) from None
