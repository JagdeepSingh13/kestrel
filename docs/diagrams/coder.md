# How the coder fixes a bug

The [coder configuration](../../src/kestrel/agents/builtin/coder.yaml) selects
five tools. The [runtime](../../src/kestrel/runtime.py) builds the registry
and applies permission settings. The [loop](../../src/kestrel/core/loop.py)
receives that registry, so it works with different agents.

## Follow a failing calculator test

Run the [offline example](../../tests/integration/test_runtime.py) in a checkout.

```sh
uv run pytest -qs tests/integration/test_runtime.py -k repairs_and_verifies
```

The model replies are scripted. The file operations and tests are real.

| Turn | Action | What Kestrel learns |
| --- | --- | --- |
| 1 | `run_shell` runs the unit tests | The mean is wrong |
| 2 | `search_files` looks for `def mean` | The implementation lives in `calc/stats.py` |
| 3 | `read_file` reads that file | The divisor is `count(values) - 1` |
| 4 | `edit_file` replaces the divisor | The project changed and needs verification |
| 5 | `run_shell` repeats the tests | The test process reports success |
| 6 | The model replies | The trace records the outcome |

For new files the coder can request `write_file`. The default coder asks
before changes and shell commands. Structured edits require a current read
and a unique match. Bash commands start in the project folder and can reach
outside it. Review them before approving.

The [progress policy](../../src/kestrel/reliability/progress.py) tracks edits
and recognized checks. A premature answer can trigger a bounded retry.
The watchdog handles repeated failures and hard limits cap the run.
