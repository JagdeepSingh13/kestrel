# Local coding benchmark

The default repository benchmark compares two agents on the same issues.

| Agent | Tools | Completion |
|---|---|---|
| `production` | Read, search, edit, write, Bash | Shipped coding policy. Can finish with an explanation. |
| `kestrel` | Read, search, edit, list, public tests | Requires an edit and a check on the latest revision. |

Production loads the [built-in coder](../src/kestrel/agents/builtin/coder.yaml)
directly, ignoring user overrides. It uses the same prompt, tool schemas and
runtime. Both variants use 10 steps, 120 seconds, temperature zero and thinking
off. Ordinary interactive coding defaults to 20 steps and temperature 0.2.
The benchmark measures the agent under a fixed budget. It skips terminal
interaction and simulates approval of each production edit or command.

## Production results at 16K

The [recovery run](results/recovery-16k.json) reran only the production
agent on the same 15 issues. Compare it to the [original paired run](results/production-16k.json).

```sh
uv run kestrel eval --report evals/results/recovery-16k.json --compare evals/results/production-16k.json
```

| Metric | Baseline | Recovery |
|---|---:|---:|
| Independently graded passes | 3/15 | 9/15 |
| No change | 7 | 2 |
| Regression verdicts | 2 | 0 |
| Tokens per solve | 47,648 | 19,390 |
| Total tokens | 142,945 | 174,506 |
| Total seconds | 428.2 | 454.7 |
| Simulated approvals | 44 | 51 |

Gained cache, chunks, csv, labels, paging, ranking and routing. Lost defaults.
All 15 attempts completed. Four of the seven tasks receiving a no-change
reminder ultimately passed. This observation cannot isolate the reminder's effect.

- Seven fixes passed both the project check and independent grade.
- Intervals and tax passed project checks but failed hidden cases.
- Chunks and ranking passed independent grading without a confirmed check
  on the last edit. Chunks stopped after empty replies. Ranking ran out of steps.
- Defaults and unique never changed files. Suffix and stock failed public cases.

The model digest, 16K window, temperature, budgets, issue definitions, grader
and images matched. The coder prompt, completion policy, failure feedback and
edit handling changed together. The runner now identifies the fixture's
exact public command during the run. The public test file prints the actual
and expected values for each failing equality. The same inputs are evaluated
once each. Hidden cases remain separate.

This is a single development round. It measures the combined changes, including
the more informative public test fixture. The issue set informed development.
Do not extrapolate to arbitrary repositories or the interactive 20-step limit.

The [suffix retest](results/suffix-precheck.json) used the final checkout
after refinements to intent matching, pytest feedback and pre-approval checks.
Rejecting identical replacements before approval reduced simulated approvals
from six to three. The model still repeated the request and failed the task.
This single retest is excluded from the 15-task totals.

## Original paired baseline

[Complete round](results/production-16k.json) · Ollama 0.40.16 · Apple M5,
16 GB · model digest `500a1f067a9f7826` · 16,384 tokens · 15 synthetic
Python issues per agent. All 30 attempts completed. A partial reverse-order
repeat and setup pilots are excluded. One round gives a development baseline.

| Agent | Passed | Regressions | Unchanged | Median | p90 | Total tokens | Tokens/solve |
|---|---:|---:|---:|---:|---:|---:|---:|
| Structured | 6/15 | 4 | 4 | 24.5s | 37.5s | 114,071 | 19,012 |
| Production | 3/15 | 2 | 7 | 25.9s | 48.4s | 142,945 | 47,648 |

Both solved duration. Production alone solved archive and defaults. Structured
alone solved routing, cache, paging, tax and unique. Production needed 44
simulated approvals. No attempts timed out. The tools, instructions and
completion policies differ, so this comparison cannot isolate a single cause.

- **Plans without edits** ended routing, paging, unique, intervals and csv.
  Ranking asked for clarification. Cache repeated a mismatched edit.
- **Public checks missed a bug** on suffix. The code used `name[:-len(suffix)]`,
  which returns an empty string for an empty suffix. Four production attempts
  finished with a passing exact public check. Three passed independent grading.
- **Other misses** were regressions on tax and labels, a public failure on
  chunks and a test edit on stock. Archive recovered from failing checks
  by editing both affected modules.

```sh
uv run python scripts/score_coder.py evals/results/production-16k.json
uv run kestrel eval --report evals/results/production-16k.json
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
uv run kestrel eval --task routing --variant production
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
matching rounds with distinct traces. Timeouts count as failures. Cost includes
failures. Elapsed time includes grading. The p90 uses nearest rank.

## What the grader sees

The [runner](kestrel_evals/runner.py) creates a fresh copy of each
[fixture](kestrel_evals/tasks/). The task and README identify the available
public test command. The structured agent gets direct diagnostics from
`run_tests`. Production runs Python via Bash and sees the traceback.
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

## Earlier edit-required pilot

The [combined pilot report](results/require-edit-16k.json) contains three
separate reruns of selected plan-only failures. The first prompt hashes
matched the baseline on all three. Each received one no-change reminder
and edited a file. Routing and unique passed. Paging kept the wrong start
index and failed its public check twice. The result changed from **0/3 to
2/3**, costing 20,035 additional tokens and 84.4 additional seconds across
these attempts. This selected subset cannot estimate overall improvement.

Run a single production attempt with the existing edit requirement enabled.
The flag forces an edit in evaluations. The current coder also infers
direct repair requests without this flag and permits clarification.

```sh
uv run kestrel eval --suite extended --variant production --require-edit --task routing
uv run kestrel eval --report evals/results/require-edit-16k.json --compare evals/results/production-16k.json
```

## Historical comparisons

[Saved extended run](results/m12-heredoc.json) · Qwen3 8B on Ollama ·
15 synthetic Python issues · one attempt per issue per approach.
Each attempt had 10 steps, 120 seconds, a 16,384-token context window,
temperature zero and thinking off. A separate grader required public examples,
regression checks and hidden cases to pass.

| Approach (report ID) | Passed | Total time | Model calls | Total tokens | Tokens per solve |
|---|---:|---:|---:|---:|---:|
| Plain Bash (`bash`) | 0/15 | 202.4 s | 50 | 22,481 | undefined |
| Structured tools (`kestrel`) | 6/15 | 291.1 s | 106 | 113,148 | 18,858 |
| Kestrel with Bash (`coder`) | 0/15 | 376.2 s | 100 | 97,500 | undefined |

**Structured tools solved routing, cache, paging, unique, csv and duration.**
The total includes failed attempts. Of seven tasks with a failed public check,
only csv eventually passed. Reproducing a bug also counts as a failed check.

The structured agent can list, search, read, edit and run public tests.
Plain Bash uses a minimal loop and can make multiple calls per reply.
Kestrel with Bash gets only an isolated shell and a patch helper. It made
zero patch calls with the multiline format. The [single-line retest](results/m12-routing.json)
passed routing in 34.4 seconds with one patch call. The other 14 tasks were
not rerun in that report.

Prompts and tool interfaces differ. These development runs cannot isolate the
effect of any single change or estimate performance of the interactive
[five-tool coder](../src/kestrel/agents/builtin/coder.yaml). Both reports
record source hashes from modified checkouts. Trace IDs refer to local logs.

## Earlier experiments

Each cell gives passes out of three followed by total tokens in parentheses. Blank entries were
not run. These were successive tuning passes on development tasks.
The suite hash changed between the edit experiments and the Bash prompts.

| Experiment | Plain Bash | Structured | Kestrel with Bash |
|---|---:|---:|---:|
| Baseline | 0 (3,847) | 1 (24,678) | 0 (9,882) |
| Progress tracking | 0 (3,847) | 2 (28,916) | 1 (31,474) |
| Late reminder | 0 (3,847) | 2 (28,916) | 1 (31,658) |
| Edit warnings | 0 (3,847) | 2 (28,976) | 1 (31,625) |
| Revised edit tracking | 0 (3,847) | 2 (28,976) | 1 (31,669) |
| Bash example in prompt | 0 (3,847) | 2 (28,976) | 0 (30,604) |
| Shorter prompt | | | 0 (28,904) |
| Example on retry | | | 1 (26,357) |

The retired hybrid baseline solved 0/3 with 6,743 tokens. Revised edit tracking
reduced direct read executions from 20 to 17 versus the late reminder but
used 71 more tokens overall. A separate five-task, one-turn Bash diagnostic
scored 2/5 for both native calls (1,498 tokens) and fenced text (972 tokens).
Earlier reports and experiment notes remain in Git at `57694eb`.
