# Merge pipeline

A collaborator with Write access or higher comments `/integrate` on a PR.
During beta, the merge bot allows source and resolution PRs without an
approving review. Unresolved conversations and outstanding change requests
still block integration. The collaborator who applied `OCA Verified` must also have
Write access or higher. If verification is missing or untrusted, the bot asks
the contributor to confirm they have signed the
[Oracle Contributor Agreement (OCA)](https://oca.opensource.oracle.com)
before retrying `/integrate`.
The PR must target `8.0`, `8.4`, `9.7`, or `trunk`. Target the oldest applicable version;
the pipeline always continues through trunk.

Once the bot authorizes the request, it reacts to the `/integrate` comment
with 🚀 and posts a new PR comment linking to the GitHub Actions run.

One GitHub Actions run does three things:

1. **Prepare:** validate the maintainer and source review, then prepare local
   candidates for the source version and every later version. A conflict fails
   this job before any version branch changes.
2. **Test:** run every affected version in parallel using the ordinary shared
   `scripts/ci` commands: GCC/Clang debug builds, four MTR shards, unit tests,
   and formatting. During the temporary demo on `RidhaOracle/mysql-server`,
   PRs and `/integrate` skip MTR. GCC still runs unit tests. Both compiler
   builds and formatting remain enabled. Setting the repository variable
   `CE_PAUSE_BUILDS=true` also pauses compiler and unit-test jobs on this
   beta fork. Unset it to resume them. Formatting and pipeline regression
   tests stay active. Skipped jobs produce no pass labels.
   TODO(CE demo): restore the MTR jobs and reporter and remove the temporary
   GCC unit-test steps and build pause switches at the end of the demo.
3. **Publish:** preserve the original PR commits in a merge commit on the
   target branch, then carry that commit through the newer branches. Push the
   exact tested commits in one atomic Git transaction. Each update requires the
   branch tip used for testing. The source PR receives links to the published
   commits. GitHub can mark the PR merged once its head is reachable from the
   target branch.

| PR target | Versions tested in parallel and published atomically |
| --- | --- |
| `8.0` | `8.0` → `8.4` → `9.7` → `trunk` |
| `8.4` | `8.4` → `9.7` → `trunk` |
| `9.7` | `9.7` → `trunk` |
| `trunk` | `trunk` |

PR checks read the MTR profile from the target branch's trusted merge policy.
Integration uses the default branch's policy for each candidate. Keep both
copies aligned. The 8.0 and 8.4 profiles exclude the newer
`component_connection_control`, `jdv` and `router` suites.
The source PR links to the workflow run, where Actions shows progress and failures.

## Enabling 8.0 on a fork

Create the protected `8.0` branch from the reviewed 8.0 baseline and install
the trusted PR workflows, merge policy and executable `scripts/ci` helpers
on that branch. The version jobs read those helpers from the target base.
Merge the baseline forward through 8.4, 9.7 and trunk, resolving differences
without replacing newer version-specific code. Verify each adjacent pair
with `git merge-base --is-ancestor <older> <newer>` before integrating an
8.0 PR. A PR targeting a newer version only checks its own forward chain.

## No persistent coordinator

Different PRs can prepare and test in parallel. Requests on the same PR
queue behind the active run.

Opening, reopening or pushing to a PR creates an **Integration PR revision**
run. This workflow has no token permissions and checks out no code. GitHub
records the source repository, branch, commit and time. The cancellation
workflow runs trusted code from the default branch on `workflow_run`.
It verifies the source against the live PR before cancelling older requests.
It does not need `pull_request_target` or a repository policy exception.

After a push, review the latest commit and post a fresh `/integrate` with
any resolution PRs. The bot checks the original comment time against
revision records before preparation and publication, even on a rerun.
A record for the current head must predate the command. If both were
recorded in the same second, repeat the command. For an existing PR
without a record, push or reopen it once the revision workflow is available
on its target branch. Resolve any merge conflicts first so GitHub can run
the PR workflow.

Cancellation waits for any active publication to finish. It cannot undo
a push that already started. Only one run publishes at a time. If a target
branch moves, repeat the command to prepare fresh candidates against the
updated branch tips.

Each run reads the original PR and any resolution PRs named in the maintainer
comment. The temporary candidate
bundle and test plan are artifacts of that run, retained for one day. They are
not committed or pushed to the repository. Each test runner imports the candidates
without receiving the merge credential.

The publish job verifies each candidate's parents and file tree before pushing.
The workflow rechecks the PR and maintainer authorization. Each branch update
is a fast-forward and uses the original tested tip as an explicit lease.

## Resolve a merge conflict

If the conflict is on the original PR's target, resolve it on the original PR
and obtain any required approval. For a conflict on a later branch, the bot
comments on the original PR with the exact merge inputs, an artifact link,
and the retry command. Use the branch and ref from that comment.

Run the commands in the comment from your local clone. Push the temporary
resolution branch to your fork and open a PR against the named destination in
the integration repository. Obtain any required approval on the new head.
Keep it open for `/integrate` to use. On the **original** PR, comment
`/integrate #456`, where `456` is the resolution PR number. If a later
merge also conflicts, create another resolution PR and pass both numbers,
for example `/integrate #456 #457`.

For an intentional branch-specific change, comment
`/integrate --prepare-forward=trunk` to get the inputs for a reviewed forward
PR even if the automatic merge would be clean. This request prepares the
artifact and stops before publishing. After any required reviews, use
`/integrate #456` on the original PR, replacing `456` with that PR's number.

The resolution commit must have exactly two parents in order. The first
must be the destination tip and the second must be the proposed incoming
commit. If either input changes, use the new inputs from the failed run to
refresh the resolution and repeat any required reviews. The pipeline rechecks
the resolution reviews before publishing all tested commits together.

## Carry a change forward in history only

On an `8.4` PR, `/integrate --null-merge=9.7,trunk` applies the change to
`8.4` and records it in the history of `9.7` and `trunk`. Each named branch
gets a two-parent merge commit with the same file tree as its current tip.
Use a comma-separated list of later branches. A branch can use either a null
merge or a reviewed forward PR. For example, `/integrate #456 --null-merge=trunk`
can use a reviewed `9.7` forward PR and keep `trunk`'s files unchanged.
All affected branches still run the required tests and publish atomically.

## Failure handling

A test failure or preparation conflict leaves all release branches unchanged.
The formatting job identifies its target branch. If a target moves during
testing, the bot reports the old and new tips and notes any resolution PRs
that may need refreshing. A rejected ref update rejects the entire atomic
push. Retry the original command with any updated resolution PRs. If a push
response is lost, compare every remote tip with the tested plan before
restarting. GitHub records the publication comment separately from the push.

## Configuration and cutover

`.github/ce-merge-policy.json` supplies the repository, ordered branch chain,
OCA label, automation account ID, private-content restrictions,
and optional per-version MTR suite lists. The fixed job structure lives in
`.github/workflows/ce-merge.yml` and `merge-version-tests.yml`.

Keep `CE_MERGE_TOKEN` as the configured automation account's repository-scoped
secret. The account needs direct-push permission to the version branches and
access to read PRs, reviews, and issue events and to publish PR comments and
commit statuses. Configure the rulesets so only the automation account can
update these branches and the rules allow its atomic fast-forward push. The
workflow checks review policy, OCA, and CI before publishing. Test
jobs receive no secret. The workflow leaves ruleset configuration to repository
administrators.
Every supported version must contain the trusted shared `scripts/ci` commands.

Before publishing this replacement, finish or reconcile any old coordinator
operation and disable its scheduled workflow. Deploy the reviewed replacement
on the default branch. An existing state branch can remain as historical data;
the replacement never reads or writes it. On the fork, confirm the rulesets
accept a multi-branch atomic push, a stale tip prevents every update, and an
original PR targeting a non-default release branch shows **Merged** after
publication.

If the fork still has `oca:verified`, have an authorized maintainer verify
and apply `OCA Verified` to affected open PRs before retiring the legacy label.

### Verify PR workflow startup on the beta fork

GitHub's default public-repository policy blocked `pull_request_target` runs
of all four workflows before they started. In the fork's **Settings → Actions
→ Policies**, create a workflow execution policy targeting the beta workflows
you intend to run and permit `pull_request_target` for them. Keep their pinned
actions allowed. [GitHub workflow execution policies](https://docs.github.com/en/actions/how-tos/administer/control-workflow-execution#creating-a-workflow-execution-policy)

[Auto Label](https://github.com/RidhaOracle/mysql-server/actions/runs/49277432718)
· [Reset PR Head State](https://github.com/RidhaOracle/mysql-server/actions/runs/49277434581)
· [Codex PR Review](https://github.com/RidhaOracle/mysql-server/actions/runs/49277430372)
· [Assign Code Owners](https://github.com/RidhaOracle/mysql-server/actions/runs/50813270632)

Keep Auto Label, Reset PR Head State and Assign Code Owners
enabled. Confirm `.github/labeler.yml` is on the default branch and the
supported target branches have a wildcard `CODEOWNERS` entry with an eligible
fork collaborator. On the fork's **Actions** tab, open **Codex PR Review**
and choose **Disable workflow** unless the beta is testing it with configured
credentials and a reviewed workflow definition and generated lock file.

Open a test PR from a contributor fork, push another commit, then apply
`OCA Verified` as a maintainer. Verify Auto Label and Reset PR Head State run
on open and update, and Assign Code Owners responds to the OCA label. If an
enabled workflow says **Run failed at startup**, check its run annotation
against the fork's Actions settings and workflow version before changing the
workflow. A successful `/integrate` run does not verify these PR workflows.

Local regression checks:

```sh
python3 -W error::ResourceWarning -m unittest discover -s scripts/ce_merge/tests -v
```


## Compiler caches

Trusted trunk pushes warm GCC and Clang. Every day at 00:17 UTC the warmer
checks trunk and the 8.0, 8.4 and 9.7 release tips. It builds only missing
compiler and commit pairs, including any evicted entries. Run Trusted Build
Cache manually on trunk to seed the same set. Releases warm GCC for builds
and MTR. Clang falls back to trunk. Only trusted jobs save compiler caches.

Integration and same-repository PR builds prefer an exact base SHA, then
the latest cache for that branch and compiler, then trunk. All producers
and consumers use Ubuntu 24.04 and the same checkout path. Check the
restored key and the per-build ccache statistics in the run log. A cache
download alone does not establish compiler hits. Daily MTR shares its build
across shards as a one-day artifact to leave cache space for compiler objects.
