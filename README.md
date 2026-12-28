# Kestrel

[![CI](https://github.com/JagdeepSingh13/kestrel/actions/workflows/ci.yml/badge.svg)](https://github.com/JagdeepSingh13/kestrel/actions/workflows/ci.yml)
[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-3776AB)](pyproject.toml)
[![Apache 2.0](https://img.shields.io/badge/license-Apache%202.0-276749)](LICENSE)

**Run a coding agent on your own machine.** Kestrel gives small, tool-capable
models a terminal workspace where they can inspect code, propose edits and run
tests. You can follow each action live, approve changes and reopen the trace
when something goes wrong.

Use it from the terminal or embed the [Python API](docs/USAGE.md#python-api).
Local coding works without a cloud account.

## Quick start

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and
[Ollama](https://ollama.com/download). Have Git and Bash on your PATH.

```sh
git clone https://github.com/JagdeepSingh13/kestrel.git
cd kestrel
uv tool install --python 3.12 .
uv tool update-shell
```

Open a new terminal **in the project you want to work on** and run
`kestrel`. By default it starts Ollama if needed, prefers an installed
`qwen3:8b` and asks before downloading a first model.

### Try a repair without changing your project

Type `/team demo` and choose **Repair a failing test**. Watch the Explorer
locate the code, review the Coder's proposed edit, then see the Reviewer's
assessment. The demo uses a temporary project and removes it afterward.

### Work in your repository

For routine repairs, start with `/code`. A good first request gives the
coder one specific failure and a way to check its work.

```text
/code
Fix the failing parser test. Keep the tests unchanged and run python -m pytest -q.
/trace
```

| Inside Kestrel | What happens |
|---|---|
| `/code` | One coder searches, edits and checks the project. |
| `/team` | Three roles use the same local model in sequence. Review is advisory. |
| `/chat` | Return to the general assistant. Use `/tools` to see permissions. |
| `/trace session` | Inspect the actions and results for each run. |
| Esc · `/exit` | Stop a task or quit. Run `kestrel --resume` later to continue. |

**Review commands before approving them.** The built-in coder asks before
edits and commands. Shell commands run on your machine and can access files
outside the project. [Permissions and privacy](docs/USAGE.md#permissions-and-privacy)

## What we measured

On 15 synthetic Python issues with Qwen3 8B running locally at 16K context,
the solo coder solved **9/15** and the experimental team solved **8/15**.
Median times were 36 and 58 seconds respectively. A later five-task check
of structured handoffs favored the team 3–2. These small development runs
do not establish a general advantage for either mode.

[Benchmark methods and reports](evals/README.md) · [How agents share feedback](docs/USAGE.md#local-team)

## Explore the project

- [Usage guide](docs/USAGE.md) — commands, custom agents, providers and Python examples.
- [Development guide](CONTRIBUTING.md) — repository map, architecture and local checks.
- [Roadmap](docs/ROADMAP.md) — open questions and how to measure progress.
- [Apache 2.0 license](LICENSE)
