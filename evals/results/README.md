# M6 local coding experiment

**Question.** Can Kestrel turn an announced fix into a verified edit without giving the model more turns?

We used local Ollama Qwen3 8B, digest `500a1f067a9f7826`, a 16,384-token window,
temperature zero, thinking off, ten turns and 120 seconds per attempt. Each
approach started with a fresh copy of each of three synthetic repositories.
Docker isolated the commands and grader. The independent grade includes
regressions and hidden examples. There was no cloud or larger model fallback.

[Follow-up experiment on edit reliability and repeated reads](edit-reliability.md)

## Paired results

| Approach | Baseline solves | First pass | Final solves | Baseline → final tokens | Final time |
|---|---:|---:|---:|---:|---:|
| Plain Bash | 0/3 | 0/3 | 0/3 | 3,847 → 3,847 | 37.7 s |
| Kestrel+tools | 1/3 | 2/3 | 2/3 | 24,678 → 28,916 | 79.3 s |
| Kestrel+Bash | 0/3 | 1/3 | 1/3 | 9,882 → 31,658 | 98.4 s |

The structured approach gained routing and retained cache. Its total tokens
per solve fell from 24,678 to 14,458. Kestrel+Bash gained cache and spent
over three times its baseline tokens. Neither approach solved archive.
The late reminder changed one edit without gaining a solve.

## Reproduce the comparison

From the repository root, read the saved reports offline.

```sh
uv run kestrel eval --report evals/results/m6.json --compare evals/results/baseline.json
uv run kestrel eval --report evals/results/m6.json --compare evals/results/first-pass.json
```

For a fresh run, follow [the setup](../../docs/EVALUATION.md) and run
`uv run kestrel eval --compare evals/results/baseline.json`.

The [baseline](baseline.json) predates M6. It contains an extra retired
variant, excluded from every comparison. The [first pass](first-pass.json)
adds revision tracking, check-specific feedback and bounded completion
reminders. The [final run](m6.json) adds a reminder when three turns remain
without an observed edit and no more specific recovery hint applies.
Each report records a source hash because these runs used an uncommitted
checkout. Trace IDs refer to local event logs. The reports contain metrics,
not transcripts.

## Reading the traces

- **Routing.** Kestrel+tools initially diagnosed the missing normalization and
  finished without an edit. M6 caught that at turn five. The next two turns
  edited `teams.py` and ran tests. Kestrel+Bash overwrote the whole module,
  dropping the `QUEUES` constant. It introduced a regression despite making
  a real change.
- **Cache.** A shared mutable default leaked filters across calls. The first M6
  Bash run inspected the helper, received a no-change reminder and wrote a
  new dictionary per call. A check on revision one passed, then the grader
  independently confirmed the fix.
- **Archive.** Kestrel+tools spent six turns on discovery, tested, reread a
  file and edited only one of the two affected functions. The second public
  example still failed. The first M6 Bash run used successful `echo` commands
  to narrate its plan without modifying files. The final run received the
  three-turn reminder, then edited the signature at turn eight. It set
  `include_archived=True` instead of the required `False`, left filtering
  unchanged and ran out of turns. More activity did not improve the grade.

## Limits

One attempt per configuration on three development tasks cannot establish
general performance. We used these same tasks to adjust the policy. Reserve
the two holdout tasks for an independent check. Timing includes local
inference and grading, and varies between runs. Different prompts and tool
interfaces confound comparisons between approaches. Within each approach
the starting prompt hashes match across the three runs.
