"""The repo keeps the shape the Pi relies on."""

import os
import re
import shutil
import subprocess
import unittest
from pathlib import Path

import bot

from tests import ROOT

SKIPPED_DIRS = {".git", ".venv"}
# What Telegram accepts as a command, and what the bot can match after lowercasing the message.
COMMAND = re.compile(r"[a-z0-9_]{1,32}")
# app.conf is sourced by `apps` as root: plain assignments only.
APP_CONF_LINE = re.compile(r"(UNIT|NEEDS_VAULT)=[A-Za-z0-9@._-]*")


def shell_scripts() -> list[Path]:
    found = []
    for path in sorted(ROOT.rglob("*.sh")):
        if not SKIPPED_DIRS.intersection(path.relative_to(ROOT).parts):
            found.append(path)
    return found


def name(path: Path) -> str:
    return str(path.relative_to(ROOT))


class ShellScripts(unittest.TestCase):
    def test_there_are_scripts_to_check(self) -> None:
        self.assertGreater(len(shell_scripts()), 10)

    def test_every_script_parses(self) -> None:
        bash = shutil.which("bash")
        if bash is None:
            self.skipTest("bash is not installed")
        for path in shell_scripts():
            with self.subTest(script=name(path)):
                result = subprocess.run([bash, "-n", str(path)], capture_output=True, text=True, check=False)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_a_script_is_executable_exactly_when_it_has_a_shebang(self) -> None:
        # No shebang means "sourced by another script"; those are never run on their own.
        for path in shell_scripts():
            with self.subTest(script=name(path)):
                shebang = path.read_bytes().startswith(b"#!")
                self.assertEqual(shebang, os.access(path, os.X_OK))


class BotCommands(unittest.TestCase):
    """Every `scripts/<category>/<name>.sh` is a bot command called `/<name>`."""

    def setUp(self) -> None:
        self.scripts = sorted((ROOT / "scripts").glob("*/*.sh"))

    def test_every_script_is_found_as_a_command(self) -> None:
        self.assertTrue(self.scripts)
        self.assertEqual(len(bot.discover(ROOT / "scripts")), len(self.scripts), "two scripts share a name")

    def test_names_are_valid_commands(self) -> None:
        for path in self.scripts:
            with self.subTest(script=name(path)):
                self.assertTrue(COMMAND.fullmatch(path.stem), "lowercase letters, digits and _ only")
                self.assertNotIn(path.stem, {"start", "help"}, "answered by the bot itself")

    def test_every_command_says_what_it_does(self) -> None:
        for path in self.scripts:
            with self.subTest(script=name(path)):
                self.assertTrue(bot.one_liner(path), "the first comment line is the text shown in /help")

    def test_commands_are_executable(self) -> None:
        for path in self.scripts:
            with self.subTest(script=name(path)):
                self.assertTrue(os.access(path, os.X_OK))


class Apps(unittest.TestCase):
    """Every folder under `apps/` is one app of the catalog."""

    def setUp(self) -> None:
        self.apps = sorted(path for path in (ROOT / "apps").iterdir() if path.is_dir())

    def test_there_are_apps(self) -> None:
        self.assertIn("wifi-fallback", [path.name for path in self.apps])

    def test_app_conf_only_assigns_known_settings(self) -> None:
        for app in self.apps:
            conf = app / "app.conf"
            with self.subTest(app=app.name):
                self.assertTrue(conf.is_file(), "every app needs an app.conf")
                for line in conf.read_text(encoding="utf-8").splitlines():
                    if line.strip() and not line.startswith("#"):
                        self.assertTrue(APP_CONF_LINE.fullmatch(line), f"unexpected line: {line!r}")

    def test_every_app_has_something_to_run(self) -> None:
        for app in self.apps:
            with self.subTest(app=app.name):
                conf = (app / "app.conf").read_text(encoding="utf-8")
                has_unit = re.search(r"^UNIT=\S+", conf, re.MULTILINE) is not None
                self.assertTrue(has_unit or (app / "compose.yml").is_file())

    def test_every_app_has_a_readme(self) -> None:
        for app in self.apps:
            with self.subTest(app=app.name):
                self.assertTrue((app / "README.md").is_file())


if __name__ == "__main__":
    unittest.main()
