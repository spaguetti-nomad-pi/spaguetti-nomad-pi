"""The Telegram bot: who it answers, what it runs, and what never leaves the chat."""

import email.message
import http.client
import json
import os
import signal
import subprocess
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from unittest import mock

import bot

TOKEN = "1234:made-up-token"
OWNER = 1001
STRANGER = 2002


class WithScripts(unittest.TestCase):
    """A scripts folder of its own, shaped like the real one: `scripts/<category>/<name>.sh`."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.scripts = self.root / "scripts"
        self.status = self.script("health/status.sh", "# what the Pi is doing\necho all good\n")
        self.script("health/net.sh", "# addresses and routes\necho 10.0.0.2\n")
        self.script("security/ports.sh", "# listening ports\necho 22/tcp\n")
        patcher = mock.patch.object(bot, "SCRIPTS", self.scripts)
        patcher.start()
        self.addCleanup(patcher.stop)

    def script(self, relative: str, body: str, executable: bool = True) -> Path:
        path = self.scripts / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
        path.chmod(0o755 if executable else 0o644)
        return path

    def say(self, text: str | None, chat_id: int | None = OWNER, owner: str = str(OWNER)) -> list[tuple[int, str]]:
        """Deliver one message to the bot; returns what it sent back, as (chat, text)."""
        sent: list[tuple[int, str]] = []
        message: dict[str, Any] = {}
        if chat_id is not None:
            message["chat"] = {"id": chat_id}
        if text is not None:
            message["text"] = text
        with mock.patch.object(bot, "send", lambda token, chat, reply: sent.append((chat, reply))):
            bot.handle(TOKEN, owner, bot.discover(self.scripts), message)
        return sent


class OwnerOnly(WithScripts):
    def setUp(self) -> None:
        super().setUp()
        self.ran = mock.Mock(return_value="all good")
        patcher = mock.patch.object(bot, "run_script", self.ran)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_owner_is_answered(self) -> None:
        self.assertEqual(self.say("/status"), [(OWNER, "all good")])
        self.ran.assert_called_once_with(self.status)

    def test_anyone_else_gets_silence_and_runs_nothing(self) -> None:
        for text in ("/status", "/help", "/start", "hello"):
            with self.subTest(text=text), self.assertLogs("telegram", level="INFO") as logs:
                self.assertEqual(self.say(text, chat_id=STRANGER), [])
                self.assertIn(str(STRANGER), logs.output[0])
        self.ran.assert_not_called()

    def test_an_id_that_only_looks_like_the_owner_is_a_stranger(self) -> None:
        for chat_id in (100, 1, 10011, 11001, -1001, 0):
            with self.subTest(chat_id=chat_id), self.assertLogs("telegram", level="INFO"):
                self.assertEqual(self.say("/status", chat_id=chat_id), [])
        self.ran.assert_not_called()

    def test_a_group_the_owner_writes_in_is_not_the_owner(self) -> None:
        # What counts is the chat. In a group, everyone in it would read the answer.
        with self.assertLogs("telegram", level="INFO"):
            self.assertEqual(self.say("/status", chat_id=-100200300), [])
        self.ran.assert_not_called()

    def test_without_an_owner_nobody_is_answered(self) -> None:
        # First setup: the log shows the chat id to copy into the config.
        with self.assertLogs("telegram", level="INFO") as logs:
            self.assertEqual(self.say("/status", chat_id=STRANGER, owner=""), [])
        self.assertIn(f"TELEGRAM_CHAT_ID={STRANGER}", logs.output[0])
        self.ran.assert_not_called()

    def test_a_message_without_a_chat_is_ignored(self) -> None:
        self.assertEqual(self.say("/status", chat_id=None), [])
        self.ran.assert_not_called()

    def test_a_message_without_text_is_ignored(self) -> None:
        # A photo, a sticker, a location.
        for text in (None, "", "   "):
            with self.subTest(text=text):
                self.assertEqual(self.say(text), [])
        self.ran.assert_not_called()


class Commands(WithScripts):
    HELP = (
        "health:\n  /net  addresses and routes\n  /status  what the Pi is doing\n\nsecurity:\n  /ports  listening ports"
    )

    def test_a_command_is_the_output_of_its_script(self) -> None:
        self.assertEqual(self.say("/status"), [(OWNER, "all good")])
        self.assertEqual(self.say("/ports"), [(OWNER, "22/tcp")])

    def test_the_ways_telegram_writes_the_same_command(self) -> None:
        for text in ("/status@raspberrypi_bot", "/STATUS", "/Status@Raspberrypi_Bot", "  /status  ", "/status now"):
            with self.subTest(text=text):
                self.assertEqual(self.say(text), [(OWNER, "all good")])

    def test_help_lists_every_command_by_category(self) -> None:
        self.assertEqual(self.say("/help"), [(OWNER, self.HELP)])
        self.assertEqual(self.say("/start"), [(OWNER, self.HELP)])

    def test_a_script_cannot_take_over_help_or_start(self) -> None:
        self.script("health/help.sh", "# not the help\necho hijacked\n")
        self.script("health/start.sh", "# not the start\necho hijacked\n")
        for text in ("/help", "/start"):
            with self.subTest(text=text):
                self.assertTrue(self.say(text)[0][1].startswith("health:"))

    def test_anything_unknown_gets_the_help(self) -> None:
        for text in ("/reboot", "hello", "status", "/"):
            with self.subTest(text=text):
                self.assertEqual(self.say(text), [(OWNER, self.HELP)])

    def test_an_edited_message_counts_as_a_new_one(self) -> None:
        handled: list[dict[str, Any]] = []
        updates = [{"update_id": 1, "edited_message": {"chat": {"id": OWNER}, "text": "/status"}}]
        poll(self, [updates], handled)
        self.assertEqual(handled, [{"chat": {"id": OWNER}, "text": "/status"}])


class NothingFromTheChatIsRun(WithScripts):
    """The message only picks a script by name. Not one character of it reaches a process."""

    def setUp(self) -> None:
        super().setUp()
        self.system = mock.Mock(return_value=subprocess.CompletedProcess([], 0, "all good\n", ""))
        patcher = mock.patch.object(subprocess, "run", self.system)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_script_runs_alone_as_an_argument_list_with_a_timeout(self) -> None:
        self.say("/status")
        self.system.assert_called_once_with(
            [str(self.status)], capture_output=True, text=True, errors="replace", timeout=bot.TIMEOUT, check=False
        )

    def test_whatever_follows_the_command_is_dropped(self) -> None:
        hostile = (
            "/status ; reboot",
            "/status && reboot",
            "/status | sh",
            "/status $(reboot)",
            "/status `reboot`",
            "/status\n/ports",
            "/status --help",
            "/status ../../etc/passwd",
            "/status@raspberrypi_bot; reboot",
        )
        for text in hostile:
            with self.subTest(text=text):
                self.system.reset_mock()
                self.assertEqual(self.say(text), [(OWNER, "all good")])
                self.assertEqual(self.system.call_count, 1)
                self.assertEqual(self.system.call_args.args, ([str(self.status)],))
                self.assertNotIn("shell", self.system.call_args.kwargs)

    def test_a_name_that_is_not_a_command_runs_nothing(self) -> None:
        not_commands = (
            "/../../etc/passwd",
            "/health/status",
            "/status.sh",
            "/status;reboot",
            "/status; reboot",
            "/$(reboot)",
            "/`reboot`",
            "/bin/sh",
            "/ status",
            "/*",
        )
        for text in not_commands:
            with self.subTest(text=text):
                reply = self.say(text)
                self.assertTrue(reply[0][1].startswith("health:"), "expected the help")
        self.system.assert_not_called()


class RunScript(WithScripts):
    def test_output_and_errors_come_back_together(self) -> None:
        path = self.script("health/both.sh", "echo to stdout\necho to stderr >&2\nexit 3\n")
        self.assertEqual(bot.run_script(path), "to stdout\nto stderr")

    def test_no_output_is_said_so(self) -> None:
        self.assertEqual(bot.run_script(self.script("health/quiet.sh", "true\n")), "(empty)")

    def test_long_output_is_cut_to_fit_one_message(self) -> None:
        path = self.script("health/long.sh", "head -c 10000 /dev/zero | tr '\\0' x\n")
        reply = bot.run_script(path)
        self.assertEqual(reply, "x" * bot.LIMIT + "\n…")
        self.assertLessEqual(len(reply), 4096, "Telegram refuses longer messages")

    def test_output_that_is_not_valid_text_still_comes_back(self) -> None:
        path = self.script("health/latin.sh", "printf 'caf\\351 ok\\n'\n")
        self.assertEqual(bot.run_script(path), "caf\ufffd ok")

    def test_a_script_that_takes_too_long_is_a_timeout(self) -> None:
        with mock.patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired("status.sh", bot.TIMEOUT)):
            self.assertEqual(bot.run_script(self.status), "timeout")

    def test_a_script_that_is_not_executable_is_not_run_through_a_shell(self) -> None:
        path = self.script("health/plain.sh", "echo should not run\n", executable=False)
        self.assertEqual(bot.run_script(path), "not executable")

    def test_only_scripts_of_the_folder_are_run(self) -> None:
        outside = self.root / "outside.sh"
        outside.write_text("#!/bin/sh\necho escaped\n", encoding="utf-8")
        outside.chmod(0o755)
        (self.scripts / "health" / "link.sh").symlink_to(outside)
        (self.scripts / "health" / "folder.sh").mkdir()
        self.script("health/notes.txt", "echo not a script\n")
        refused = {
            "a file outside": outside,
            "a path that climbs out": self.scripts / "health" / ".." / ".." / "outside.sh",
            "a link that leaves the folder": self.scripts / "health" / "link.sh",
            "a file that is not .sh": self.scripts / "health" / "notes.txt",
            "a folder": self.scripts / "health" / "folder.sh",
            "a missing file": self.scripts / "health" / "gone.sh",
        }
        with mock.patch.object(subprocess, "run", side_effect=AssertionError("it ran")):
            for name, path in refused.items():
                with self.subTest(name):
                    self.assertEqual(bot.run_script(path), "forbidden")

    def test_a_link_that_stays_in_the_folder_is_fine(self) -> None:
        (self.scripts / "security" / "state.sh").symlink_to(self.status)
        self.assertEqual(bot.run_script(self.scripts / "security" / "state.sh"), "all good")


class Discovery(WithScripts):
    def test_commands_are_the_scripts_one_folder_deep(self) -> None:
        self.script("deep/er/hidden.sh", "echo no\n")
        self.script("health/notes.txt", "echo no\n")
        (self.scripts / "top.sh").write_text("#!/bin/sh\n", encoding="utf-8")
        self.assertEqual(sorted(bot.discover(self.scripts)), ["/net", "/ports", "/status"])

    def test_a_repeated_name_keeps_the_first_and_says_so(self) -> None:
        self.script("security/status.sh", "# a second status\necho other\n")
        with self.assertLogs("telegram", level="WARNING") as logs:
            commands = bot.discover(self.scripts)
        self.assertEqual(commands["/status"], self.status)
        self.assertIn("duplicate /status", logs.output[0])

    def test_a_missing_folder_means_no_commands(self) -> None:
        self.assertEqual(bot.discover(self.root / "nowhere"), {})
        self.assertEqual(bot.help_text({}), "No commands.")

    def test_the_help_line_is_the_first_comment_after_the_shebang(self) -> None:
        self.assertEqual(bot.one_liner(self.status), "what the Pi is doing")
        self.assertEqual(bot.one_liner(self.script("health/bare.sh", "echo no comment\n")), "")
        self.assertEqual(
            bot.one_liner(self.script("health/later.sh", "set -u\n\n#   spaced out  \n# second\n")), "spaced out"
        )

    def test_a_command_without_a_comment_is_listed_bare(self) -> None:
        self.script("health/bare.sh", "echo no comment\n")
        self.assertIn("\n  /bare\n", bot.help_text(bot.discover(self.scripts)))


class FakeTelegram:
    """Stands in for `urllib.request.urlopen`: records each request and answers with JSON."""

    def __init__(self, answer: dict[str, Any]) -> None:
        self.answer: Any = answer
        self.requests: list[tuple[urllib.request.Request, int]] = []

    def __call__(self, request: urllib.request.Request, timeout: int) -> "FakeTelegram":
        self.requests.append((request, timeout))
        return self

    def __enter__(self) -> "FakeTelegram":
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def read(self) -> bytes:
        return json.dumps(self.answer).encode()


class Api(unittest.TestCase):
    def telegram(self, answer: dict[str, Any]) -> FakeTelegram:
        fake = FakeTelegram(answer)
        patcher = mock.patch.object(urllib.request, "urlopen", fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        return fake

    def test_a_reply_is_posted_to_telegram_as_plain_text(self) -> None:
        fake = self.telegram({"ok": True, "result": {"message_id": 5}})
        bot.send(TOKEN, OWNER, "<b>all</b> _good_")
        request, timeout = fake.requests[0]
        self.assertEqual(request.full_url, f"https://api.telegram.org/bot{TOKEN}/sendMessage")
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.get_header("Content-type"), "application/json")
        # No parse_mode: whatever a script prints is shown as it is, never read as formatting.
        assert isinstance(request.data, bytes)
        self.assertEqual(json.loads(request.data), {"chat_id": OWNER, "text": "<b>all</b> _good_"})
        self.assertGreater(timeout, 0)

    def test_the_result_is_what_telegram_answered(self) -> None:
        self.telegram({"ok": True, "result": [{"update_id": 7}]})
        self.assertEqual(bot.api(TOKEN, "getUpdates", {"offset": 0}), [{"update_id": 7}])

    def test_an_error_from_telegram_is_raised_with_its_reason(self) -> None:
        self.telegram({"ok": False, "error_code": 401, "description": "Unauthorized"})
        with self.assertRaisesRegex(RuntimeError, "Unauthorized"):
            bot.api(TOKEN, "getUpdates", {"offset": 0})

    def test_an_answer_that_is_not_what_telegram_sends_is_an_error(self) -> None:
        answers: tuple[Any, ...] = ([], "maintenance", None, 42)
        for answer in answers:
            with self.subTest(answer=answer):
                fake = self.telegram({})
                fake.answer = answer
                with self.assertRaisesRegex(RuntimeError, "unexpected answer"):
                    bot.api(TOKEN, "getUpdates", {"offset": 0})


def poll(case: unittest.TestCase, answers: list[Any], handled: list[dict[str, Any]] | None = None) -> list[int]:
    """Run `bot.loop` over canned `getUpdates` answers, then stop it. Returns the offsets it asked for.

    An exception among the answers is raised by that poll. A message whose text is an exception
    makes answering it fail with that exception.
    """
    pending = list(answers)
    offsets: list[int] = []

    def api(token: str, method: str, payload: dict[str, Any], timeout: int = 60) -> object:
        case.assertEqual((token, method), (TOKEN, "getUpdates"))
        offsets.append(payload["offset"])
        if not pending:
            bot.STOP = True
            return []
        answer = pending.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    def handle(token: str, owner: str, cmds: dict[str, Path], msg: dict[str, Any]) -> None:
        if isinstance(msg.get("text"), BaseException):
            raise msg["text"]
        if handled is not None:
            handled.append(msg)

    with mock.patch.multiple(bot, STOP=False, api=api, handle=handle), mock.patch("time.sleep") as sleep:
        bot.loop(TOKEN, str(OWNER), {})
        case.assertTrue(all(call.args == (3,) for call in sleep.call_args_list), "waits 3s after a failed poll")
    return offsets


class Polling(unittest.TestCase):
    def test_every_update_is_handled_once_and_acknowledged(self) -> None:
        handled: list[dict[str, Any]] = []
        first = [{"update_id": 7, "message": {"text": "/status"}}, {"update_id": 8, "message": {"text": "/net"}}]
        second = [{"update_id": 12, "message": {"text": "/ports"}}]
        offsets = poll(self, [first, second], handled)
        self.assertEqual([msg["text"] for msg in handled], ["/status", "/net", "/ports"])
        # Asking from the next id is how Telegram learns the previous ones were received.
        self.assertEqual(offsets, [0, 9, 13])

    def test_updates_that_are_not_messages_are_acknowledged_and_skipped(self) -> None:
        handled: list[dict[str, Any]] = []
        updates = [
            {"update_id": 4, "callback_query": {"data": "x"}},
            "junk",
            {"update_id": 5, "message": "not a message"},
            {"update_id": 6, "channel_post": {"text": "/status"}},
        ]
        self.assertEqual(poll(self, [updates], handled), [0, 7])
        self.assertEqual(handled, [])

    def test_an_answer_that_is_not_a_list_is_ignored(self) -> None:
        self.assertEqual(poll(self, [{"unexpected": True}, None]), [0, 0, 0])

    def test_a_failed_poll_is_logged_and_tried_again(self) -> None:
        handled: list[dict[str, Any]] = []
        failures = [
            urllib.error.URLError("no route to host"),
            TimeoutError("timed out"),
            RuntimeError("Bad Gateway"),
            ConnectionResetError(104, "Connection reset by peer"),
            http.client.IncompleteRead(b""),
            http.client.RemoteDisconnected("Remote end closed connection without response"),
            json.JSONDecodeError("Expecting value", "<html>", 0),
        ]
        with self.assertLogs("telegram", level="WARNING") as logs:
            poll(self, [*failures, [{"update_id": 1, "message": {"text": "/status"}}]], handled)
        self.assertEqual(len(logs.output), len(failures))
        self.assertEqual(len(handled), 1, "the bot stopped polling")

    def test_a_reply_that_cannot_be_sent_does_not_stop_the_bot(self) -> None:
        handled: list[dict[str, Any]] = []
        updates = [
            {"update_id": 1, "message": {"text": urllib.error.URLError("network is unreachable")}},
            {"update_id": 2, "message": {"text": RuntimeError("Bad Request: chat not found")}},
            {"update_id": 3, "message": {"text": "/status"}},
        ]
        with self.assertLogs("telegram", level="ERROR") as logs:
            offsets = poll(self, [updates], handled)
        self.assertEqual(len(logs.output), 2)
        self.assertEqual([msg["text"] for msg in handled], ["/status"])
        # The failed ones are acknowledged too: a command is never run twice.
        self.assertEqual(offsets, [0, 4])

    def test_the_token_never_reaches_the_log(self) -> None:
        url = f"https://api.telegram.org/bot{TOKEN}/getUpdates"
        refused = urllib.error.HTTPError(url, 401, "Unauthorized", email.message.Message(), None)
        # This one quotes the address it could not use, token included.
        quoted = http.client.InvalidURL(f"URL can't contain control characters. '/bot{TOKEN}/getUpdates'")
        failing_reply = [{"update_id": 1, "message": {"text": quoted}}]
        with self.assertLogs("telegram", level="DEBUG") as logs:
            poll(self, [refused, quoted, failing_reply])
        self.assertEqual(len(logs.output), 3)
        self.assertNotIn("made-up-token", "\n".join(logs.output))
        self.assertIn("<token>", "\n".join(logs.output))


class Startup(unittest.TestCase):
    def start(self, environment: dict[str, str]) -> tuple[mock.Mock, mock.Mock, mock.Mock]:
        with (
            mock.patch.dict(os.environ, environment, clear=True),
            mock.patch.object(bot, "load_env_file") as load,
            mock.patch.object(bot, "loop") as loop,
            mock.patch("signal.signal") as signals,
            mock.patch("logging.basicConfig"),
            mock.patch.object(bot, "STOP", False),
        ):
            bot.main()
            # systemd stops the service with SIGTERM; Ctrl-C in a terminal is SIGINT.
            handlers = {call.args[0]: call.args[1] for call in signals.call_args_list}
            self.assertEqual(set(handlers), {signal.SIGTERM, signal.SIGINT})
            for signum, handler in handlers.items():
                bot.STOP = False
                handler(signum, None)
                self.assertTrue(bot.STOP, f"{signum.name} must stop the polling")
        return load, loop, signals

    def test_without_a_token_it_refuses_to_start(self) -> None:
        with self.assertLogs("telegram", level="ERROR"), self.assertRaises(SystemExit) as stopped:
            self.start({"TELEGRAM_CHAT_ID": str(OWNER)})
        self.assertEqual(stopped.exception.code, 1)

    def test_the_token_and_the_owner_come_from_the_environment(self) -> None:
        with self.assertLogs("telegram", level="INFO"):
            _, loop, _ = self.start({"TELEGRAM_BOT_TOKEN": f" {TOKEN} ", "TELEGRAM_CHAT_ID": f"{OWNER}\n"})
        self.assertEqual(loop.call_args.args[:2], (TOKEN, str(OWNER)))

    def test_the_file_in_etc_is_read_before_the_copy_next_to_the_code(self) -> None:
        # Values are only filled in when missing, so /etc wins over the template in the clone.
        with self.assertLogs("telegram", level="INFO"):
            load, _, _ = self.start({"TELEGRAM_BOT_TOKEN": TOKEN})
        self.assertEqual(
            [call.args[0] for call in load.call_args_list],
            [Path("/etc/telegram/telegram.env"), bot.ROOT / "telegram.env"],
        )

    def test_the_env_file_fills_what_is_missing_and_never_overrides(self) -> None:
        text = "# comment\n\nTELEGRAM_BOT_TOKEN = from-file\nTELEGRAM_CHAT_ID=3003\nnot a setting\n"
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "telegram.env"
            path.write_text(text, encoding="utf-8")
            with mock.patch.dict(os.environ, {"TELEGRAM_CHAT_ID": str(OWNER)}, clear=True):
                bot.load_env_file(path)
                bot.load_env_file(Path(folder) / "missing.env")
                self.assertEqual(dict(os.environ), {"TELEGRAM_CHAT_ID": str(OWNER), "TELEGRAM_BOT_TOKEN": "from-file"})


if __name__ == "__main__":
    unittest.main()
