# Using Kestrel

[Installation](../README.md#quick-start) · [Local team](#local-team) ·
[Permissions and privacy](#permissions-and-privacy) · [Python API](#python-api)

## Start a session

Run `kestrel` in a project folder. The terminal displays the active model,
folder and mode. Type `/` to browse commands, Tab to complete, `@` to select
files and Ctrl+J for a newline. Esc stops a task. Ctrl+D or `/exit` quits.

| Terminal command | Scope |
|---|---|
| `kestrel` or `kestrel code` | Start chat or solo coding in the launch directory. Starting from home uses the configured workspace. |
| `kestrel --resume` | Reopen the latest saved conversation for this project. |
| `kestrel doctor` | List backends and installed models. |
| `kestrel chat --provider lmstudio --model NAME` | Connect to a running alternative server. |
| `kestrel ask "Explain a Python generator" -m qwen3:8b` | Send one request without tools. |
| `kestrel run "List files" --agent default -m qwen3:8b` | Use the configured workspace, normally `~/Documents/kestrel-workspace`. |
| `kestrel team -m qwen3:8b "Review the parser"` | Run the local team once in the current directory. |

Start the server yourself for one-shot commands and Python calls. Interactive
sessions can start the default Ollama server and stop it on exit. A server
that was already running stays up. To use a specific model, run
`ollama pull qwen3:8b` and select it with `/model qwen3:8b`.

## Work with a project

- `/code` switches to solo coding. `/chat` returns to general assistance.
  Direct repair requests get a reminder if the model describes a fix without
  changing a file. Questions and dry runs can finish without edits.
- `/workspace NAME` narrows the folder. `/workspace /` restores the launch
  folder. Changing folders clears the active conversation.
- `/clear` starts fresh. `/resume list` lists saved conversations.
  `/retry` repeats the last request. Check existing changes before retrying.
- `/model` selects a model. Use `/model info probe` to check capabilities,
  `/model think off` to disable thinking and `/tools context` for context use.
- For a PDF, ask for particular pages and citations. Local extraction reads
  up to five pages or 4,800 characters per call, with a 25 MB limit and no OCR.

## Local team

Try `/team demo` in a temporary project, or use `/team` and describe your
own task. Team mode stays active for follow-ups. Leave with `/code` or
`/chat`. Each role runs separately on the same local model without escalation.

| Role | What it can do | What it passes on |
|---|---|---|
| Explorer | List, search and read files for up to 5 steps and 60 seconds. | Up to 1,200 characters of checklist items covering target functions, tests and edge cases. |
| Coder | Inspect files, request edits and run approved commands for up to 20 steps. | The reviewer sees the original request, current files and path hints. It does not receive the coder's conclusions. |
| Reviewer | Read and search for up to 8 steps after a normal coder finish. | A possible defect, an abstention or an inconclusive result. |

**Can the coder act on the review?** In an interactive session, send a
follow-up such as “Reproduce the reviewer's example and fix it only if it
fails.” If the coder turn was kept and review finished with a successful file
read, up to 2,400 characters of feedback are available in conversation history.
The agents do not automatically debate or retry. One-shot and benchmark runs
end after review. Cancelling a role stops the remaining work. Existing edits stay.

The reviewer must cite a matching source line it read and supply an input
with distinct expected and inferred outcomes. Kestrel checks the citation
and format. It does not run that example. A successful team command means
the workflow completed, and says nothing about whether the code is correct.

## Inspect and verify

Use `/trace` or Ctrl+O for the latest run and `/trace session` for all roles.
Try `/trace ID --prompt 3`, `/trace --compare ID` or `/trace export ID --step 3`.
For one-shot runs, use `kestrel trace last --json`.

A passing project check means a recognized command succeeded on the latest
observed revision. Editing again makes it unchecked. Unknown means workspace
tracking was unavailable. Set `test_command: python3 -m unittest` in a coder
profile to recognize an exact command. It still needs approval. Only the
[benchmark runner](../evals/README.md) supplies an independent grade.

## Permissions and privacy

Check `/tools` when changing modes. The built-in coder reads and searches
automatically and asks before file changes and shell commands. “Always”
applies to one tool for the current run. General chat can create or append
files without asking. File tools are workspace-scoped. Approved Bash and
Python commands run on the host and can reach outside the workspace.

Keep secrets outside the workspace. Git ignore rules do not restrict file
reads. Log redaction does not filter model inputs. Treat prompts, traces,
exports and input history as private. On a default Unix setup, interactive
sessions live under `~/.local/share/kestrel-live/projects/` and one-shot runs
under `~/.local/share/kestrel/`. Override both with `KESTREL_DATA_DIR`.
Interactive data stays separated by project.

### Optional OpenRouter access

Use `/model cloud setup` and enter your key at the masked prompt. Kestrel
uses the OS credential store. `OPENROUTER_API_KEY` takes precedence.
Use `/model search qwen` to choose a model. Paid models can incur charges.

**Continue here** can share prior conversation and tool output.
**Separate chat** omits previous messages. Either can send file contents
and command output when tools are enabled. Select no tools to limit access.
Use `/model cloud off` to disable escalation. `/model cloud forget` removes
the stored key and model without revoking the key or changing environment variables.

## Configure an agent

Set `default_model`, `default_provider` or `workspace` in
`~/.config/kestrel/config.toml` or `%APPDATA%/kestrel/config.toml` on Windows.
Set `KESTREL_CONFIG` for a different path.

Save this as `reader.yaml` and run
`kestrel run "Summarize the files" --agent ./reader.yaml -m qwen3:8b`.
The agent works in the configured workspace.

```yaml
name: reader
system: Inspect the requested files and cite their paths.
tools: [list_dir, search_files, read_file]
```

Place named profiles in `agents/` beside the config file. An editable
Kestrel checkout's own `agents/` takes precedence. Team mode uses shipped
roles. Define MCP servers in [configuration](../src/kestrel/core/config.py),
select tools in [agent YAML](../src/kestrel/agents/schema.py) and inspect
servers with `/tools mcp`. External tools have their own access boundaries.

## Python API

Install into your Python environment with `uv add /path/to/kestrel` or
use `uv run python` from the checkout after `uv sync --locked`. A tool
installation alone does not add Kestrel to other Python environments.

```python
import asyncio
import kestrel

result = asyncio.run(kestrel.run(
    "Explain the project structure without editing files.",
    workspace=".",
    model="qwen3:8b",
))
print(result.answer, result.checks, result.run_id)
```

Each call starts fresh. Use `kestrel.run_team` with the same arguments for
separate `explorer`, `coder` and `reviewer` results. Both APIs use local
providers and deny actions requiring approval unless an async
`confirm(call, spec)` callback returns `"yes"` or `"always"`. A synchronous
event callback receives events before redaction. Its signature is
`on_event(event)` for solo and `on_event(role, event)` for team.

To update a tool installation, run `uv tool install --python 3.12 --reinstall .`
from the updated checkout. Remove it with `uv tool uninstall kestrel`.
