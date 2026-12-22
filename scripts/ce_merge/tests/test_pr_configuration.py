# Copyright (c) 2026, Oracle and/or its affiliates.
"""Check the PR branch filters and execute the MTR selection step offline."""
import json
import os
import sys
from pathlib import Path
import re
import subprocess
import tempfile
import textwrap
import unittest

from scripts.ce_merge.pipeline import SUITES
from scripts.ce_merge.policy import load

ROOT = Path(__file__).resolve().parents[3]
WORKFLOWS = ROOT / ".github/workflows"
POLICY = load(ROOT / ".github/ce-merge-policy.json")


class PrConfigurationTests(unittest.TestCase):
    def test_only_integration_holds_the_pr_queue(self):
        caller = (WORKFLOWS / "ce-merge.yml").read_text()
        before, jobs = caller.split("\n  integrate:\n")
        self.assertNotIn("concurrency:", before)
        self.assertIn("runs-on: ubuntu-slim", before)
        self.assertIn("scripts.ce_merge.pipeline acknowledge", before)
        integration, fallback = jobs.split("\n  report-failure:\n")
        self.assertIn("needs: acknowledge", integration)
        self.assertIn("group: ce-merge-pr-${{ github.repository }}-${{ github.event.issue.number }}", integration)
        self.assertIn("queue: max", integration)
        self.assertIn("uses: ./.github/workflows/ce-merge-integration.yml", integration)
        self.assertIn("needs: [acknowledge, integrate]", fallback)
        self.assertIn("runs-on: ubuntu-slim", fallback)
        for name in ("ce-merge-invalidate", "labeler", "reset-pr-head-state", "ce-merge-revision"):
            with self.subTest(name=name):
                self.assertIn("runs-on: ubuntu-slim", (WORKFLOWS / (name + ".yml")).read_text())

    def test_integration_comment_filter(self):
        workflow = (WORKFLOWS / "ce-merge.yml").read_text()
        self.assertIn("contains(github.event.comment.body, '/integrate')", workflow)
        step = workflow.split("- id: command", 1)[1].split("- name: Acknowledge", 1)[0]
        script = textwrap.dedent(step.split("run: |", 1)[1])
        with tempfile.TemporaryDirectory() as directory:
            event = Path(directory) / "event"
            output = Path(directory) / "output"
            env = dict(os.environ, GITHUB_EVENT_PATH=str(event), GITHUB_OUTPUT=str(output))
            for body, expected in [("/integrate ", True), ("  /integrate", True),
                                   ("  /integrate #23 #24  ", True),
                                   ("try /integrate", False), ("/integrated", False)]:
                with self.subTest(body=body):
                    event.write_text(json.dumps({"comment": {"body": body}}))
                    output.write_text("")
                    subprocess.run([sys.executable, "-c", script], env=env, check=True)
                    self.assertEqual(output.read_text().strip(), "matched=true" if expected else "")

    def test_beta_demo_skips_only_mtr(self):
        for build, mtr in [('pr-build.yml', 'mtr.yml'),
                           ('merge-version-tests.yml', 'merge-version-tests.yml')]:
            job = (WORKFLOWS / mtr).read_text().split('\n  mtr:\n', 1)[1]
            self.assertIn("if: github.repository != 'RidhaOracle/mysql-server'",
                          job.split('    runs-on:', 1)[0])
            compiler = (WORKFLOWS / build).read_text().split('\n  mtr:\n', 1)[0]
            self.assertIn('compiler: [gcc, clang]', compiler)
            self.assertIn("if: github.repository == 'RidhaOracle/mysql-server' && matrix.compiler == 'gcc'", compiler)
            self.assertIn('../trusted/scripts/ci/run_unit_tests.sh', compiler)
        self.assertIn("github.event.workflow_run.name != 'MTR'",
                      (WORKFLOWS / 'pr-ci-report.yml').read_text())
        self.assertIn('  format:', (WORKFLOWS / 'merge-version-tests.yml').read_text())

    def test_pr_targets_match_policy(self):
        for name in ("assign-codeowners", "clang-format", "mtr", "pr-build"):
            with self.subTest(workflow=name):
                workflow = (WORKFLOWS / (name + ".yml")).read_text()
                branches = re.search(r"branches: \[(.+)\]", workflow).group(1)
                self.assertEqual([b.strip(" '") for b in branches.split(",")],
                                 POLICY["branches"])

    def test_pr_mtr_selects_the_merge_profile_for_each_branch(self):
        workflow = (WORKFLOWS / "mtr.yml").read_text()
        step = workflow.split("- name: Verify MTR suites", 1)[1].split("- name:", 1)[0]
        command = textwrap.dedent(step.split("run: |", 1)[1])
        self.assertIn("MTR_SUITES: ${{ steps.suites.outputs.names }}", workflow)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "trusted").symlink_to(ROOT, target_is_directory=True)
            source = root / "source"
            source.mkdir()
            output = root / "outputs"
            for branch in POLICY["branches"]:
                expected = POLICY["ci_suites"].get(branch, SUITES)
                for shard, names in expected.items():
                    with self.subTest(branch=branch, shard=shard):
                        for name in names.split(","):
                            (source / "mysql-test/suite" / name).mkdir(parents=True, exist_ok=True)
                        output.write_text("")
                        subprocess.run(["bash", "-ec", command], cwd=source, check=True,
                                       stdout=subprocess.DEVNULL,
                                       env=dict(os.environ, TARGET_BRANCH=branch, SHARD=shard,
                                                DEFAULT_SUITES=SUITES[shard], GITHUB_OUTPUT=str(output)))
                        self.assertEqual(output.read_text(), f"names={names}\n")


class CandidateCheckoutTests(unittest.TestCase):
    def test_bundle_from_before_shallow_boundary(self):
        workflow = (WORKFLOWS / 'merge-version-tests.yml').read_text()
        step = workflow.split('      - &verify_candidate\n')[1].split('      - name:', 1)[0]
        script = textwrap.dedent(step.split('run: |\n')[1])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / 'repo'
            source = root / 'source'
            pipeline = root / 'pipeline'
            pipeline.mkdir()
            repo.mkdir()

            def git(*args, cwd=repo):
                return subprocess.check_output(
                    ['git', '-c', 'user.name=Test', '-c', 'user.email=test@example.com', *args],
                    cwd=cwd, text=True).strip()

            git('init', '-q', '-b', 'trunk')
            for n in range(4):
                (repo / 'base').write_text(str(n))
                git('add', 'base')
                git('commit', '-qm', str(n))
            base = git('rev-parse', 'HEAD')
            git('checkout', '-qb', 'topic', 'HEAD~3')
            (repo / 'added').write_text('change')
            git('add', 'added')
            git('commit', '-qm', 'change')
            git('checkout', '-q', 'trunk')
            git('merge', '-q', '--no-edit', 'topic')
            candidate = git('rev-parse', 'HEAD')
            git('update-ref', 'refs/ce-candidates/0', candidate)
            git('bundle', 'create', str(pipeline / 'candidates.bundle'),
                'refs/ce-candidates/0', '^' + base)
            git('checkout', '-qb', 'target', base)
            git('clone', '-q', '--depth=2', '-b', 'target', repo.as_uri(), str(source))
            (pipeline / 'plan.json').write_text(json.dumps({'steps': [{'base_sha': base}]}))
            env = dict(os.environ, CANDIDATE=candidate, TREE=git('rev-parse', candidate + '^{tree}'),
                       BASE=base)
            subprocess.run(['bash', '-eu', '-c', script], cwd=source, env=env, check=True)
            self.assertEqual(git('rev-parse', 'HEAD', cwd=source), candidate)
