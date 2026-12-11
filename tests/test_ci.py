"""Where the checks run, and what a deploy does before it touches the machine."""

import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests import ROOT

WORKFLOWS = ROOT / ".github" / "workflows"
CICD = ROOT / "cicd"
GIT_IDENTITY = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_SYSTEM": os.devnull,
    "GIT_AUTHOR_NAME": "Someone",
    "GIT_AUTHOR_EMAIL": "someone@example.com",
    "GIT_COMMITTER_NAME": "Someone",
    "GIT_COMMITTER_EMAIL": "someone@example.com",
}


def upstream() -> str:
    """The public repo as `owner/name`, the way a workflow sees it in `github.repository`."""
    for line in (CICD / "upstream.env").read_text(encoding="utf-8").splitlines():
        if line.startswith("UPSTREAM_REPO_URL="):
            return line.partition("=")[2].removeprefix("https://github.com/")
    raise AssertionError("cicd/upstream.env does not name the upstream repo")


def jobs(workflow: Path) -> dict[str, str]:
    """Each job of a workflow as its own block of text."""
    text = workflow.read_text(encoding="utf-8")
    body = text[text.index("\njobs:\n") + len("\njobs:\n") :]
    found: dict[str, str] = {}
    name = ""
    for line in body.splitlines(keepends=True):
        match = re.fullmatch(r"  ([A-Za-z0-9_-]+):\n", line)
        if match:
            name = match.group(1)
            found[name] = ""
        elif name:
            found[name] += line
    return found


def setting(job: str, key: str) -> str:
    """A one-line setting of a job, such as `runs-on`. Empty when the job does not have it."""
    match = re.search(rf"^    {key}: (.*)$", job, re.MULTILINE)
    return match.group(1) if match else ""


class WhereJobsRun(unittest.TestCase):
    """A runner on a Pi has root on it, so nothing public may ever reach one."""

    def test_no_job_that_can_use_a_pi_is_open_to_upstream(self) -> None:
        seen = 0
        for workflow in sorted(WORKFLOWS.glob("*.yml")):
            for name, job in jobs(workflow).items():
                runs_on = setting(job, "runs-on")
                self.assertTrue(runs_on, f"{workflow.name}: {name} has no runs-on")
                if "self-hosted" not in runs_on:
                    continue
                seen += 1
                with self.subTest(workflow=workflow.name, job=name):
                    skipped = f"github.repository != '{upstream()}'" in setting(job, "if")
                    hosted = runs_on.startswith(f"${{{{ (github.repository == '{upstream()}' || ")
                    self.assertTrue(skipped or hosted, "on upstream this job could ask for a self-hosted runner")
        self.assertEqual(seen, 2, "a new job can use a Pi: decide here whether upstream is kept out of it")

    def test_the_checks_pick_a_github_runner_or_the_pi(self) -> None:
        runs_on = setting(jobs(WORKFLOWS / "tests.yml")["tests"], "runs-on")
        hosted_when = (
            f"github.repository == '{upstream()}'",
            "github.event_name == 'workflow_dispatch'",
            "github.base_ref == 'main'",
        )
        expected = (
            f"${{{{ ({' || '.join(hosted_when)}) && 'ubuntu-latest' || fromJSON('[\"self-hosted\", \"raspi\"]') }}}}"
        )
        self.assertEqual(runs_on, expected)

    def test_a_merge_into_main_is_tested_by_the_deploy_not_here(self) -> None:
        condition = setting(jobs(WORKFLOWS / "tests.yml")["tests"], "if")
        allowed = (
            f"github.repository == '{upstream()}'",
            "github.event_name != 'push'",
            "github.ref == 'refs/heads/develop'",
        )
        self.assertEqual(condition, " || ".join(allowed))

    def test_the_runner_label_is_the_one_the_installer_registers(self) -> None:
        example = (CICD / "deploy.env.example").read_text(encoding="utf-8")
        self.assertIn("\nRUNNER_LABEL=raspi\n", example)
        self.assertEqual(setting(jobs(WORKFLOWS / "deploy.yml")["deploy"], "runs-on"), "[self-hosted, raspi]")

    def test_shellcheck_is_skipped_only_where_it_cannot_be_installed(self) -> None:
        text = (WORKFLOWS / "tests.yml").read_text(encoding="utf-8")
        step = text[text.index("      - name: shellcheck\n") : text.index("      - name: unittest\n")]
        self.assertIn("        if: runner.environment == 'github-hosted'\n", step)
        self.assertEqual(text.count("        if: "), 1, "every other check runs on both kinds of runner")


class DeploySteps(unittest.TestCase):
    def setUp(self) -> None:
        self.steps = jobs(WORKFLOWS / "deploy.yml")["deploy"]

    def test_a_docs_only_merge_is_not_deployed(self) -> None:
        asked = self.steps.index("bash cicd/only-docs.sh")
        deployed = self.steps.index("bash cicd/deploy.sh")
        self.assertLess(asked, deployed)
        self.assertIn("if: steps.changes.outputs.deploy == 'yes'\n        run: bash cicd/deploy.sh", self.steps)

    def test_a_run_started_by_hand_always_deploys(self) -> None:
        self.assertIn("if [[ $GITHUB_EVENT_NAME == push ]] && bash cicd/only-docs.sh; then", self.steps)

    def test_the_previous_commit_is_there_to_compare_with(self) -> None:
        self.assertIn("fetch-depth: 2", self.steps)

    def test_a_deploy_is_never_cut_short_by_the_next_one(self) -> None:
        text = (WORKFLOWS / "deploy.yml").read_text(encoding="utf-8")
        self.assertIn("  cancel-in-progress: false\n", text)


class OnlyDocs(unittest.TestCase):
    """Runs the real script in a throwaway repo. Exit 0 means: only docs, skip the deploy."""

    def setUp(self) -> None:
        if shutil.which("git") is None or shutil.which("bash") is None:
            self.skipTest("git and bash are needed")
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.repo = Path(folder.name)
        self.env = {"PATH": os.environ["PATH"], "HOME": folder.name, **GIT_IDENTITY}
        self.git("init", "--quiet")

    def git(self, *args: str) -> None:
        subprocess.run(["git", *args], cwd=self.repo, env=self.env, capture_output=True, check=True)

    def commit(self, *paths: str) -> None:
        for path in paths:
            file = self.repo / path
            file.parent.mkdir(parents=True, exist_ok=True)
            with file.open("a", encoding="utf-8") as handle:
                handle.write("a line\n")
        self.git("add", "--all")
        self.git("commit", "--quiet", "--allow-empty", "-m", "a change")

    def only_docs(self) -> bool:
        result = subprocess.run(
            ["bash", str(CICD / "only-docs.sh")], cwd=self.repo, env=self.env, capture_output=True, check=False
        )
        return result.returncode == 0

    def test_docs_alone_are_not_worth_a_deploy(self) -> None:
        self.commit("apps/thing/run.sh")
        for paths in (["README.md"], ["apps/thing/README.md", "docs/how.md"], ["docs/diagram.svg"]):
            with self.subTest(paths=paths):
                self.commit(*paths)
                self.assertTrue(self.only_docs())

    def test_anything_else_is_deployed(self) -> None:
        self.commit("README.md")
        changes = (
            ["apps/thing/run.sh"],
            ["README.md", "apps/thing/run.sh"],
            ["apps/thing/app.conf", "docs/how.md"],
            ["notes.md.sh"],
            ["mydocs/how.txt"],
            ["a name with spaces.txt"],
            ["LICENSE"],
        )
        for paths in changes:
            with self.subTest(paths=paths):
                self.commit(*paths)
                self.assertFalse(self.only_docs())

    def test_a_removed_script_is_deployed(self) -> None:
        self.commit("apps/thing/run.sh", "README.md")
        (self.repo / "apps/thing/run.sh").unlink()
        self.commit("README.md")
        self.assertFalse(self.only_docs())

    def test_only_the_last_commit_counts(self) -> None:
        self.commit("apps/thing/run.sh")
        self.commit("README.md")
        self.assertTrue(self.only_docs())

    def test_a_merge_is_compared_with_what_was_deployed_before(self) -> None:
        self.commit("README.md")
        self.git("branch", "-M", "main")
        self.git("switch", "--quiet", "-c", "work")
        self.commit("apps/thing/run.sh")
        self.commit("README.md")
        self.git("switch", "--quiet", "main")
        self.git("merge", "--quiet", "--no-ff", "work", "-m", "merge")
        self.assertFalse(self.only_docs(), "the merge brings a script, even though its last commit is docs")

    def test_when_in_doubt_it_deploys(self) -> None:
        self.commit("README.md")
        self.assertFalse(self.only_docs(), "the first commit has nothing to compare with")
        self.commit()
        self.assertFalse(self.only_docs(), "a commit that changes nothing")
        with tempfile.TemporaryDirectory() as elsewhere:
            self.repo = Path(elsewhere)
            self.assertFalse(self.only_docs(), "not a repo")


class DeployScript(unittest.TestCase):
    """Runs the real deploy.sh with stand-ins for every command that would touch the machine."""

    def setUp(self) -> None:
        if shutil.which("bash") is None:
            self.skipTest("bash is needed")
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name).resolve()
        self.checkout = self.home / "checkout"
        (self.checkout / "cicd").mkdir(parents=True)
        for name in ("deploy.sh", "load-env.sh", "upstream.env"):
            shutil.copy(CICD / name, self.checkout / "cicd" / name)
        self.log = self.home / "commands.log"
        self.log.touch()
        fakes = self.home / "bin"
        fakes.mkdir()
        for name in ("python3", "rsync", "sudo"):
            fake = fakes / name
            fake.write_text(
                f'#!/bin/sh\necho "{name} $* [in $PWD]" >> "$COMMANDS_LOG"\n'
                f'[ {name} = python3 ] && exit "$TESTS_EXIT"\nexit 0\n',
                encoding="utf-8",
            )
            fake.chmod(0o755)
        self.env = {
            "PATH": f"{fakes}:/usr/bin:/bin",
            "HOME": str(self.home),
            "COMMANDS_LOG": str(self.log),
            **GIT_IDENTITY,
        }

    def deploy(self, tests_exit: int) -> tuple[int, list[str]]:
        result = subprocess.run(
            ["bash", str(self.checkout / "cicd" / "deploy.sh")],
            cwd=self.checkout,
            env={**self.env, "TESTS_EXIT": str(tests_exit)},
            capture_output=True,
            text=True,
            check=False,
        )
        return result.returncode, self.log.read_text(encoding="utf-8").splitlines()

    def test_the_tests_run_first_and_from_the_new_code(self) -> None:
        code, commands = self.deploy(tests_exit=0)
        self.assertEqual(code, 0)
        self.assertEqual(commands[0], f"python3 -B -m unittest [in {self.checkout}]")

    def test_then_it_copies_installs_and_starts(self) -> None:
        _, commands = self.deploy(tests_exit=0)
        target = self.home / "spaguetti-nomad-pi"
        self.assertEqual([line.split()[0] for line in commands], ["python3", "rsync", "sudo", "sudo"])
        self.assertIn(f"{self.checkout}/ {target}/ [in", commands[1])
        self.assertTrue(commands[2].startswith(f"sudo {target}/apps/install.sh ["))
        self.assertTrue(commands[3].startswith("sudo apps up ["))

    def test_failing_tests_leave_the_machine_as_it_was(self) -> None:
        code, commands = self.deploy(tests_exit=1)
        self.assertNotEqual(code, 0)
        self.assertEqual(len(commands), 1, commands)
        self.assertTrue(commands[0].startswith("python3 "))
        self.assertFalse((self.home / "spaguetti-nomad-pi").exists())

    def test_what_belongs_to_the_machine_is_never_copied_over(self) -> None:
        _, commands = self.deploy(tests_exit=0)
        for kept in ("cicd/deploy.env", "apps/telegram/telegram.env", "apps/wifi-fallback/wifi-fallback.env", ".venv/"):
            with self.subTest(kept=kept):
                self.assertIn(f"--exclude {kept} ", commands[1])


if __name__ == "__main__":
    unittest.main()
