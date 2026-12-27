# Coding evaluations

### Compare a local model on five coding tasks

Run `kestrel eval` for Qwen3 8B or `kestrel eval --model NAME` for another installed
Ollama model with native tool support. The command runs 15 attempts sequentially.
It starts Ollama if needed and shuts down only the server it started.

[![How paired evaluations work](diagrams/img/evaluation.svg)](diagrams/evaluation.md)

Every attempt gets a clean temporary folder. The raw model sees the full source.
Each task names its only file. Both agents get file reading, editing and public checks, with
10 model turns and a 120-second deadline each. Kestrel adds a guided prompt and
its normal recovery and context handling. Thinking is off and temperature is zero.
A restricted interpreter checks integer functions without running arbitrary Python.
Unsupported syntax fails grading. No shell, cloud fallback or access to your project.

The JSON report under the Kestrel data directory records individual outcomes,
timings, call counts, reported token usage, trace IDs and source and prompt hashes.
Use `kestrel eval --task billing` to run just one comparison. Run `kestrel trace ID`
to inspect an attempt. The public check status and independent grade can differ
because the grader also checks hidden examples.
Each task moves the score by 20 percentage points. Use this as a smoke test for
small fixes. It cannot establish general coding performance or reliable speed ratios.

### Try a small repository

Run `kestrel eval --suite repo --list` to see three practice issues without
starting a model. The agents must find the relevant code. Each project has
three Python modules, public tests and a short README. Only the basic loop
and Kestrel run here. The raw baseline can only return one file.

Start Docker Desktop or Docker Engine. Pull the pinned Python 3.12 Alpine image once.

```sh
docker pull python@sha256:3ed2b2d6f92e4b4fce1ae0ea0e6759f05799626387ec288962e947565ab7d3dc
kestrel eval --suite repo --task routing
kestrel eval --suite repo
```

Each check runs in a disposable container with no network or host mounts.
The evaluator sends module contents and inputs, then compares returned values
locally. It rejects edits to tests or documentation. No automatic downloads.
Keep `kestrel eval --suite holdout` for a final check on two reserved projects.
All ten tasks are small synthetic examples. Holdouts are shipped locally and
stay useful only if you avoid tuning on them.

### Review results offline

```sh
kestrel eval --report new.json
kestrel eval --report new.json --compare old.json
```

Use the JSON paths printed after a run. Look for unchanged files, broken existing
behavior, failed public or hidden cases, and attempts that recovered after a
failed check. Compare matching models and suites. Only shared, completed tasks
count toward gains and losses. Timeouts are failures. A trace ID lets you see
which actions led to a result with `kestrel trace ID`.

### Compare Bash and structured editing

Run `kestrel eval --suite repo --shell-comparison` to try Bash alone, Bash with
`edit_file`, and the Kestrel coder on the same three issues. Docker needs the
grading image above and this Bash-capable Python image, pulled once:

```sh
docker pull python@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2
```

Each Bash call gets a fresh, offline container. Changes to existing fixture
files persist between calls. Extra files and shell state last for one call.
The two experimental agents use the same native tool loop and public test command.
The independent grader checks all three agents' final files.
