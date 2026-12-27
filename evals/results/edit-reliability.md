# Edit reliability and repeated reads

**Question.** Can Kestrel identify destructive edits and avoid repeating file
reads while keeping the same model, prompts and turn limits as [M6](m6.md)?

The [implementation walkthrough](../../docs/HARNESS.md#edit-reliability-and-context-efficiency)
explains how the read cache, line diffs and prompt compaction interact.

## Reproduce

```sh
uv run kestrel eval --report evals/results/runs/edits.json --compare evals/results/runs/m6.json
uv run pytest -qs tests/core/test_core_context.py -k duplicate
```

For a fresh run, follow the [local setup](../../docs/EVALUATION.md) and run
`uv run kestrel eval --compare evals/results/runs/m6.json`.

## What happened on routing

In M6, a whole-file write deleted the lookup table. In the [first pass](runs/edits-first.json),
the diff correctly flagged that edit. The model attempted to repair the file
by writing only the table. This erased the function. Invalidating the cached
read had also erased the diff base, so the second loss went undetected.

The [revised loop](runs/edits.json) retains the new diff base separately from
the right to reuse an old result. It caught both overwrites on turns seven
and eight. Qwen repeated the second write and the final test failed to import
the function. Neither pass automatically reverted the file. A warning gives
the model evidence but cannot guarantee a correct repair.

## Measuring prompt compaction

The deterministic test above simulates three reads of the same 100-line
file. Kestrel's character-based estimate falls from 1,722 to 630 tokens
for the next prompt. This measures one prompt with repeated content.
The live trial totals below include all model inputs and outputs.

## Evaluation design

We ran two sets of nine attempts with local Qwen3 8B. The first exposed the
consecutive-write issue. The second tests the revised code. Each uses
the three M6 development tasks and the same independent grader. We did
not use the holdout. The first and second runs are development iterations,
not independent replications. Wall time varies with machine load.

## Results against M6

| Approach | Solved, M6 → revised | Tokens, M6 → revised | Read executions, M6 → revised | Final time |
|---|---:|---:|---:|---:|
| Plain Bash | 0 → 0 | 3,847 → 3,847 | 0 → 0 | 49.9 s |
| Kestrel+tools | 2 → 2 | 28,916 → 28,976 | 8 → 7 | 89.8 s |
| Kestrel+Bash | 1 → 1 | 31,658 → 31,669 | 12 → 10 | 118.2 s |

The model digest, context window, limits, temperature, thinking mode, grader
and shell images, task suite hash, tool lists and all nine first prompt
hashes matched M6. The final source hash matched the checkout at evaluation.

The local traces show 20 direct file reads in M6 and 19 requests in the
revised version. Counting only `read_file` and simple single-file `cat`
commands, two requests were served from cache, leaving 17 tool executions.
This excludes metadata checks, diff inspection and reads inside other commands.
The extra drop of one request came from a different routing trajectory.

Both cache hits occurred on archive. Kestrel+tools requested `api.py` again on
its last turn, saving a read with no follow-up prompt. Kestrel+Bash reused
`catalog.py` on turn six. Four later prompts compacted the earlier copy.
The read after the turn-eight edit fetched fresh content. Qwen changed the
signatures without implementing filtering. Neither approach solved archive.

All nine attempts retained their prior pass/fail status. Total model usage
rose by 71 tokens across the suite. Fewer file reads did not yield a net
token saving. Even the unchanged Plain Bash control ran more slowly, so a
single elapsed-time comparison cannot isolate the cost of these changes.
