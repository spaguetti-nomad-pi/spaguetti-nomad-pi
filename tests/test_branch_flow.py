"""`main` and `develop` change only through pull requests: the hook and the deploy both hold that."""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests import ROOT

HOOK = ROOT / ".githooks" / "pre-push"
WORKFLOWS = ROOT / ".github" / "workflows"
MINE = "git@github.com:someone/my-pi.git"
ZEROS = "0" * 40


def upstream_url() -> str:
    for line in (ROOT / "cicd" / "upstream.env").read_text(encoding="utf-8").splitlines():
        if line.startswith("UPSTREAM_REPO_URL="):
            return line.partition("=")[2]
    raise AssertionError("cicd/upstream.env does not name the upstream repo")


class PrePushHook(unittest.TestCase):
    """Runs the real hook the way git does: remote name and URL as arguments, one line per ref on stdin."""

    def setUp(self) -> None:
        if shutil.which("git") is None or shutil.which("bash") is None:
            self.skipTest("git and bash are needed")
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.repo = Path(folder.name)
        self.env = {
            "PATH": os.environ["PATH"],
            "HOME": folder.name,
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_SYSTEM": os.devnull,
            "GIT_AUTHOR_NAME": "Someone",
            "GIT_AUTHOR_EMAIL": "someone@example.com",
            "GIT_COMMITTER_NAME": "Someone",
            "GIT_COMMITTER_EMAIL": "someone@example.com",
        }
        self.git("init", "--quiet")
        self.merged = self.commit("merged")
        self.git("update-ref", "refs/remotes/origin/main", self.merged)
        self.local = self.commit("not merged yet")

    def git(self, *args: str) -> str:
        result = subprocess.run(["git", *args], cwd=self.repo, env=self.env, capture_output=True, text=True, check=True)
        return result.stdout.strip()

    def commit(self, message: str) -> str:
        self.git("commit", "--quiet", "--allow-empty", "-m", message)
        return self.git("rev-parse", "HEAD")

    def push(self, url: str, *refs: tuple[str, str]) -> subprocess.CompletedProcess[str]:
        """Each ref is (branch, commit being pushed)."""
        lines = "".join(f"refs/heads/{branch} {sha} refs/heads/{branch} {ZEROS}\n" for branch, sha in refs)
        return subprocess.run(
            [str(HOOK), "somewhere", url],
            input=lines,
            cwd=self.repo,
            env=self.env,
            capture_output=True,
            text=True,
            check=False,
        )

    def assert_stopped(self, result: subprocess.CompletedProcess[str], branch: str) -> None:
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn(branch, result.stderr)

    def test_the_hook_can_be_run(self) -> None:
        self.assertTrue(os.access(HOOK, os.X_OK))
        result = subprocess.run(["bash", "-n", str(HOOK)], capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_a_working_branch_is_pushed(self) -> None:
        for url in (MINE, upstream_url()):
            with self.subTest(url=url):
                result = self.push(url, ("fix-something", self.local))
                self.assertEqual((result.returncode, result.stderr), (0, ""))

    def test_nothing_to_push_is_fine(self) -> None:
        self.assertEqual(self.push(MINE).returncode, 0)

    def test_main_and_develop_are_stopped(self) -> None:
        for branch in ("main", "develop"):
            with self.subTest(branch=branch):
                result = self.push(MINE, (branch, self.local))
                self.assert_stopped(result, branch)
                self.assertIn("pull request", result.stderr)

    def test_the_merged_commit_is_stopped_too_on_your_own_copy(self) -> None:
        self.assert_stopped(self.push(MINE, ("main", self.merged)), "main")

    def test_deleting_a_protected_branch_is_stopped(self) -> None:
        for branch in ("main", "develop"):
            with self.subTest(branch=branch):
                self.assert_stopped(self.push(MINE, (branch, ZEROS)), branch)

    def test_one_protected_branch_among_others_stops_the_push(self) -> None:
        result = self.push(MINE, ("fix-something", self.local), ("develop", self.local), ("other", self.local))
        self.assert_stopped(result, "develop")

    def test_a_branch_that_only_looks_like_main_is_pushed(self) -> None:
        for branch in ("main-menu", "fix/main", "developer"):
            with self.subTest(branch=branch):
                self.assertEqual(self.push(MINE, (branch, self.local)).returncode, 0)

    def test_the_merged_commit_is_published_upstream(self) -> None:
        https = upstream_url()
        path = https.removeprefix("https://github.com/")
        spellings = (https, f"{https}.git", f"{https}/", f"git@github.com:{path}.git", f"ssh://git@github.com/{path}")
        for url in spellings:
            with self.subTest(url=url):
                result = self.push(url, ("main", self.merged))
                self.assertEqual((result.returncode, result.stderr), (0, ""))

    def test_anything_else_is_not_published_upstream(self) -> None:
        self.assert_stopped(self.push(upstream_url(), ("main", self.local)), "main")
        self.assert_stopped(self.push(upstream_url(), ("main", ZEROS)), "main")
        self.assert_stopped(self.push(upstream_url(), ("develop", self.merged)), "develop")

    def test_nothing_is_published_before_origin_is_known(self) -> None:
        self.git("update-ref", "-d", "refs/remotes/origin/main")
        self.assert_stopped(self.push(upstream_url(), ("main", self.merged)), "main")


class Workflows(unittest.TestCase):
    def test_the_deploy_checks_the_pull_request_before_anything_else(self) -> None:
        text = (WORKFLOWS / "deploy.yml").read_text(encoding="utf-8")
        steps = text[text.index("    steps:") :]
        check = steps.index("/commits/${{ github.sha }}/pulls")
        self.assertLess(check, steps.index("uses: actions/checkout"))
        self.assertLess(check, steps.index("cicd/deploy.sh"))
        self.assertIn('p["base"]["ref"] == "main"', steps)
        self.assertIn("pull-requests: read", text)

    def test_only_main_deploys(self) -> None:
        text = (WORKFLOWS / "deploy.yml").read_text(encoding="utf-8")
        self.assertIn("    branches: [main]\n", text)
        self.assertNotIn("develop", text)

    def test_develop_is_tested(self) -> None:
        text = (WORKFLOWS / "tests.yml").read_text(encoding="utf-8")
        self.assertIn("    branches: [main, develop]\n", text)
        self.assertIn("  pull_request:\n", text)


if __name__ == "__main__":
    unittest.main()
