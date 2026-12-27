"""run_shell, python_exec and ask_user, run for real (tiny local processes, no network)."""

import asyncio
import os
import shlex
import sys
from pathlib import Path

import pytest

from kestrel.core.types import JSONObject, ToolCall
from kestrel.safety.paths import Workspace
from kestrel.tools.builtin import BUILTIN_TOOLS
from kestrel.tools.process import MAX_OUTPUT_BYTES, TEMP_FOLDER, safe_env
from kestrel.tools.registry import ToolContext, ToolRegistry


async def call(
    ws: Path, name: str, arguments: JSONObject, env: dict[str, str] | None = None
) -> str:
    async def answer(question: str) -> str:
        return f"you asked: {question}"

    context = ToolContext(workspace=Workspace(ws), env=env or dict(os.environ), ask=answer)
    registry = ToolRegistry(list(BUILTIN_TOOLS.values()), context)
    result = await registry.execute(ToolCall(id="c1", name=name, arguments=arguments))
    return result.content


def test_secret_looking_variables_are_removed() -> None:
    env = {"PATH": "/bin", "OPENAI_API_KEY": "x", "gh_token": "y", "DB_PASSWORD": "z"}
    assert safe_env(env) == {"PATH": "/bin"}


async def test_run_shell_runs_in_the_workspace(tmp_path: Path) -> None:
    assert await call(tmp_path, "run_shell", {"command": "echo hello"}) == "exit code 0\nhello"


async def test_python_exec_prints_runs_in_workspace_and_cleans_up(tmp_path: Path) -> None:
    expected = f"exit code 0\n{tmp_path.resolve()}"  # noqa: ASYNC240 (test setup)
    out = await call(tmp_path, "python_exec", {"code": "import os\nprint(os.getcwd())"})
    assert out == expected
    assert list((tmp_path / TEMP_FOLDER).iterdir()) == []  # the snippet file is deleted


async def test_commands_cannot_see_secrets(tmp_path: Path) -> None:
    env = {**os.environ, "MY_API_KEY": "s3cret", "PLAIN_VALUE": "ok"}
    code = "import os\nprint(os.environ.get('MY_API_KEY'), os.environ.get('PLAIN_VALUE'))"
    assert await call(tmp_path, "python_exec", {"code": code}, env) == "exit code 0\nNone ok"


async def test_exit_code_and_errors_are_reported(tmp_path: Path) -> None:
    out = await call(tmp_path, "python_exec", {"code": "raise SystemExit(3)"})
    assert out == "ERROR: exit code 3"
    out = await call(tmp_path, "python_exec", {"code": "1/0"})
    assert out.startswith("ERROR: exit code 1")
    assert "ZeroDivisionError" in out


async def test_time_limit_stops_the_process(tmp_path: Path) -> None:
    out = await call(tmp_path, "python_exec", {"code": "import time\ntime.sleep(30)", "seconds": 1})
    assert out == "ERROR: stopped after 1s (time limit)"


async def test_huge_output_is_cut(tmp_path: Path) -> None:
    code = f"print('x' * {MAX_OUTPUT_BYTES * 3}); print('the error at the end')"
    out = await call(tmp_path, "python_exec", {"code": code})
    assert "cut from the middle" in out
    assert out.rstrip().endswith("the error at the end")  # the end survives the cut
    assert len(out) < MAX_OUTPUT_BYTES + 200


async def test_ask_user(tmp_path: Path) -> None:
    assert await call(tmp_path, "ask_user", {"question": "Which file?"}) == (
        "you asked: Which file?"
    )


@pytest.mark.parametrize("name", ["run_shell", "python_exec"])
def test_risky_tools_ask_first_by_default(name: str) -> None:
    spec = BUILTIN_TOOLS[name].spec
    assert (spec.permission, spec.side_effects) == ("confirm", True)


async def test_text_is_not_garbled_where_output_is_split(tmp_path: Path) -> None:
    code = "import sys; sys.stdout.buffer.write(b'a' * 9999 + '\u20ac'.encode() * 1000)"
    out = await call(tmp_path, "python_exec", {"code": code})
    assert "\ufffd" not in out and out.endswith("\u20ac" * 1000)


@pytest.mark.parametrize(
    "command, failed",
    [
        ("[[ 1 == 1 ]] && echo bash", False),
        ("false | cat", True),
        ("echo failure >&2; exit 2", True),
    ],
)
async def test_shell_failures_reach_the_loop(tmp_path: Path, command: str, failed: bool) -> None:
    registry = ToolRegistry(
        [BUILTIN_TOOLS["run_shell"]],
        ToolContext(
            workspace=Workspace(tmp_path),
            env=dict(os.environ),
        ),
    )
    result = await registry.execute(
        ToolCall(id="1", name="run_shell", arguments={"command": command})
    )
    assert result.is_error == result.outside == failed


async def test_cancellation_reaps_shell_process(tmp_path: Path) -> None:
    pid_file = tmp_path / "pid"
    code = (
        "import os, pathlib, time; pathlib.Path('pid').write_text(str(os.getpid())); time.sleep(30)"
    )
    task = asyncio.create_task(
        call(
            tmp_path,
            "run_shell",
            {
                "command": f"exec {shlex.quote(sys.executable)} -c {shlex.quote(code)}",
            },
        )
    )
    try:
        async with asyncio.timeout(5):
            while not pid_file.exists():  # noqa: ASYNC110 (child process signals through a file)
                await asyncio.sleep(0.01)
        pid = int(pid_file.read_text())
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


@pytest.mark.skipif(os.name == "nt", reason="POSIX process groups")
async def test_timeout_kills_children_after_the_shell_exits(tmp_path: Path) -> None:
    out = await call(
        tmp_path,
        "run_shell",
        {
            "command": "(sleep 2; echo leaked > leak) & exit 0",
            "seconds": 1,
        },
    )
    assert "time limit" in out
    await asyncio.sleep(1.2)
    assert not (tmp_path / "leak").exists()


async def test_run_shell_does_not_inject_eval_helpers(tmp_path: Path) -> None:
    out = await call(tmp_path, "run_shell", {"command": "declare -F apply_patch || echo absent"})
    assert out == "exit code 0\nabsent"
