# Kestrel

[![CI](https://github.com/JagdeepSingh13/kestrel/actions/workflows/ci.yml/badge.svg)](https://github.com/JagdeepSingh13/kestrel/actions/workflows/ci.yml)

**A local-first coding agent harness for small language models.**

A model can only think and decide. Kestrel is everything around it: what goes in, what it may do, what gets checked, and what gets recorded. It is built for 3B to 14B models on an ordinary 16GB laptop, works with any OpenAI-compatible backend (Ollama, LM Studio, llama.cpp, mlx-lm, vLLM), and defines agents as small YAML files instead of code.

The coding agent has one tool, Bash. Kestrel asks before running commands,
feeds results back to the model and can hand a stalled task to a stronger model.
[Walk through a real repair and the step-up policy](docs/HARNESS.md) or
[compare Plain Bash, Kestrel+tools and Kestrel+Bash](docs/EVALUATION.md#compare-bash-and-structured-editing).

[See the M6 experiment, results and reproducible reports](evals/results/README.md).

## Quick start

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and
[Ollama](https://ollama.com/download). From a terminal, run

```sh
git clone https://github.com/JagdeepSingh13/kestrel.git
cd kestrel
uv tool install --python 3.12 .
uv tool update-shell
```

Already cloned the repo? Run just the two `uv` commands in the checkout.
Open a **new terminal** in the project you want to work on and type `kestrel`.
No virtual environment activation or project copying is needed.

| Command | What opens |
|---|---|
| `kestrel` | Chat with tools in the current folder |
| `kestrel code` | The coder agent in the current folder |
| `kestrel --resume` | The last saved conversation for this project |
| `kestrel --help` | All commands and options |

**First start.** Kestrel connects to local Ollama or starts it if needed.
It prefers `qwen3:8b` when installed, then the first installed model. If you
have no models, Kestrel asks before downloading one. Explicit model choices
and configuration take precedence. For an already running LM Studio server,
try `kestrel chat --provider lmstudio`.

**Try it.** Ask “What files are in this folder?” Use `/code` to switch to coding,
`/chat` to return to chat and `/trace` to inspect the last run. Press **Esc** to
stop a task. Type **/exit** or press **Ctrl+D** at an empty prompt to quit.
Quitting stops Ollama only if this session started it. That can interrupt other
clients using the same server.

**Updates.** After pulling changes, run `uv tool install --python 3.12 --reinstall .`
from the checkout. To work on Kestrel itself, use the
[editable install](CONTRIBUTING.md#setup). To remove the command, run
`uv tool uninstall kestrel`.

## Using the shell

Type a request in the project folder. Use `/model` to change models during a conversation,
`/tools` to inspect permissions, and `/help` to browse commands. For cloud models,
`/cloud setup` stores your OpenRouter key in the OS credential store. Continuing a
conversation with a cloud model can send previous messages and tool results to OpenRouter.

See the [usage guide](docs/USAGE.md) for commands, cloud setup, PDFs, traces and the Python API.

## How Kestrel works

Kestrel gives the model workspace tools, checks permissions before actions, and records
each turn for inspection. The coder uses one Bash tool to inspect code, edit files,
run project tests and review diffs. Commands require approval and have time and output limits.
Use `/trace` to see the calls and results behind a reply.

![The shell-only coder](docs/diagrams/img/coder.svg)

See the [coder walkthrough](docs/diagrams/coder.md) for execution details and migration notes.

- [Architecture diagrams and walkthroughs](docs/diagrams/README.md)
- [Design and milestone roadmap](docs/SPEC.md)
- [Run coding evaluations](docs/EVALUATION.md)
- [Coding experiments and results](docs/CODING-AUDIT.md)
- [Project terminology](GLOSSARY.md)

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

[Apache-2.0](LICENSE)
