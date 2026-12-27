# Agent loop, context manager, event log (M2)

The agent loop is the heart of the harness: ask the model, run the tools it asks for, feed the results back, repeat until it answers or a budget runs out. The JSONL log records each step. Streaming text deltas go only to live subscribers.

## Structure

![One agent run: the loop, the window, and the checks before every tool](img/agent-run.svg)

The loop uses the provider, toolbox, permissions and ladder interfaces from `core/types.py`. It never imports a concrete provider or tool.

## From a task to a result

1. In Python, `kestrel.run` loads the agent, checks the project path and resolves a local backend. The shell enters through `cli/agent_run.py` with a conversation and terminal callbacks.
2. Both call `runtime.execute`. It opens the redacted log, builds the tool registry and applies the model's context limit.
3. `ladder.ModelLadder` supplies the model for each step. The Python entry point pins one model. The CLI may configure more rungs.
4. `core.loop.run_agent` checks tool permissions and budgets and returns a `RunResult`. For example, one directory listing followed by a final answer takes two steps.
5. The runtime closes providers and the log. Failed turns roll back conversation history and remembered reads. File changes already made remain on disk.

The loop treats tools uniformly. It does not identify test commands or maintain a
passing-test flag. Test evidence stays in tool results, including failed Bash commands.

## One run

Stops: `final` (answered), `max_steps`, `budget` (tokens or wall time), `cancelled` (Ctrl-C), `error` (backend failure).

## Context budget

Never dropped: system prompt, the original task, the latest assistant message and its tool results. Tokens are estimated as characters / 3.5. A single tool result over 1500 tokens is cut with a marker; the full text stays in the log.

## The run log

![How every step is recorded and used](img/run-log.svg)

### Comparing runs offline

1. `core/inspection.py` summarizes settings and counters from the two redacted logs. Missing settings in old logs stay unknown. A missing end event means the run is incomplete.
2. The comparison walks the task, tool definitions, model inputs and outputs, tool calls, permission decisions, results, errors and stop reasons in order. It ignores generated call IDs, timing and token usage when finding the first difference. The table shows settings and totals separately.
3. If the same prompt led to different answers, the first difference might be `Step 1 model_response.content`. Review both traces before attributing the change to a model or setting.
4. For regression tests, `FakeProvider.replay_log(path)` loads saved model replies including side files. It does not recreate the workspace or model state. Use a fake toolbox or an isolated fixture when feeding replies through the loop. The comparison itself executes no tools.

## Data, before and after

The model sees this (after step 1):

```python
[Message(role=system, content="You are a helpful agent. Use tools when needed..."),
 Message(role=user, content="What is 17 + 25? Then echo it."),
 Message(role=assistant, tool_calls=[ToolCall(id="c1", name="add", arguments={"a": 17, "b": 25})]),
 Message(role=tool, tool_call_id="c1", name="add", content="42")]
```

The log holds this (`~/.local/share/kestrel/runs/20261111-101502-8f3a.jsonl`, one line each, shortened):

```json
{"ts":"2026-11-11T10:15:02.120Z","run_id":"20261111-101502-8f3a","step":0,"type":"run_start","data":{"task":"What is 17 + 25? Then echo it.","model":"qwen3:8b","tools":["add","echo"]}}
{"ts":"...","step":1,"type":"model_request","data":{"messages":5,"est_tokens":412}}
{"ts":"...","step":1,"type":"model_response","data":{"raw_text":"","reasoning":"...","tool_calls":[{"id":"c1","name":"add","arguments":{"a":17,"b":25}}],"usage":{"prompt_tokens":398,"completion_tokens":61}}}
{"ts":"...","step":1,"type":"tool_call","data":{"id":"c1","name":"add","arguments":{"a":17,"b":25}}}
{"ts":"...","step":1,"type":"tool_result","data":{"id":"c1","content":"42","is_error":false,"ms":0}}
{"ts":"...","step":3,"type":"final","data":{"answer":"17 + 25 = 42."}}
{"ts":"...","step":3,"type":"run_end","data":{"stopped_reason":"final","steps":3,"prompt_tokens":1410,"completion_tokens":203,"wall_seconds":41.2}}
```

Every line passes the redactor first: values of env vars named like `*KEY*`, `*TOKEN*`, `*SECRET*`, `*PASSWORD*`, and known secret formats (`sk-...`, `ghp_...`, `Bearer ...`), become `[REDACTED]`. Tool results over 64KB go to a side file next to the log and the event stores its path.
