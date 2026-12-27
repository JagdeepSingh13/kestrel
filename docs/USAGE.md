# Using Kestrel

| Command | Does |
|---|---|
| `/help` | everyday commands. Use `/help all` for the full list |
| `/chat`, `/code [NAME]` | switch to general chat or coding, optionally in a subfolder |
| `/context` | inspect the token budget |
| `@`, Ctrl+J, Ctrl+O | complete a file path, add a line, show the last trace |
| `/model` | switch between local and OpenRouter models in the same chat or coding session. Filter with `/model search qwen` |
| `/provider [name]` | list backends, or switch |
| `/retry [up]` | send your last message again; `up` sends it to the bigger model, with the answer you rejected |
| `/color on` or `/color off` | override terminal colors for this session. Blue marks your messages, cyan marks replies, yellow marks tools and magenta marks cloud mode |
| `/cloud` | OpenRouter setup, credentials and escalation |
| `/ladder [models\|off]`, `/up` | show or set the models to step up to; start the next message one model up |
| `/think [on\|off\|show\|hide]` | let the model think first (off by default), and show or hide it |
| `/profile [probe]` | what Kestrel knows about the model: tools, thinking, real window |
| `/trace [id] [--full]` | a run step by step (`/trace list` for recent runs, `--prompt N` for exactly what the model saw) |
| `/report-failure [id]` | save a bad step as a test case, secrets removed (`--step N`) |
| `/agent`, `/agent NAME` | list agents, or switch (keeps the conversation) |
| `/tools` | the agent's tools and permissions |
| `/workspace [NAME]` | the agents' folder; `NAME` limits them to one folder in it (a repo) |
| `/clear` | start a new conversation (the old one stays saved) |
| `/resume list`, `/resume [id\|last]` | list saved conversations; pick one up (`kestrel --resume last` from a terminal) |
| `/mcp [tools\|restart] [name]` | MCP servers from your config, their tools; restart one |
| `/doctor` | check which backends are running |
| `/exit` | leave (also Ctrl-D) |

An agent is a YAML file: which model, what instructions, which tools, how careful to be.

```yaml
name: counter
description: Counts lines in files and writes a short report.
system: |
  You count lines in files and write short, accurate reports.
tools: [list_dir, read_file, write_file]
```

Agents are found in `agents/` in the project, then `~/.config/kestrel/agents/`, then the built-in ones. Optional settings live in `~/.config/kestrel/config.toml` (default model, default backend, extra backends, the workspace folder). API keys never go in that file, only the name of the environment variable holding them.

For automation, `kestrel run "task" --agent NAME` keeps using the configured workspace.
Use `kestrel trace last` for those runs and `/trace` inside the shell for interactive
project runs. `kestrel ask "..."` sends one message without tools. `kestrel doctor`
checks running backends.

### Coding with Bash

`kestrel code` selects the coder with one tool, `run_shell`. It uses Bash to inspect,
edit and test the project. Bash must be on PATH (including on Windows, for example
through Git Bash). Every command asks for approval by default. Each call starts a
fresh shell in the project folder; directory and environment changes do not persist.
Commands have a timeout and capped output. Ctrl-C stops the running process group.
The workspace is a working directory, not an OS sandbox.

Custom agents using `repo_map`, `run_tests`, `git_status` or `git_diff` must replace
those tools and their prompt instructions with `run_shell`. An optional `test_command`
is now a prompt hint, not an automatically selected runner. General file/PDF tools
remain available through `/chat`. Test results appear in command output and the final
answer; Kestrel does not infer a passing test suite from an arbitrary successful command.

### OpenRouter setup and chat

1. Start `kestrel` and type `/cloud setup`. Wait for the masked prompt before pasting your [OpenRouter key](https://openrouter.ai/settings/keys). Kestrel verifies a new key and saves it in the OS credential store (Keychain on macOS). If the store is unavailable, setup stops. You can also supply `OPENROUTER_API_KEY` in the environment, which takes precedence on launch.
2. Pick a tool-capable model. Free choices appear first. Kestrel remembers the model across projects and enables escalation for this session. Use `/model search free`, `/model search paid` or `/model search qwen` to change it. Prices are token estimates with 500 output tokens and exclude additional charges.
3. Enter `/model`, select a cloud model and choose **Continue here** to keep the current conversation or **Separate chat** to leave earlier messages on your machine. Both options offer the active agent's tools or no tools. Continuing sends prior messages and tool results that fit the model's context window to OpenRouter. **Agent instructions, file contents and command output may be sent automatically when tools are enabled.** Paid models can charge for each turn.
4. Switch between `/code` and `/chat` without changing models. Use `/tools` to check permissions. If you chose no tools, Kestrel asks before enabling them. Pick a local model in `/model` to switch back. Shared conversations keep both models' replies and resume locally. Separate cloud chats leave your original session unchanged and cannot be resumed. Input history and run logs remain local.

Use **`/model`** to switch mid-conversation. The interactive picker reads the current local backend and OpenRouter’s public tool-capable model list. Browsing sends no messages or key. Confirm a cloud selection to share conversation context. For direct switches use `/model openrouter:vendor/model` or `/model local:qwen3:8b`. From a separate cloud chat, selecting a local model continues that thread locally in its own saved session. Choose **Return to previous chat** in `/model` to restore the original thread.

On later launches, use `/model` directly. For occasional coding help, use `/up` for the next message or `/retry up` for the previous one. Use `/cloud on` to restore the saved model for escalation and `/cloud off` to disable session escalation. The saved preference alone never starts cloud chat. Use `/cloud key` to replace the key or `/cloud forget` to remove the saved key and model. This leaves environment variables and the key at OpenRouter unchanged.

### Reading PDFs

Ask the default agent (`/chat`) to summarize a local PDF, for example
`Summarize problem statement 1 and cite the pages.` The `read_pdf` tool uses
pypdf locally and labels each page. It accepts PDFs up to 25 MB and returns up
to five pages or 4,800 characters per call, with instructions for continuing.
Image-only pages need OCR. Kestrel does not perform OCR. As with other files,
the selected model receives the extracted text and the run log records it.

## Compare saved runs

Use `/trace list` to find a run ID, then `/trace --compare ID` to compare the latest
run with it. Changed settings and totals are highlighted. The first difference
points to a field such as `Step 2 tool_result.content`. Inspect the next prompt
with `/trace ID --prompt 3` to see how the result affected the model.

From a terminal, the same logs work offline.

```sh
kestrel trace --list
kestrel trace last --json
kestrel trace last --prompt 1
kestrel trace RUN_A --compare RUN_B --json
```

Replace RUN_A and RUN_B with IDs or unique prefixes. JSON summaries omit prompt
and reply text. Treat full traces and prompts as private. A final answer means
the agent stopped normally. It doesn't establish that the task was solved.

## Run from Python

With your local backend running and the model installed, run this from a project directory.

```python
import asyncio
import kestrel

result = asyncio.run(kestrel.run(
    task="Find the test for the mean function and explain what it checks.",
    workspace=".",
    model="qwen3:8b",
    agent="default",
))
print(result.answer)
print(result.run_id, result.stopped_reason, result.steps)
```

Inside an async function, use `await kestrel.run(...)`. Each call starts a fresh conversation
with one local model. The backend must already be running. Remote providers and MCP agents
are available in the CLI only. The Python API declines actions requiring approval, including
all coder shell commands, unless you pass an async `confirm(call, spec)` callback
returning `"yes"`, `"no"` or `"always"` (for that tool during this run).
An optional synchronous `on_event(event)` receives live events **before redaction**.
Use the redacted run log for inspection. See the [runtime walkthrough](diagrams/agent-loop.md).
