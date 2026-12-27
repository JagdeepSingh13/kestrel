# How well does Kestrel fix code?

Each approach gets a fresh copy of the same small Python project and an issue.
It has 10 model turns and 120 seconds to fix it. A separate grader checks the
example, existing behavior and hidden cases. All checks must pass.

## M12 · 15 tasks with Qwen3 8B

The [multiline patch run](results/runs/m12-heredoc.json) scored 0/15 for
Plain Bash, 6/15 for Kestrel+tools and 0/15 for Kestrel+Bash. The coder
never invoked the patch function. The current single-line form is a
subsequent change. The [routing retest](results/runs/m12-routing.json)
passed with one patch call. The other 14 tasks remain untested with this change.

```sh
uv run kestrel eval --suite extended --variant coder --task routing
```

## M7–M11 · Qwen3 8B

| Task | Plain Bash | Kestrel+tools | Kestrel+Bash |
| --- | --- | --- | --- |
| Routing · match mixed-case team names with extra spaces | Fail | Pass | Fail |
| Cache · prevent filters leaking between customers | Fail | Pass | Pass |
| Archive · hide archived documents across two functions | Fail | Fail | Fail |
| Solved | 0/3 | 2/3 | 1/3 |

Plain Bash uses a minimal loop. Kestrel+tools uses dedicated file and test
operations. Kestrel+Bash uses the Kestrel loop with a shell as its only tool.
These three development tasks are too few to estimate general performance.

### What changed

The [first pass](results/runs/m11-first.json) ran all three approaches.
Kestrel+Bash solved 0/3 with an always-on example. A [shorter prompt](results/runs/m11-short.json)
also solved 0/3. The [final Bash run](results/runs/m11.json) restored the
original opening prompt and moved the example to recovery feedback. It solved
cache using 26,357 tokens across all tasks, down from 30,604 in the first pass.
Elapsed time rose from 68.4 to 88.4 seconds. Only Bash coding was rerun.

The guard stopped a routing overwrite and an archive narration command.
Both repairs then failed on nested quoting. The historical edit-reliability
run also solved 1/3 with Bash. Its suite hash differs, so use the first
M11 pass for strict comparisons. These are development iterations.

## Follow one task

1. Open [repos.yaml](kestrel_evals/tasks/repos.yaml) and read the first task, routing.
   The prompt describes the bug. The files contain the starting code.
2. Look at the public example. The tag " Sales " should go to the leads queue.
   Regression cases keep unknown teams in general. Hidden cases try other inputs.
3. Read [what went wrong](results/edit-reliability.md#what-happened-on-routing)
   when the model fixed the lookup but deleted the queue table.

## Try it

From the project root, compare the saved runs without starting a model.

```sh
uv run kestrel eval --report evals/results/runs/m11.json --compare evals/results/runs/m11-first.json
```

For a fresh attempt, follow the [local setup](../docs/EVALUATION.md) and run
`uv run kestrel eval --task routing`.

## Larger evaluation

Use `uv run kestrel eval --suite extended --list` to browse 15 development
tasks. Running without `--list` starts 45 attempts. The two reserved tasks
remain separate. See [model comparisons](../docs/EVALUATION.md#extended-suite-and-model-comparisons).

## Where things live

- [Tasks](kestrel_evals/tasks/) contains the project issues and a separate smoke suite for short arithmetic functions.
- [Runner](kestrel_evals/runner.py) gives each approach a turn. [Repositories](kestrel_evals/repositories.py) builds and grades each project.
- [Workers](kestrel_evals/workers/) contains the scripts that run inside Docker.
- [M6](results/m6.md) and [edit reliability](results/edit-reliability.md) explain the experiments. [Runs](results/runs/) holds their original JSON reports.

[Diagnostic: empty tool calls, text vs native Bash, and loop components](results/bash-diagnostic.md)
