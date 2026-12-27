# Contributing

Kestrel is in early development. Issues and ideas are welcome on [GitHub Issues](https://github.com/JagdeepSingh13/kestrel/issues).

## Setup

Run the following in this checkout for development. The editable tool points at
your source, so edits take effect the next time you launch `kestrel` in any project.

```bash
uv sync --locked
uv tool install --python 3.12 --editable .
uv tool update-shell
```

Open a new terminal. Use `kestrel --version` to check the installation. If switching
from a regular uv install, add `--reinstall` to the tool install command.
Run `uv run kestrel` inside this repo to use the locked development environment.

## CLI map

Start at [app.py](src/kestrel/cli/app.py) for terminal flags or
[shell.py](src/kestrel/cli/shell.py) for interactive input.
[project.py](src/kestrel/cli/project.py) prepares the workspace and local backend.
Both entry points use [agent_run.py](src/kestrel/cli/agent_run.py) to run an agent.

- [commands/](src/kestrel/cli/commands/) handles slash commands. Register each handler once in [registry.py](src/kestrel/cli/commands/registry.py) so help and completion agree.
- [workspace.py](src/kestrel/cli/commands/workspace.py) handles agents, folders and tools. [history.py](src/kestrel/cli/commands/history.py) handles sessions and saved runs.
- [ui/](src/kestrel/cli/ui/) owns input, progress, prompts and trace rendering.

## Follow one message through Kestrel

Start with [the shell walkthrough](docs/diagrams/shell.md). To follow a message in code, open [Shell.handle](src/kestrel/cli/shell.py). It separates slash commands from ordinary messages.

| If you want to change | Start here | Check with |
|---|---|---|
| Help, completion order or command availability | [Command registry](src/kestrel/cli/commands/registry.py) | [Shell tests](tests/cli/test_cli_shell.py) |
| Model selection, cloud consent or conversation switching | [Model commands](src/kestrel/cli/commands/models.py) | [Model tests](tests/cli/test_cli_models.py) |
| Retry, escalation or backend settings | [Routing commands](src/kestrel/cli/commands/routing.py) and [ladder](src/kestrel/ladder.py) | [Ladder tests](tests/cli/test_cli_ladder.py) |
| The tools and instructions used on a turn | [Shared runtime](src/kestrel/runtime.py), [terminal adapter](src/kestrel/cli/agent_run.py) and [agent definitions](src/kestrel/agents/builtin/) | [Runtime tests](tests/integration/test_runtime.py) and [shell driver](tests/cli/shell_support.py) |
| When the agent calls a tool, retries or stops | [Agent loop](src/kestrel/core/loop.py) | [Loop tests](tests/core/test_core_loop.py) |
| Comparing saved runs | [Inspection](src/kestrel/core/inspection.py) and [trace UI](src/kestrel/cli/ui/trace.py) | [Inspection tests](tests/core/test_inspection.py) |
| Turning a logged reply into a regression case | [Failure reports](src/kestrel/cli/commands/report.py) | [Report tests](tests/cli/test_cli_report.py) |

For a quick exercise, run `uv run pytest tests/cli/test_cli_models.py -k shared_cloud`.
Follow the assertions that check which messages and tools each model received.
The test uses a temporary workspace and scripted provider replies.

## Before you push
All four must pass (CI runs them on macOS, Ubuntu and Windows):

```bash
uv run ruff check .
uv run ruff format --check .
uv run pyright
uv run pytest
```

`uv run ruff format .` fixes formatting. Tests that need a real local model are marked `@pytest.mark.live` and run only with `uv run pytest -m live`.

## Rules
- Read [docs/SPEC.md](docs/SPEC.md) before changing behavior; update it in the same change if an interface moves.
- Tests with every change. Unit tests never hit a real model or the network.
- Type hints everywhere (pyright strict).
- No new dependency without discussing it first.
- Conventional commit messages: `feat:`, `fix:`, `test:`, `docs:`, `refactor:`, `chore:`, `ci:`.
