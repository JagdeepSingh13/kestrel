# Kestrel

[![CI](https://github.com/JagdeepSingh13/kestrel/actions/workflows/ci.yml/badge.svg)](https://github.com/JagdeepSingh13/kestrel/actions/workflows/ci.yml)

**Use a local model to fix a failing test from your terminal.** Kestrel lets you
review proposed edits and commands, then inspect exactly what the model tried.
It works with tool-capable models on Ollama and other OpenAI-compatible servers.
No cloud account is required for local coding.

## Get started

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and
[Ollama](https://ollama.com/download). From a terminal, run

```sh
git clone https://github.com/JagdeepSingh13/kestrel.git
cd kestrel
uv tool install --python 3.12 .
uv tool update-shell
```

Open a new terminal in a project and run `kestrel`. Have Bash on PATH
for shell commands. With default settings Kestrel starts Ollama if needed,
prefers an installed `qwen3:8b`, and otherwise uses the first installed model.
If there are none, it asks before downloading one.

## Try the coding team

Inside `kestrel`, type `/team demo`. Choose a repair or a review of a bug
that slips past passing tests. The demo uses a temporary folder and returns
you to your session when it finishes.

For your own project, type `/team`, then describe a task. A read-only Explorer
maps the relevant files. The Coder implements the request. A read-only
Reviewer examines the result in a fresh context. All three run sequentially
on the same local model. Review each proposed change or command.
**Approved shell commands can access files outside the project.**

Use `/trace session` to inspect runs, `/code` for solo coding, `/chat` for
general chat and `/exit` to quit. Run `kestrel --resume` to continue.
[How the handoff works](docs/USAGE.md#local-team).

## What we measured

On 15 synthetic Python issues with local Qwen3 8B at 16K, solo coding
passed **9/15** independent grades and team mode passed **8/15**.
The team edited files on all 15 issues but took 75% longer overall.
Use `/code` for routine repairs. Team mode remains experimental.

A later [five-issue check](evals/README.md#five-issue-handoff-check) with
structured handoffs scored 3/5 for the team and 2/5 for solo. These are
selected tasks from the original suite.
[Inspect the results and limitations](evals/README.md).

[Usage and privacy](docs/USAGE.md) · [Next experiments](docs/ROADMAP.md) ·
[Architecture and development](CONTRIBUTING.md) · [Apache 2.0](LICENSE)
