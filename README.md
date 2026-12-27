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

Open a new terminal in a project and run `kestrel code`. Have Bash on PATH
for shell commands. With default settings Kestrel starts Ollama if needed,
prefers an installed `qwen3:8b`, and otherwise uses the first installed model.
If there are none, it asks before downloading one.

## Try a repair on a disposable project

From the Kestrel checkout on macOS or Linux, with Python 3 available, run

```sh
demo=$(mktemp -d)
cp -R tests/fixtures/coder/calc "$demo/project"
cd "$demo/project"
python3 -m unittest
kestrel code
```

The first run should fail one of three tests. Give Kestrel this task.

> Fix the mean calculation without changing the tests. Run `python3 -m unittest`
> and tell me what changed.

Review each request. The coder reads and searches automatically, asks before
edits and commands, and starts Bash in the project. **Approved commands can
access files outside the project.** Type `/trace` to inspect the actions and
`/exit` to quit. Rerun `python3 -m unittest` yourself. A correct fix passes
all three tests. Model results vary.

Use `kestrel` for general chat, `/code` to switch modes, `/tools` to check
permissions and `kestrel --resume` to continue a project session.

## What we measured

On 15 synthetic Python issues with local Qwen3 8B, the five-tool coder
passed **9/15** independent grades, up from **3/15** in the earlier run.
Tokens per solve fell from 47,648 to 19,390. Both runs used a 10-step cap.
The newer run also provided more informative public tests.
[Inspect the results and limitations](evals/README.md).

[Usage and privacy](docs/USAGE.md) · [Next experiments](docs/ROADMAP.md) ·
[Architecture and development](CONTRIBUTING.md) · [Apache 2.0](LICENSE)
