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
