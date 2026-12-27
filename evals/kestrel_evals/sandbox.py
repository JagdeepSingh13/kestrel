"""Run repository code in an offline container. Never mount host paths or send answers."""

import asyncio
import json
import uuid
from importlib.resources import files

IMAGE = "python@sha256:3ed2b2d6f92e4b4fce1ae0ea0e6759f05799626387ec288962e947565ab7d3dc"
HELP = f"Start Docker Desktop or Docker Engine and run 'docker pull {IMAGE}'."


class SandboxError(RuntimeError):
    """The grading environment is unavailable."""


async def run(payload: str, *, worker_name: str = "worker.txt", image: str = IMAGE) -> str:
    """Bound Docker output, lifetime and resources even on cancellation."""
    name = "kestrel-" + uuid.uuid4().hex
    worker = files(__package__).joinpath("workers", worker_name).read_text("utf8")
    try:
        proc = await asyncio.create_subprocess_exec(
            "docker",
            "run",
            "--name",
            name,
            "--rm",
            "-i",
            "--pull=never",
            "--network=none",
            "--read-only",
            "--tmpfs",
            "/work:rw,noexec,nosuid,nodev,size=4m,mode=1777",
            "--workdir=/work",
            "--user=65534:65534",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--pids-limit=12",
            "--memory=96m",
            "--memory-swap=96m",
            "--cpus=1",
            "--ulimit",
            "cpu=3:4",
            "--log-driver=none",
            image,
            "env",
            "-i",
            "/usr/local/bin/python",
            "-ISB",
            "-c",
            worker,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            limit=16384,
        )
    except OSError as exc:
        raise SandboxError(HELP) from exc
    assert proc.stdin and proc.stdout
    try:
        async with asyncio.timeout(12):
            proc.stdin.write(payload.encode())
            proc.stdin.close()
            data = bytearray()
            while chunk := await proc.stdout.read(8192):
                data.extend(chunk)
                if len(data) > 32768:
                    return ""
            status = await proc.wait()
            if not data.startswith(b"ready\n"):
                raise SandboxError(HELP)
            return data[6:].decode("utf8", errors="replace") if status == 0 else ""
    except TimeoutError:
        return ""
    finally:
        if proc.returncode is None:
            cleanup = await asyncio.create_subprocess_exec(
                "docker",
                "rm",
                "-f",
                name,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            try:
                async with asyncio.timeout(5):
                    await cleanup.wait()
            except TimeoutError:
                cleanup.kill()
                await cleanup.wait()
            if proc.returncode is None:
                proc.kill()
            await proc.communicate()


async def preflight() -> None:
    """Verify the actual image and restrictions before starting a model."""
    if (await run(json.dumps([{}, []]))).strip() != "[]":
        raise SandboxError(HELP)
