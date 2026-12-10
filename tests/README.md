# Tests

The same checks run in three places ([workflow](../.github/workflows/tests.yml)):

| Where | When |
| --- | --- |
| A GitHub-hosted runner | Everything on the public repo. On your private copy, a pull request to `main` and a run started by hand. |
| The runner on your Pi | On your private copy, a pull request to `develop` and each merge into it. It uses no Actions minutes. |
| The deploy, on your Pi | A merge into `main`. The tests run before anything is installed; if they fail, the Pi keeps what it had. |

A pull request to the public repo never runs on anyone's Pi. If your Pi is off, run the checks on GitHub instead: `gh workflow run tests.yml --ref <branch>`.

| Check | What it looks at |
| --- | --- |
| `unittest` | The tests in this folder. Standard library only. |
| `ruff` | Python lint and formatting. |
| `mypy` | Python types, strict. |
| `shellcheck` | Every `*.sh` in the repo and the git hooks. Not on the Pi: the package has no build for it. |
| `coverage` | How much of the Python code the tests run. A report, with no minimum. |

## Run them

The tests need nothing but Python 3.13 or newer, so they also run on the Pi:

```bash
python3 -m unittest
```

The linters are development tools, pinned in `uv.lock`. With [uv](https://docs.astral.sh/uv/) installed, from the repo root:

```bash
uv sync
uv run ruff check .
uv run ruff format --check .
uv run mypy
git ls-files -z '*.sh' '.githooks/*' | xargs -0 uv run shellcheck
uv run python -m unittest
```

`uv run ruff format .` fixes the formatting for you. The apps on the Pi need none of these tools; when the checks run there, the tools live in the runner's work folder.

## What is here

| | |
| --- | --- |
| `__init__.py` | Makes each `apps/<name>/src` importable, so a test can `import bot`. |
| `test_repo.py` | The shape the Pi relies on: scripts parse and are executable, every bot command has a valid name and a description, every app has an `app.conf` that is safe to source as root. |
| `test_branch_flow.py` | The two brakes that keep `main` behind pull requests: the `pre-push` hook, run against a throwaway repo, and the check at the top of the deploy job. |
| `test_ci.py` | Where each job runs, so that nothing public can reach a Pi. The deploy script, run with stand-ins for every command: it tests first and touches nothing if the tests fail. The docs-only check, in a throwaway repo. |
| `test_bot.py` | The Telegram bot: only the owner's chat is answered, a message can only pick a script by name and nothing of its text reaches a process, scripts outside the folder are refused, and a failed poll or reply never stops the bot. |
| `wifi_sim.py` | A fake NetworkManager with a fake clock. It runs the real wifi-fallback loop through hours of outages in milliseconds. |
| `test_wifi_fallback_scenarios.py` | Whole situations on that simulator: a deploy, an outage past the router, a power cut, a new place, a wrong password. A WiFi link that is up is never torn down, and the AP is never a dead end. |
| `test_wifi_fallback.py` | The small pieces: reading `nmcli` output, which saved networks are in range, mode changes, and the exact commands that reach the system. |
| `test_wifi_fallback_portal.py` | The portal on a loopback port: pages, the JSON API, paths that try to leave its folder, and malformed requests. |

A test marked `expectedFailure` is a known gap, written down so it cannot be forgotten. Fixing the gap makes the suite fail until the mark is removed.

## Writing one

- `unittest` only. A test that needs a package from PyPI cannot run on the Pi.
- Never touch the real machine: no `nmcli`, no `systemctl`, no network beyond a loopback port. Fake the command or the function instead.
- No real waiting. Code that sleeps gets a fake clock.
- The repo is public. Networks, hosts and users in a test are made up (`HomeWiFi`, `raspberrypi`).
