# Developing Kestrel

## Set up a checkout

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and run
the following from the repository root. Python 3.12 is the minimum version.

```sh
uv sync --locked
uv run kestrel --help
uv run pytest
```

The default tests run offline. To use this checkout's CLI from other folders,
run `uv tool install --python 3.12 --editable .`. For a live demonstration,
install Ollama, start `kestrel` and type `/team demo`.

## Repository map

| Location | Responsibility |
|---|---|
| [src/kestrel/cli](src/kestrel/cli/) | Terminal entry points, slash commands and interactive display |
| [src/kestrel/agents](src/kestrel/agents/) | Built-in YAML profiles, loading and validation |
| [src/kestrel/core](src/kestrel/core/) | Agent loop, context budget, event records and shared types |
| [src/kestrel/providers](src/kestrel/providers/) | Model discovery, capability checks and streaming responses |
| [src/kestrel/tools](src/kestrel/tools/) | File, shell, document, web and MCP tools |
| [src/kestrel/safety](src/kestrel/safety/) | Workspace paths, permission checks and log redaction |
| [src/kestrel/reliability](src/kestrel/reliability/) | Tool-call repairs, edit tracking, handoff and review validation |
| [src/kestrel/memory](src/kestrel/memory/) | Saved project conversations and run IDs |
| [evals](evals/) | Benchmark runner, fixtures, isolated workers and paired results |
| [tests](tests/) | Offline regression suite, scripted providers and opt-in live checks |
| [scripts](scripts/) | Developer utilities for driving a real terminal |

## Follow a request

The [CLI](src/kestrel/cli/app.py) selects a workspace and model.
[Shell](src/kestrel/cli/shell.py) manages interactive turns. The
[Python API](src/kestrel/__init__.py) exposes `run` and `run_team`.

Both paths use the [runtime](src/kestrel/runtime.py) to prepare tools,
permissions, context and a per-run event log. The [loop](src/kestrel/core/loop.py)
asks the provider for one step at a time and checks permissions before running
tools. The [team handoff](src/kestrel/team.py) collects file hints. The
[validator](src/kestrel/reliability/handoff.py) checks reviewer citations.
See [what crosses role boundaries](docs/USAGE.md#local-team).

Run a scripted repair with real file tools and a temporary calculator copy.

```sh
uv run pytest -qs tests/integration/test_runtime.py -k coder_repairs
```

## Before submitting

```sh
uv run ruff check .
uv run ruff format --check .
uv run pyright
uv run pytest
uv build
```

Keep checks for new behavior close to the affected module. Mark tests requiring
external services with `pytest.mark.live` and select them with `-m live`.
The calculator fixture intentionally fails. Work on a copy.

Update [usage](docs/USAGE.md) when changing commands. For performance claims,
attach a [paired report](evals/README.md) and describe the model, budgets
and task selection. Keep private traces and credentials out of Git.
