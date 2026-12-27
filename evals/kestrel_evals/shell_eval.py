"""One isolated Bash action with bounded workspace synchronization."""

import asyncio
import json
import shlex
from dataclasses import replace
from pathlib import Path

from pydantic import RootModel, ValidationError

from kestrel.safety.paths import Workspace
from kestrel.tools.process import run_shell
from kestrel.tools.registry import OutsideError, Tool, tool

from . import sandbox
from .repositories import Repo

IMAGE = "python@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2"
CHECK = "python -c 'import test_project as t; t.test_existing(); t.test_issue()'"


CODER_PROMPT = """\
Use run_shell for all repository work: inspect files, search, edit, run tests and review diffs.
Commands run in Bash from the workspace folder. Each call starts a fresh shell;
changes to directories and environment do not carry over. Use relative paths and quote paths.
Inspect the project instructions and relevant code before editing. Reproduce reported failures.
Use short, targeted commands and the project's existing tools. Keep output small.
For edits, run this single-line Bash command with your file and exact old and new text:
apply_patch calc.py 'a - b' 'a + b'
Only one exact occurrence is replaced. Shell-quote both arguments. No heredoc.
If a command fails, read the error and change the command instead of repeating it.
Apply the smallest correct change, preserving unrelated work and tests.
Run the relevant tests after editing; inspect failures and fix their cause.
Review the resulting diff. Report the changes and the actual test command and result.
A successful command does not by itself mean tests passed. Never claim unobserved success.
Stop if permission is denied. Ask the user in your final reply if you need clarification.
"""


def with_patch(command: str, python: str) -> str:
    """Provide the experimental patch command only for the Bash benchmark."""
    if "apply_patch" not in command:
        return command
    source = Path(__file__).with_name("_patch.py").read_text("utf8")
    runner = shlex.join([python, "-IS", "-c", source])
    return f'apply_patch() {{ {runner} "$@"; }}\n{command}'


class Reply(RootModel[tuple[int, str, dict[str, str]]]):
    pass


def shell_tool(task: Repo, root: Path, *, patches: bool = False, production: bool = False) -> Tool:
    """Expose Bash without binding the host directory into the container."""
    names = task.workspace()

    @tool(timeout=20)
    async def bash(command: str) -> str:
        """Run Bash in the project. Existing project files persist between commands."""
        return await execute(command)

    async def execute(command: str) -> str:
        sources = {name: (root / name).read_text("utf8") for name in names}
        if patches:
            command = with_patch(command, "/usr/local/bin/python3")
        output = await sandbox.run(
            json.dumps([sources, command]), worker_name="bash_worker.txt", image=IMAGE
        )
        try:
            status, observation, updates = Reply.model_validate_json(output).root
        except ValidationError as exc:
            raise OutsideError(
                "Command exceeded limits or failed to return project files."
            ) from exc
        if updates.keys() != names.keys() or any(len(s.encode()) > 16384 for s in updates.values()):
            raise OutsideError("Invalid project snapshot.")
        for name, text in updates.items():
            if text != sources[name]:
                (root / name).write_text(text, encoding="utf8")
        if production:
            observation = f"exit code {status}\n{observation}".rstrip()
            if status:
                raise OutsideError(observation)
            return observation
        if status:
            raise OutsideError(f"Exit {status}: {observation}")
        return observation or "Exit 0"

    if not production:
        return bash

    async def isolated(command: str, seconds: int) -> str:
        async with asyncio.timeout(seconds):
            return await execute("set -o pipefail\n" + command)

    return replace(run_shell, fn=isolated, wants_context=False)


class ProductionRepo(Repo):
    """Point the fixture at the available shell check without changing grading."""

    @property
    def instruction(self) -> str:
        return super().instruction.replace(
            "Use run_tests for public checks.", f"Run public checks with {CHECK}."
        )

    def workspace(self) -> dict[str, str]:
        workspace = super().workspace()
        workspace["README.md"] = f"Run public checks with {CHECK}\n"
        # Evaluate each expression once, including stateful calls such as cache.
        tests = workspace["test_project.py"]
        for case in [*self.regression, *self.public]:
            target = case.target
            expression = f"{target}({', '.join(map(repr, case.args))})"
            tests = tests.replace(
                f"    assert {case.example()}\n",
                f"    actual = {expression}\n"
                f"    expected = {case.expected!r}\n"
                f'    assert actual == expected, f"{target}: '
                'expected {expected!r}, got {actual!r}"\n',
            )
        workspace["test_project.py"] = tests
        return workspace


class ContainerWorkspace(Workspace):
    """Resolve absolute paths from container tracebacks inside the same fixture."""

    def resolve(self, path: str) -> Path:
        if path == "/work" or path.startswith("/work/"):
            path = "." + path[len("/work") :]
        return super().resolve(path)
