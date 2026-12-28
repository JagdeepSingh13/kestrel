# Coding benchmarks

Kestrel compares a solo Coder (`production`) with an Explorer, Coder and
Reviewer (`team`). Each pair starts from identical files in separate temporary
workspaces. The first configuration alternates by issue.

## Results

Both rounds used local Qwen3 8B on Ollama, model digest `500a1f067a9f7826`,
with a 16,384-token context. Each issue ran once per configuration.

| Round | Solo passes | Team passes | Solo time | Team time |
|---|---:|---:|---:|---:|
| [15 development issues](results/team-16k.json) | 9/15 | 8/15 | 519.7 s | 910.5 s |
| [5 selected issues after structured handoffs](results/handoff-16k.json) | 2/5 | 3/5 | 122.9 s | 207.4 s |

The five issues are a subset of the original 15. Both configurations had
previously solved two of those five. The rounds used different versions
of the team workflow. Do not pool them or infer a general win from one round.

### Full comparison

| Outcome | Solo | Team |
|---|---:|---:|
| Changed files | 13/15 | 15/15 |
| Regressions | 0 | 2 |
| Recognized final check after an edit | 11/13 | 12/15 |
| Passed both final check and grade | 7/15 | 7/15 |
| Median time | 36.4 s | 58.4 s |
| Simulated approvals | 48 | 48 |

Only the team solved unique, defaults and suffix. Only solo solved paging,
CSV, chunks and labels. The team regressed labels and stock. Nine reviews
ran, eight read a file and four directly read the public tests. Both coders
passed public checks on intervals and tax while failing hidden cases.

### Five-issue handoff check

| Issue | Solo | Team | Observation |
|---|---|---|---|
| Unique | No edit | Pass | The team preserved order and case. |
| Intervals | Hidden failure | Hidden failure | Both missed empty intervals. |
| Duration | Pass | Pass | The reviewer incorrectly predicted missing zero padding. |
| Tax | Hidden failure | Modified tests | The team's implementation passed separately with original tests restored. The official failure stands. |
| Labels | Pass | Pass | The team coder reached its step limit after checking the patch. Review was skipped. |

The Explorer produced checklist items on every task, but named only one
function on each two-function issue. Four reviews completed. One claim passed
the original citation checks and was false. Replaying the responses with native
JSON value support admitted a second false claim. A matching source line
does not verify a predicted output. Neither review changed the files graded.

## Inspect saved results offline

From the checkout after `uv sync --locked`, run

```sh
uv run kestrel eval --report evals/results/handoff-16k.json
uv run python -m kestrel_evals.scorecard evals/results/team-16k.json
```

The [scorecard](kestrel_evals/scorecard.py) accepts complete matched rounds with
distinct trace IDs. Compare reports from the same suite using
`kestrel eval --report NEW.json --compare OLD.json`. The full report's
`tools_by_variant` describes its active tools. Its `agent_tools` field reflects
older defaults. Trace IDs refer to local logs. Find retired pilots in the
[Git archive](https://github.com/JagdeepSingh13/kestrel/tree/3b551eb67985a217c52bc6bd6f84894504af258e/evals/results).

## Run a comparison

Start Docker and Ollama with Qwen3 8B installed. For the recorded context
size, start Ollama with `OLLAMA_CONTEXT_LENGTH=16384 ollama serve` in a separate
terminal. Check the loaded model with `ollama ps`. Pull both pinned images once.

```sh
docker pull python@sha256:3ed2b2d6f92e4b4fce1ae0ea0e6759f05799626387ec288962e947565ab7d3dc
docker pull python@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2
uv run kestrel eval --suite extended --list
uv run kestrel eval --suite handoff
uv run kestrel eval --suite extended
```

The default `repo` suite runs three issues. Use `--task routing` for one
pair or `--reverse` to swap the opening order. Reserve `holdout` for a frozen
policy. The separate `smoke` suite uses five arithmetic tasks and a restricted
interpreter without Docker.

## How grading works

The [runner](kestrel_evals/runner.py) loads the shipped coder, simulates
approvals and gives it 10 steps and 120 seconds at temperature zero with
thinking off. Interactive coding defaults to 20 steps and temperature 0.2.
The team has two extra read-only budgets of 60 seconds each. Exploration
gets five steps. Review gets eight after a normal coder finish.

Shell commands run in offline containers with no host mounts. Only existing
fixture files synchronize between commands. The [grader](kestrel_evals/repositories.py)
rejects changed tests, documentation and unexpected files before checking
regressions, public examples and hidden cases. All three must pass. Timeouts
count as failures. Time includes grading and all roles. Raw trial model
counters cover the coder. Equivalent test commands can go unrecognized.
