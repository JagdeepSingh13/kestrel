"""Offline tests for the Bash-only comparison helper."""

import asyncio
import shlex
import sys
from pathlib import Path

import pytest

from kestrel_evals.shell_eval import with_patch
from tests.tools.test_tools_process import call


async def patch_command(root: Path, command: str) -> str:
    return await call(root, "run_shell", {"command": with_patch(command, sys.executable)})


async def test_shell_patch_preserves_quotes_mode_and_newlines(tmp_path: Path) -> None:
    path = tmp_path / "calc.py"
    path.write_bytes(b"VALUE = 4\r\ndef answer():\r\n    return 'no'")
    path.chmod(0o750)
    cmd = shlex.join(["apply_patch", "calc.py", "'no'", """ "it's $HOME" """.strip()])
    assert "Patched calc.py" in await patch_command(tmp_path, cmd)
    assert path.read_bytes() == b'VALUE = 4\r\ndef answer():\r\n    return "it\'s $HOME"'
    assert path.stat().st_mode & 0o777 == 0o750


@pytest.mark.parametrize(
    ("old", "new", "diagnostic"),
    [
        ("missing", "pass", "No exact match"),
        ("x = 1", "x = 2", "Multiple matches"),
        ("x = 1\nx = 1", "x = 2", "Multiple matches"),
        ("y = 0", "y = (", "Patch rejected"),
        ("", "y = 5", "Supply nonempty"),
        ("y = 0", "y = 0", "Supply nonempty"),
        ("x = 1\nx = 1\nx = 1\ny = 0", "", "Refusing to empty"),
    ],
)
async def test_patch_rejection_preserves_original(
    tmp_path: Path, old: str, new: str, diagnostic: str
) -> None:
    path = tmp_path / "a.py"
    original = "x = 1\nx = 1\nx = 1\ny = 0\n"
    path.write_text(original)
    command = shlex.join(["apply_patch", "a.py", old, new])
    result = await patch_command(tmp_path, command)
    assert result.startswith("ERROR:") and diagnostic in result
    assert path.read_text() == original
    assert await asyncio.to_thread(lambda: list(tmp_path.iterdir())) == [path]


async def test_patch_can_disambiguate_with_context(tmp_path: Path) -> None:
    path = tmp_path / "data.txt"
    path.write_text("a\nb\na\nc\n")
    command = shlex.join(["apply_patch", "data.txt", "a\nc", "d\ne\nc"])
    assert "Patched" in await patch_command(tmp_path, command)
    assert path.read_text() == "a\nb\nd\ne\nc\n"


async def test_patch_rejects_parent_and_symlink(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("keep")
    (project / "link.txt").symlink_to(outside)
    for name in ["../outside.txt", "link.txt"]:
        command = f"apply_patch {name} 'keep' 'lost'"
        assert "Patch rejected" in await patch_command(project, command)
    assert outside.read_text() == "keep"
