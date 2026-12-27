# How well does Kestrel fix code?

Each approach gets a fresh copy of the same small Python project and an issue.
It has 10 model turns and 120 seconds to fix it. A separate grader checks the
example, existing behavior and hidden cases. All checks must pass.

## Latest local run · Qwen3 8B

| Task | Plain Bash | Kestrel+tools | Kestrel+Bash |
| --- | --- | --- | --- |
| Routing · match mixed-case team names with extra spaces | Fail | Pass | Fail |
| Cache · prevent filters leaking between customers | Fail | Pass | Pass |
| Archive · hide archived documents across two functions | Fail | Fail | Fail |
| Solved | 0/3 | 2/3 | 1/3 |

Plain Bash uses a minimal loop. Kestrel+tools uses dedicated file and test
operations. Kestrel+Bash uses the Kestrel loop with a shell as its only tool.
These three development tasks are too few to estimate general performance.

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
uv run kestrel eval --report evals/results/runs/edits.json --compare evals/results/runs/m6.json
```

For a fresh attempt, follow the [local setup](../docs/EVALUATION.md) and run
`uv run kestrel eval --task routing`.

## Where things live

- [Tasks](kestrel_evals/tasks/) contains the project issues and a separate smoke suite for short arithmetic functions.
- [Runner](kestrel_evals/runner.py) gives each approach a turn. [Repositories](kestrel_evals/repositories.py) builds and grades each project.
- [Workers](kestrel_evals/workers/) contains the scripts that run inside Docker.
- [M6](results/m6.md) and [edit reliability](results/edit-reliability.md) explain the experiments. [Runs](results/runs/) holds their original JSON reports.
