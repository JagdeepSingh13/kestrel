"""Tools that run programs: `run_shell` and `python_exec` (spec 8.3, M3 decisions).

Not a sandbox. What protects you instead:
- both default to `confirm`: you see the exact command or code and answer y/n/a;
- they run with the workspace folder as the current directory;
- a hard time limit kills the whole process group, and output is capped;
- environment variables named like *KEY*, *TOKEN*, *SECRET*, *PASSWORD* are removed,
  so a command the model writes cannot read your API keys.
A command can still name absolute paths outside the workspace; the path jail only
guards Kestrel's own file tools. That is why these tools ask first.
"""

import asyncio
import codecs
import contextlib
import os
import shutil
import signal
import subprocess
import sys
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Annotated

from pydantic import Field

from kestrel.safety.redact import SECRET_NAME_PARTS
from kestrel.tools.registry import OutsideError, ToolContext, ToolError, tool

MAX_OUTPUT_BYTES = 20_000
"""Kept per call: the first and the last half of this."""
MAX_READ_BYTES = 5_000_000
"""Past this much output the process is stopped rather than read forever."""
DEFAULT_SECONDS = 60
MAX_SECONDS = 120
TEMP_FOLDER = ".kestrel-tmp"


def safe_env(env: Mapping[str, str]) -> dict[str, str]:
    """`env` without variables whose names look like secrets."""
    return {
        name: value
        for name, value in env.items()
        if not any(part in name.upper() for part in SECRET_NAME_PARTS)
    }


@tool(
    permission="confirm",
    side_effects=True,
    timeout=MAX_SECONDS + 10,
    max_output_chars=MAX_OUTPUT_BYTES + 500,  # room for our own "cut" note
)
async def run_shell(
    ctx: ToolContext,
    command: Annotated[str, Field(description="Shell command to run in the workspace folder.")],
    seconds: Annotated[
        int, Field(ge=1, le=MAX_SECONDS, description="Time limit; it is stopped after this.")
    ] = DEFAULT_SECONDS,
) -> str:
    """Run a Bash command in the workspace. Each call starts a fresh shell. Returns
    the exit code and output; nonzero exits are errors. Commands require approval."""
    bash = shutil.which("bash", path=ctx.env.get("PATH"))
    if bash is None:
        raise ToolError("Bash is required for run_shell; install it and add it to PATH.")
    return await _run(
        [bash, "--noprofile", "--norc", "-o", "pipefail", "-c", command], ctx, seconds
    )


@tool(
    permission="confirm",
    side_effects=True,
    text_args=["code"],
    timeout=MAX_SECONDS + 10,
    max_output_chars=MAX_OUTPUT_BYTES + 500,  # room for our own "cut" note
)
async def python_exec(
    ctx: ToolContext,
    code: Annotated[str, Field(description="Python code to run. Use print() to show results.")],
    seconds: Annotated[
        int, Field(ge=1, le=MAX_SECONDS, description="Time limit; it is stopped after this.")
    ] = DEFAULT_SECONDS,
) -> str:
    """Run Python code in the workspace folder (standard library only: no pandas,
    numpy or other third-party packages). Returns the exit code and printed output."""
    folder = ctx.workspace.root / TEMP_FOLDER
    folder.mkdir(exist_ok=True)
    script = folder / f"snippet-{uuid.uuid4().hex[:8]}.py"
    script.write_text(code, encoding="utf-8")
    try:
        # -I: isolated mode; ignores PYTHON* variables and the user's site-packages.
        return await _run([sys.executable, "-I", str(script)], ctx, seconds)
    finally:
        script.unlink(missing_ok=True)


async def _run(argv: list[str], ctx: ToolContext, seconds: int) -> str:
    env = safe_env(ctx.env)
    for name in ("BASH_ENV", "ENV"):
        env.pop(name, None)
    code, text = await run_process(argv, cwd=ctx.workspace.root, env=env, seconds=seconds)
    output = f"exit code {code}\n{text}".rstrip()
    if code:
        raise OutsideError(output)
    return output


async def run_process(
    argv: list[str],
    *,
    cwd: Path,
    env: Mapping[str, str],
    seconds: int,
) -> tuple[int, str]:
    """Run an `argv` list in its own process group: the exit code and
    the output (capped: its start and end), killed after `seconds` (`ToolError`).
    `env` is passed as given: remove secrets first (`safe_env`)."""
    common: dict[str, object] = {
        "cwd": cwd,
        "env": dict(env),
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.STDOUT,
    }
    if os.name == "nt":
        common["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        common["start_new_session"] = True  # own process group, so we can kill children too
    proc = await asyncio.create_subprocess_exec(*argv, **common)  # type: ignore[arg-type]

    assert proc.stdout is not None
    try:
        async with asyncio.timeout(seconds):
            half = MAX_OUTPUT_BYTES // 2
            head, tail, total = b"", b"", 0
            while total <= MAX_READ_BYTES:
                chunk = await proc.stdout.read(65536)
                if not chunk:
                    break  # the process closed its output
                total += len(chunk)
                room = half - len(head)
                head += chunk[:room] if room > 0 else b""
                tail = (tail + chunk[max(room, 0) :])[-half:]
            if total > MAX_READ_BYTES:
                _kill(proc)  # endless output: stop it rather than read forever
            await proc.wait()
    except TimeoutError:
        raise ToolError(f"stopped after {seconds}s (time limit)") from None
    finally:
        _kill(proc)
        await proc.wait()
    if total <= len(head) + len(tail):
        text = (head + tail).decode("utf-8", errors="replace")  # nothing cut
    else:
        # Cut inside a character at either seam: drop its pieces rather than show junk.
        start = codecs.getincrementaldecoder("utf-8")("replace").decode(head, final=False)
        tail = tail.lstrip(bytes(range(0x80, 0xC0)))
        stopped = "; the process was stopped" if total > MAX_READ_BYTES else ""
        cut = total - len(head) - len(tail)
        marker = f"\n[... {cut} bytes cut from the middle{stopped} ...]\n"
        text = start + marker + tail.decode("utf-8", errors="replace")
    return proc.returncode if proc.returncode is not None else -1, text


def _kill(proc: asyncio.subprocess.Process) -> None:
    """Kill the process and everything it started."""
    if os.name == "nt":
        if proc.returncode is not None:
            return
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
            capture_output=True,
            check=False,
        )
    else:
        # Children can outlive the group leader and keep its output pipe open.
        # Already gone: ProcessLookupError, or on macOS EPERM when the group's leader has
        # exited but not been reaped yet. Either way there is nothing left to stop.
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGKILL)
