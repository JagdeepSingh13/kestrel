# Using Kestrel

[Install and try the calculator](../README.md). To update after pulling,
run `uv tool install --python 3.12 --reinstall .` in the checkout.
Remove the command with `uv tool uninstall kestrel`.

## Pick a workspace

| Command | Workspace and behavior |
|---|---|
| `kestrel` or `kestrel code` | Chat or code in the launch folder. Starting from home uses the configured workspace. |
| `kestrel --resume` | Continue the latest project conversation. |
| `kestrel doctor` | Check available backends and models. |
| `kestrel chat --provider lmstudio --model NAME` | Use an already running LM Studio server. |
| `kestrel ask "Hello" -m qwen3:8b` | Single model request without tools. |
| `kestrel run "List files" --agent default -m qwen3:8b` | Use the configured workspace, normally `~/Documents/kestrel-workspace`. |

For one-shot commands, start the backend first. The interactive shell manages
the default Ollama endpoint. Quitting stops a server it started, which can
interrupt other clients.

## Inside the shell

Type `/` to browse, Tab to complete, `@` for files and Ctrl+J for a newline.
Esc stops a task. Use `/exit` or Ctrl+D at an empty prompt to quit.

- `/team` runs Explorer → Coder → Reviewer. Try `/team demo` first.
- `/code` switches to the coder. Search and read are automatic. Exact edits,
  file creation and Bash commands ask first. “Always” applies to that tool
  for the current run. File tools stay within the workspace. Bash and Python
  run on the host and can reach outside it. Review commands before approval.
- `/chat` returns to general tools. Check `/tools` when switching agents.
  Chat can create and append files without confirmation. For a PDF, request
  specific pages and citations. Extraction is local, up to five pages or
  4,800 characters per call, with a 25 MB file limit and no OCR.
- `/workspace NAME` selects a subfolder. `/workspace /` resets to the launch
  workspace. Changing folders clears conversation context. `/clear` starts
  fresh and `/resume list` shows saved chats.
- `/model` selects a model. Try `/model info probe`, `/model think off` or
  `/tools context` to inspect capabilities and estimated prompt size.
  `/retry` repeats your last request. `/retry up` uses the next configured
  model. Check existing changes before retrying.

## How coding requests finish

Direct requests such as “Fix the parser” and “Implement pagination” get a
bounded reminder if the coder ends with a plan and no observed change.
Questions, dry runs and read-only requests do not require edits. The intent
check uses English wording and never grants permission. The agent can ask
for clarification. A repeated missing replacement is skipped on the same
file version. A corrected edit still goes through normal approval.

## Check the work

Use `/trace` or Ctrl+O for the latest turn. Inspect the last command, its
output and whether a recognized check passed on the latest observed revision.
The project check status appears in the terminal, trace and Python
`result.checks`. A pass means a recognized command succeeded on the latest
observed revision. A subsequent edit makes it unchecked. Unknown means
workspace tracking was unavailable. A project check can miss regressions.
Only the evaluation runner supplies a separate independent grade.

A coder YAML can set `test_command: python3 -m unittest` to identify an
exact check. Execution still requires consent. On failure, the coder uses
diagnostics from test output and short excerpts from source it already saw.
Values missing from the test output may remain unknown.

Use `/trace list`, `/trace ID --prompt 3` or `/trace --compare ID` for project
runs. `/trace export ID --step 3` creates a regression case. For one-shot runs
use `kestrel trace last --json` or `kestrel trace RUN_A --compare RUN_B`.

Treat prompts, traces, input history and exports as private even after
redaction. Default project data lives under `~/.local/share/kestrel-live/projects/`
and one-shot data under `~/.local/share/kestrel/`. Set `KESTREL_DATA_DIR`
to override both. Interactive runs use a project subdirectory.

## Optional cloud access

From a local session, run `/model cloud setup`. Enter the key only at the
masked prompt. Kestrel verifies it and uses the OS credential store.
`OPENROUTER_API_KEY` takes precedence. Never paste keys into chat.

Keep credentials outside the workspace. Git ignore rules do not prevent
file tools from reading a path. Log redaction does not filter model input.

Choose a model with `/model search qwen`. **Continue here** can send previous
messages and tool results to OpenRouter. **Separate chat** excludes earlier
messages and cannot be resumed as a cloud session. Either mode can send
instructions, file contents and command output if tools are enabled.
Choose no tools to limit access. Paid models may charge per turn.

From local chat, `/model up` requests the next model once. Use `/model cloud off`
to disable session escalation. `/model cloud forget` removes the saved key
and model without revoking the key or changing environment variables.

## Configure an agent

Set `default_model`, `default_provider` or an absolute `workspace` in
`~/.config/kestrel/config.toml` (Windows uses `%APPDATA%/kestrel/config.toml`).
`KESTREL_CONFIG` selects another file. Save this example as `reader.yaml`
and run `kestrel run "List files" --agent ./reader.yaml -m qwen3:8b`.

```yaml
name: reader
system: Inspect the requested files and cite their paths.
tools: [list_dir, search_files, read_file]
```

Install named agents in `agents/` beside the config file. In an editable
install the Kestrel checkout's own `agents/` takes precedence. Built-ins
come last. Define external MCP servers in [configuration](../src/kestrel/core/config.py)
and select tools in the [agent YAML](../src/kestrel/agents/schema.py).
Inspect configured servers with `/tools mcp`. External tools have their own
access boundaries.

## Python API

With a local server running, use an existing project folder.

```python
import asyncio
import kestrel

result = asyncio.run(kestrel.run(
    task="Find the test for mean and explain it.",
    workspace=".",
    model="qwen3:8b",
    agent="default",
))
print(result.answer, result.run_id, result.stopped_reason, result.steps)
```

Each call starts fresh. Remote providers and MCP agents require the CLI.
The API declines actions requiring approval unless an async
`confirm(call, spec)` returns `"yes"` or `"always"`. Return `"no"` to deny.
Use `require_edit=True` for repair tasks. A synchronous `on_event(event)`
callback receives data before log redaction.

## Local team

Run `kestrel` in a project. Type `/team` and enter a task, or use
`/team Check the error handling in main.py` to start immediately.
Team mode stays on for follow-ups and saved sessions. Use `/code` or
`/chat` to leave. It uses a single local model with escalation disabled.
Esc stops the current task. Cancelling exploration skips coding. A stopped coder skips review. If you stop the
reviewer, the coder's work stays. Use `/trace session` for role traces.
The coder sees up to 2,400 characters of completed review feedback on
follow-ups. The reviewer starts fresh each time, so restate requirements
that matter to a follow-up review.

`/team demo` offers a repair or read-only review in a temporary folder.
Demo files, history and traces are discarded on return. Only approve
commands you trust, since shell commands can access other folders.

### One-shot and Python use

`kestrel team -m qwen3:8b "Fix the failing tests"` uses the current directory.
Start your local provider first. Python callers can use
`await kestrel.run_team(task, workspace=path, model=model, confirm=confirm)`.
Without an approval callback, Python denies edits and commands.

The Explorer can list, search and read files. It has up to five steps
and 60 seconds. The coder gets a checklist of up to 1,200 characters.
Target rows map a file and function to required behavior. Test rows identify
existing coverage. Edge rows describe an input and the expected result.
Malformed rows are dropped. If exploration reaches its limit or supplies
no usable rows, the coder still gets the original request. The notes are
untrusted and do not grant permission to edit files.

The shipped coder gets up to 20 steps. If it finishes normally, the reviewer
gets up to 8 steps with its own context, the original task and path hints
from tool calls. These paths may include unchanged files. All three roles use the
same local model in sequence and write separate traces. The reviewer can
list, search and read files. It never receives the coder's conclusions,
executes commands or sends changes back automatically.

A possible defect must cite a numbered line matching a file the reviewer
read, give an input and distinguish the expected and inferred outcomes.
Kestrel checks the citation and the output format. It does not execute the
suggested input. The terminal shows the checked finding, an abstention or
an inconclusive result. Raw model responses remain in the local trace.

A successful exit means coding and review finished and the reviewer read at least
one file. It says nothing about whether tests passed or defects remain.
Review can miss bugs or flag valid behavior. Check concrete examples before
acting. Use `kestrel code` for single-agent interactive work.
