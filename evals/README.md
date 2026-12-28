# Local coding benchmark

The repository benchmark pairs **solo Coder** (`production`) with
**Explorer → Coder → Reviewer** (`team`). Each issue starts from the same
files in two fresh workspaces. Order alternates by issue. The extended
suite has 15 issues and 30 attempts. The two holdouts stay separate.

Both use the [shipped coder](../src/kestrel/agents/builtin/coder.yaml)
with read, search, edit, write and isolated shell tools. The benchmark gives
each coder 10 steps and 120 seconds at temperature zero, thinking off, with
simulated approvals. Interactive coding defaults to 20 steps and temperature 0.2.

The team has additional time for two read-only roles, each capped at 60 seconds.
The Explorer has five steps and can send the coder up to 1,200 characters
of notes. The Reviewer has eight steps after a normal coder finish. It sees
the task and path hints, without the coder's conclusions or any grades.
Review cannot change files. If the coder hits a limit, review is skipped.
Every attempt counts, including timeouts. Compare independent passes, edits,
regressions, final public checks, elapsed time and reviewer findings.
Elapsed time includes grading and all roles. Raw model counters in the JSON
trial refer to the coder. Trace IDs point to local logs.

## Five-issue handoff check

[Paired report](results/handoff-16k.json) · Qwen3 8B on Ollama at 16K.
Run `kestrel eval --suite handoff` to repeat. These five development tasks
were selected before rerunning. Each approach previously solved two of
them. This diagnostic subset cannot establish an overall improvement.

| Issue | Solo | Team | Team observation |
|---|---|---|---|
| Unique | No edit | Pass | Checklist preserved order and case |
| Intervals | Hidden failure | Hidden failure | Checked touching endpoints and missed empty intervals |
| Duration | Pass | Pass | Reviewer misread zero padding |
| Tax | Hidden failure | Modified tests | Both functions changed, but a protected test was edited |
| Labels | Pass | Pass | Coder reached the step limit after checking the patch, so review was skipped |

Solo passed 2/5 in 122.9 seconds. Team passed 3/5 in 207.4 seconds.
Neither regressed existing behavior. Labels was the team's gain versus
its previous run. Unique was the gain versus solo this round. In a separate
Docker check the tax implementation passed with the original tests restored.
The official result remains a failure.

Every handoff had at least two usable rows. The Explorer named only one
of two functions on both tax and labels. Four reviews completed. The live
validator admitted one claim, duration. It was false. After adding support
for JSON values beyond strings, offline replay also admitted the incorrect
intervals claim. Unique and tax gave identical expected and actual results.
The saved report records the original live decisions.

In Docker, the reviewed code returned `2:05` for 125 seconds and correctly
rejected overlap between [1, 2) and [2, 3). It incorrectly reported overlap
between [3, 3) and [1, 5). A matching source citation does not establish
the predicted behavior. Review never changed the scored files.

## Solo versus team at 16K

[Full paired report](results/team-16k.json) · local Ollama · Qwen3 8B
`500a1f067a9f7826` · 16,384 context · one round on 15 synthetic Python issues.

| Outcome | Solo | Team |
|---|---:|---:|
| Independently graded passes | 9/15 | 8/15 |
| Changed files | 13/15 | 15/15 |
| Regressions | 0 | 2 |
| Recognized final check after an edit | 11/13 | 12/15 |
| Passed both final check and grade | 7/15 | 7/15 |
| Median time | 36.4 s | 58.4 s |
| Total time | 519.7 s | 910.5 s |
| Simulated approvals | 48 | 48 |

The team alone solved unique, defaults and suffix. Solo alone solved paging,
CSV, chunks and labels. The team regressed labels and stock. One round
cannot establish a reliable difference. Read-only review cannot improve
the graded files. A gain could come from exploration or run variation.

The Explorer finished all 15 attempts. Six team coders stopped early,
leaving nine reviews. Eight reviewers read a file and four directly read
the public tests. The archive reviewer searched without opening a file
and incorrectly claimed that missing archive flags excluded records.
The unique reviewer labeled identical expected and actual values a defect.

Both approaches passed public checks yet failed hidden cases on intervals
and tax. Review missed both failures. The Explorer mentioned zero-length
intervals but the fix only covered touching endpoints. For tax, the team
updated `invoice` and left the required `total` API unchanged. The reviewer
noticed an unreachable return but missed the API requirement.

The report preserves the launch-time source hash. The interactive integration,
report formatting and handoff refactor were finished after launch. The
running process used the same loaded code throughout. For this report,
`tools_by_variant` describes the active tools. The older `agent_tools`
field lists legacy defaults. Role traces are local and excluded from Git.

```sh
kestrel eval --report evals/results/team-16k.json
uv run python scripts/score_coder.py evals/results/team-16k.json
```

## Reproduce the comparison

Install with `uv sync --locked`. Start Docker and a local Ollama server with
Qwen3 8B installed. For the recorded configuration, start the server with
`OLLAMA_CONTEXT_LENGTH=16384 ollama serve` in a separate terminal. Verify
the loaded model's context with `ollama ps`.

```sh
docker pull python@sha256:3ed2b2d6f92e4b4fce1ae0ea0e6759f05799626387ec288962e947565ab7d3dc
docker pull python@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2
uv run kestrel eval --suite extended --list
uv run kestrel eval --task routing
```

For a full repeatability study, run three paired rounds. Each has 15 tasks and 30 attempts. The runner
alternates which agent goes first by task. Reverse the opening order in the
middle round. Substitute the three printed report paths in the last command.

```sh
uv run kestrel eval --suite extended
uv run kestrel eval --suite extended --reverse
uv run kestrel eval --suite extended
uv run python scripts/score_coder.py first.json second.json third.json
```

Use `kestrel eval --report first.json` offline or add `--compare previous.json`
for paired changes. The [scorecard](../scripts/score_coder.py) requires complete
matching rounds with distinct traces. Timeouts count as failures. The p90 uses nearest rank.

## What the grader sees

The [runner](kestrel_evals/runner.py) creates a fresh copy of each
[fixture](kestrel_evals/tasks/). The task and README identify the available
public test command. The coder runs Python via Bash and sees the traceback.
Its report tracks exact invocations of the suggested check separately from
the independent grade. Equivalent shell commands can go uncounted.

Commands run in disposable offline containers with no host mounts. Only
existing fixture files synchronize across commands. The shell worker caps
output at 6,000 characters and Docker calls at 12 seconds. No Git history
or third-party test runner is provided. The [independent grader](kestrel_evals/repositories.py)
rejects changed tests, documentation and unexpected workspace files, then
checks regressions, public examples and hidden cases. A pass requires all three.

The default `repo` suite has three tasks. `extended` adds twelve. Save the
two `holdout` tasks for a frozen policy. `smoke` uses a restricted interpreter
and five arithmetic tasks with structured tools only. It needs no Docker.

## Earlier results

- [Initial round](results/production-16k.json) and [recovery round](results/recovery-16k.json).
  The solo coder improved from 3/15 to 9/15. Unchanged attempts dropped from
  seven to two and regressions from two to zero. Several runtime changes and
  richer public test diagnostics landed together. Neither round had an Explorer.
- [Edit-required pilot](results/require-edit-16k.json). Two of three selected
  no-edit failures passed on retry. [Suffix retest](results/suffix-precheck.json).
  Rejecting identical edits cut approval requests from six to three, but the fix failed.
- Historical [shell comparison](results/m12-heredoc.json) and
  [routing retest](results/m12-routing.json) used different tools and prompts.
