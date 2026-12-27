# Follow one repair through Kestrel

From the checkout, run the offline demo with Bash installed.

```sh
uv run pytest -qs tests/integration/test_runtime.py -k repairs_and_verifies
```

The [integration test](../tests/integration/test_runtime.py) scripts the model replies.
Bash, the file edit, the test runner and the terminal renderer are real. The
test copies a calculator into a temporary directory and approves its scripted
commands. Normal interactive commands run on your machine after approval.
A working directory alone does not isolate Bash.

## Read the trace

1. The first test run fails. Look at the exit status and the last diagnostic.
2. The agent searches for the function and reads its implementation. The mean divides by the number of values minus one.
3. The agent uses `edit_file` to fix the denominator after an approved read. The edit still needs verification.
4. The same test command now passes. The integration test checks both observations independently of the scripted final answer.

Follow the task from [runtime setup](../src/kestrel/runtime.py) into
[run_agent](../src/kestrel/core/loop.py). Each turn builds a bounded prompt,
receives one model response and repairs malformed actions. A token limit can
stop the run before a retry or command. The permission gate runs before Bash.
The model receives untrusted output while the [terminal](../src/kestrel/cli/ui/frontend.py)
renders a short preview from events. The renderer has no authority to run commands.

## When should a bigger model take over?

```sh
uv run pytest -q tests/reliability -k 'changing_shell_output or stuck_step'
```

The [watchdog](../src/kestrel/reliability/watchdog.py) compares the tool name,
arguments, error status and output digest. Identical observations warn on the
third consecutive occurrence and request escalation on the fourth. Changing
output resets that counter. Timestamps can hide repetition, so this remains
a heuristic. Consecutive failures and context exhaustion have separate limits.

The [ladder](../src/kestrel/ladder.py) chooses an available model, subject to
cloud consent. After a handoff the watchdog starts fresh. A successful tool
step can return control to the smaller model. With no higher model the run stops.

## M6 progress and completion

Run `uv run pytest -q tests/reliability/test_progress.py`. Follow the
[policy](../src/kestrel/reliability/progress.py) alongside the
[loop](../src/kestrel/core/loop.py).

1. **Observe.** Compare workspace metadata around each action. Record a
   `progress` event with the revision, whether the workspace changed, whether
   the action was a check and the last verified revision. No file contents
   are read for this comparison.
2. **Invalidate.** An edit advances the revision and clears verification.
   A passing check on an unchanged revision verifies only that revision.
   A configured shell command must match exactly. Without one, a few
   common commands such as `pytest -q` are recognized. A recognized check
   can still fail because of a setup issue.
3. **Recover.** Failing checks get an inspection hint. They still count
   toward repeat detection. Other execution errors count toward the
   consecutive failure threshold. The stale-edit hint asks the model to
   use the latest contents. Hints never execute a command.
4. **Finish.** On an edit task, a final reply with no observed change, a
   failed check or an outstanding required check gets one reminder per
   revision and reason, up to three per model. Repeating the same gap
   requests a step-up or ends the loop. Questions, explicit blockers and
   denials can return control to the user. Step and token limits still apply.

The eval harness explicitly marks repository tasks as edits. The interactive
coder infers edit intent from the request, so unusual phrasing can escape
the policy. Without a configured check the coder does not insist on
one after every edit. The metadata scan skips common caches and gives up
above 5,000 entries or on a filesystem error. Unknown state cannot establish
verification. Generated files or concurrent writes can look like changes.
A revision is evidence of activity, never a correctness guarantee.

## Edit reliability and context efficiency

Read [FileEvidence](../src/kestrel/reliability/edits.py) alongside the
[loop](../src/kestrel/core/loop.py). Run the regression cases with
`uv run pytest -q tests/reliability/test_edits.py tests/integration/test_runtime.py`.

### Why two different versions matter

Suppose the agent reads a module containing a lookup table and a function.
It overwrites the module with a corrected function and loses the table.
The old read is now invalid for answering a new request. It still tells us
what was lost. Kestrel compares the old and new lines, warns about the
missing binding and shows a small excerpt of removed text as untrusted data.
A repair that writes just the lookup table can then erase the function.
The second comparison must use the first edit as its starting point.

| Action | Can the next identical read reuse output? | Diff base |
|---|---|---|
| Read the original file | Yes, if the version still matches | Original file |
| Overwrite the file | No | First edit |
| Overwrite it again | No | Second edit |
| Read the latest version | Yes, if still unchanged | Latest observed file |

The diff uses line matching and simple declaration patterns. It flags
disappearing top-level Python definitions, imports and uppercase assignments,
empty files, and net losses of at least three nonblank lines and one third of
the original nonblank lines. This is a warning after execution. It cannot
prevent an overwrite, determine intent or undo an edit. A deliberate rename
may trigger a warning. For files without a complete prior read, the metadata
comparison can still flag deletion or truncation, but cannot reconstruct
the lost lines.

### Two ways to avoid repeated work

1. **Execution.** After permission checks, a matching full `read_file` or
   simple, single-path `cat` can reuse an earlier approved result. Arguments,
   file identity, size, modification time and change time must match. The cache
   lives for one run and tracks up to 24 small files, at most 32 KiB and
   1,000 lines each. Compound shell commands, partial reads and symlinks
   are excluded. Metadata comparison does not guarantee byte identity.
2. **Prompt.** [ContextManager.build](../src/kestrel/core/context.py) retains
   the newest identical read and replaces older copies with a short marker
   in the prompt. Tool IDs, recovery notes and the original transcript remain.
   This saves prompt space only if there is another model call. A cached read
   still uses one turn and may still trigger the repetition watchdog.

The trace records `cached` on a reused tool result, `read_reused` and
`destructive_edits` on progress events, and `destructive_edit` warnings.
The CLI shows warnings for up to three files per action. Read the independent
grade alongside these signals. A detected mistake may still be unresolved.

## Measure a change

List the repository issues without starting a model.

```sh
uv run kestrel eval --suite repo --list
```

With the [evaluation prerequisites](EVALUATION.md#compare-bash-and-structured-editing)
installed, try one issue before the whole suite.

```sh
uv run kestrel eval --suite repo --task routing
```

Compare the hidden grade, tokens and elapsed time across variants. Read the
trace for a failed attempt. Change one policy threshold, repeat with the
same model and budget, and check whether the fix trades fewer loops for
premature stops. Reserve the holdout suite until the policy is fixed.

## What changed after the Bash experiments

The [diagnostic](../evals/results/bash-diagnostic.md) found two structured
runs where a no-change reminder kept a successful repair alive. The loop
retains that check. The watchdog handles repeats. There is no additional
countdown, early stall cutoff or suppression of duplicate test commands.

In coding mode, a simple shell redirection that would overwrite source can
still be refused before execution. This check is heuristic. Permission checks
and post-edit diff warnings remain necessary. The Bash-only comparison keeps
its [experimental patch helper](../evals/kestrel_evals/_patch.py) inside
the evaluator. Production edits use `edit_file`.
