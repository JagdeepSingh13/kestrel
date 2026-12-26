"""One isolated Bash action with bounded workspace synchronization."""

import json
from pathlib import Path

from pydantic import RootModel, ValidationError

from kestrel.tools.registry import OutsideError, Tool, tool

from . import sandbox
from .repositories import Repo

IMAGE = "python@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2"
CHECK = "python -c 'import test_project as t; t.test_existing(); t.test_issue()'"


class Reply(RootModel[tuple[int, str, dict[str, str]]]):
    pass


def shell_tool(task: Repo, root: Path) -> Tool:
    """Expose Bash without binding the host directory into the container."""
    names = task.workspace()

    @tool(timeout=20)
    async def bash(command: str) -> str:
        """Run Bash in the project. Existing project files persist between commands."""
        sources = {name: (root / name).read_text("utf8") for name in names}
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
        if status:
            raise OutsideError(f"Exit {status}: {observation}")
        return observation or "Exit 0"

    return bash
