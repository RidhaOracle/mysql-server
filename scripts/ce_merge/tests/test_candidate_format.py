# Copyright (c) 2026, Oracle and/or its affiliates.
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


CHECK_FORMAT = Path(__file__).resolve().parents[2] / "ci/check_format.sh"


class CandidateFormatTests(unittest.TestCase):
    def test_checks_commits_since_destination_tip_and_propagates_formatter_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo = root / "repo"
            repo.mkdir()

            def git(*args):
                return subprocess.check_output(
                    ["git", "-c", "user.name=Format Tests",
                     "-c", "user.email=format-tests@example.invalid",
                     "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", *args],
                    cwd=repo, text=True,
                ).strip()

            git("init", "--quiet")
            (repo / "untouched.cc").write_text("pre-existing bad formatting\n")
            git("add", ".")
            git("commit", "--quiet", "-m", "Destination tip")
            base = git("rev-parse", "HEAD")

            formatter = root / "clang-format-15"
            formatter.write_text(
                '#!/usr/bin/env bash\n'
                'echo "Checking ${!#}"\n'
                'if grep -q "bad formatting" -- "${!#}"; then exit 1; fi\n'
            )
            formatter.chmod(0o755)
            env = {
                **os.environ,
                "FORMAT_BASE": base,
                "PATH": f"{root}{os.pathsep}{os.environ['PATH']}",
                "RUNNER_TEMP": directory,
            }

            def run_format_check():
                return subprocess.run(
                    ["bash", str(CHECK_FORMAT)], cwd=repo, env=env,
                    capture_output=True, text=True,
                )

            (repo / "change.cc").write_text("bad formatting\n")
            git("add", ".")
            git("commit", "--quiet", "-m", "Unformatted candidate change")
            (repo / "other.cc").write_text("clean\n")
            git("add", ".")
            git("commit", "--quiet", "-m", "Another candidate change")

            failed = run_format_check()
            self.assertEqual(failed.returncode, 1, failed.stderr)
            self.assertIn("Checking change.cc", failed.stdout)
            self.assertIn("Checking other.cc", failed.stdout)
            self.assertNotIn("Checking untouched.cc", failed.stdout)

            (repo / "change.cc").write_text("clean\n")
            git("add", ".")
            git("commit", "--quiet", "-m", "Fix formatting")
            passed = run_format_check()
            self.assertEqual(passed.returncode, 0, passed.stdout + passed.stderr)
