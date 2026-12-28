# Developing Kestrel

Use Python 3.12+ and uv. From the checkout, run `uv sync --locked` and
`uv run kestrel --help`. For a command that follows your edits from any
directory, run `uv tool install --python 3.12 --editable .`.

## Follow a repair

1. [CLI](src/kestrel/cli/app.py) selects a project and model.
   [Shell](src/kestrel/cli/shell.py) handles input. The [command registry](src/kestrel/cli/commands/registry.py)
   drives dispatch, help and completion.
2. [Runtime](src/kestrel/runtime.py) combines the [agent YAML](src/kestrel/agents/builtin/),
   permissions, model choices and event log for one request. A session groups
   multiple requests. [Team mode](src/kestrel/team.py) runs the read-only
   Explorer, Coder and read-only Reviewer in separate contexts. Only the
   Coder can request edits or shell commands.
3. [Context](src/kestrel/core/context.py) fits messages and tool descriptions
   to the window. [Providers](src/kestrel/providers/) translate the wire format.
   The [loop](src/kestrel/core/loop.py) handles replies, budgets, retries and
   [model changes](src/kestrel/ladder.py).
4. [Reliability](src/kestrel/reliability/) handles malformed calls, repeated
   actions and edit evidence. [Permissions](src/kestrel/safety/permissions.py)
   gate execution. [Tools](src/kestrel/tools/) return results as untrusted data.
5. [Events](src/kestrel/core/events.py) feed the terminal and redacted JSONL log.
   [Inspection](src/kestrel/core/inspection.py) compares saved runs.
   [Evaluations](evals/README.md) grade the resulting files independently.

Watch a scripted model reproduce a failure, edit a temporary copy and rerun
the tests locally. The file and process tools are real.

```sh
uv run pytest -qs tests/integration/test_runtime.py -k coder_repairs
```

## Before submitting

```sh
uv run ruff check .
uv run ruff format --check .
uv run pyright
uv run pytest
```

CI runs these checks on Linux, macOS and Windows. Add regression coverage
for behavior changes. Default tests use scripted responses. Mark tests needing
external services with `pytest.mark.live` and select them with `-m live`.
Keep the failing calculator fixture intact. Use a disposable copy for demos.

Update the [usage guide](docs/USAGE.md) for interface changes. Attach paired
results to performance claims. Review logs for private data before sharing
[issues](https://github.com/JagdeepSingh13/kestrel/issues).
