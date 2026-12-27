# Coding evaluations

### Compare Bash and structured editing

Run `uv run kestrel eval --list` to see the three development issues. The default
benchmark runs the same local Ollama model on each issue in three fresh workspaces.

| Approach | Report ID | Actions |
|---|---|---|
| Plain Bash | `bash` | A short system prompt and a plain tool loop with Bash |
| Kestrel+tools | `kestrel` | Kestrel with listing, search, read, edit and public tests |
| Kestrel+Bash | `coder` | Bash-only benchmark prompt and isolated run_shell |

These are benchmark configurations. The interactive five-tool coder combines
file editing and shell access. Its performance cannot be inferred directly
from either benchmark variant. The evaluator never exposes host Bash.

Install Qwen3 8B in Ollama and start Docker. Pull both pinned Python images once.

```sh
docker pull python@sha256:3ed2b2d6f92e4b4fce1ae0ea0e6759f05799626387ec288962e947565ab7d3dc
docker pull python@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2
uv run kestrel eval --task routing
uv run kestrel eval --model qwen3:8b
```

Every attempt gets 10 model turns and 120 seconds. Temperature is zero and
thinking is off. Plain Bash can execute several calls per reply. Kestrel
executes one. The prompts also differ. Compare a variant against its previous
run to study a harness change. Comparing approaches measures their combined
design choices.

Each Bash action gets a fresh offline container without host mounts. Only
existing fixture files persist. The independent grader checks existing
behavior, public examples and hidden cases in a separate container. Changes
to tests or documentation fail grading. A model answer and a successful
command are insufficient evidence that an issue is solved.

### Review results offline

```sh
uv run kestrel eval --report new.json
uv run kestrel eval --report new.json --compare old.json
uv run kestrel trace RUN_ID
```

Use the JSON paths printed after each run. Historical reports retain their
original IDs. Only shared, completed task and variant pairs count toward
gains and losses. Timeouts count as failures. Check the model digest,
limits, source hash and per-trial traces when investigating a difference.

The three small synthetic issues are development examples. Reserve
`--suite holdout` for a final check on two additional issues. For a quick
Docker-free check, `--suite smoke` runs Kestrel+tools on five integer
functions graded by a restricted interpreter. It cannot evaluate Bash.

### Extended suite and model comparisons

The extended suite runs the same three development issues plus twelve more.
It covers boundaries, parsing, ordering, defaults and multi-file API changes.
At three approaches per task this is 45 attempts per model.

```sh
uv run kestrel eval --suite extended --list
uv run kestrel eval --suite extended --model qwen3:8b
uv run kestrel eval --report second.json --compare first.json --across-models
```

For the last command, use reports from two installed local models with the
same context window, backend, source, tasks, images and limits. Without
`--across-models`, comparisons require the same model and permit harness changes.
Use `uv run pytest -m live tests/evaluation/test_repo_evals.py -k extended_grader`
to check each new fixture against its original code and a reference fix in Docker.
