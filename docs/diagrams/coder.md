# The shell-only coder

The coder has one tool: `run_shell`. The model reads code, edits files, runs tests
and inspects diffs using Bash. It uses the same core loop as other agents.

![The shell-only coder](img/coder.svg)

## How a fix runs

1. Run `kestrel code` in the project. Bash must be on PATH.
2. Describe the task. The model requests a command; the terminal shows it for approval.
3. Bash starts in the project folder. Each call has a fresh environment and directory.
4. The model reads the exit code and capped output, then requests its next command.
5. It verifies the edit and reports the observed test results. A final answer or a
   hard budget stops the loop. Denying a command is not a failure to work around.

## Before and after

Previously the coder chose among eleven tools, including repository outlines,
structured editing, a test runner, and git wrappers. Now the same work uses commands:

```text
run_shell(command="python3 -m unittest discover -s tests")

<untrusted source="run_shell:python3 -m unittest discover -s tests">
ERROR: exit code 1
... assertion failure ...
</untrusted>

After an edit, the same test command returns exit code 0 and the observed output.
```

The core does not treat exit zero as proof that tests passed. Each result is logged;
old logs retain their recorded test-status display. Shell access is not an OS sandbox.
Every command requires approval by default; timeout and cancellation kill the process
group, and excess output is cut. Failed commands remain untrusted tool results.

## Code walkthrough

- `agents/builtin/coder.yaml` supplies the workflow and selects only `run_shell`.
- `tools/process.py` starts Bash without startup files, enables pipeline failure
  reporting, removes secret-named environment variables, and manages process limits.
- `core/loop.py` handles the model, permissions, tool result, context and budgets.
  It has no coding-specific test-status or countdown branches.
- `runtime.py` wires tools to the workspace. A configured `test_command` is a prompt hint.

Custom agents must replace retired `repo_map`, `run_tests`, `git_status` and `git_diff`
tool names and instructions with shell commands. The general agent keeps file and PDF
tools. The evaluation-local grader remains separate from production tools.
