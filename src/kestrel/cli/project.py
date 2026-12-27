"""Interactive project scope and lifetime of a locally started Ollama server."""

import hashlib
import os
import shutil
import signal
import subprocess
import time
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from pathlib import Path

import httpx
import typer

from kestrel.cli.ui.output import err_console
from kestrel.core.config import BUILTIN_PROVIDERS, KestrelConfig, ProviderConfig
from kestrel.safety.paths import Workspace

PREFERRED_MODEL = "qwen3:8b"


def project_workspace(config: KestrelConfig) -> Workspace:
    """Use the launch directory except at home, which must never become a workspace."""
    cwd = Path.cwd().resolve()
    if Path.home().exists() and cwd.samefile(Path.home()):
        err_console.print("Started from home. Using the configured workspace.", style="dim")
        return Workspace.open(config.workspace)
    return Workspace.open(cwd)


def project_env(root: Path, env: Mapping[str, str]) -> dict[str, str]:
    """Separate sessions by project without changing the user's subprocess XDG settings."""
    key = hashlib.sha256(os.fsencode(root)).hexdigest()[:24]
    # Keep the preview's existing session database and input history.
    base = Path(env.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    folder = base / "kestrel-live" / "projects" / key / "kestrel"
    if override := env.get("KESTREL_DATA_DIR"):
        folder = Path(override).expanduser() / "projects" / key
    return {**env, "KESTREL_DATA_DIR": str(folder)}


def _close_terminal(signum: int, frame: object) -> None:
    raise SystemExit(128 + signum)


@contextmanager
def _owned_server(executable: str) -> Generator[None]:
    """Stop only a server started here, including on terminal hangup or startup failure."""
    signals = [signal.SIGTERM]
    if hasattr(signal, "SIGHUP"):
        signals.append(signal.SIGHUP)
    previous = {sig: signal.getsignal(sig) for sig in signals}
    env = dict(os.environ, OLLAMA_HOST="127.0.0.1:11434")
    env.setdefault("OLLAMA_CONTEXT_LENGTH", "16384")
    err_console.print("Starting local Ollama…", style="cyan")
    with subprocess.Popen(
        [executable, "serve"],
        env=env,
        start_new_session=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    ) as server:
        try:
            for sig in signals:
                signal.signal(sig, _close_terminal)
            yield
        finally:
            for sig, handler in previous.items():
                if handler is not None:
                    signal.signal(sig, handler)
            if server.poll() is None:
                server.terminate()
                try:
                    server.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait()
                err_console.print("Local Ollama stopped.", style="dim")


def _models(client: httpx.Client) -> list[str]:
    response = client.get("/api/tags")
    response.raise_for_status()
    try:
        models = response.json()["models"]
        return [str(entry["name"]) for entry in models]
    except (KeyError, ValueError, TypeError) as exc:
        raise RuntimeError(
            "Unexpected Ollama response. Check the backend with kestrel doctor."
        ) from exc


def _prepare(client: httpx.Client, executable: str | None, wanted: str | None) -> list[str]:
    """Offer a first download only when the local server has no installed models."""
    names = _models(client)
    if names:
        return names
    name = wanted or PREFERRED_MODEL
    if not executable or not typer.confirm(
        f"No Ollama models installed. Download {name} now? This may use several GB",
        default=False,
        err=True,
    ):
        raise RuntimeError(f"Install a model with 'ollama pull {name}', then run kestrel.")
    result = subprocess.run(
        [executable, "pull", "--", name],
        env=dict(os.environ, OLLAMA_HOST="127.0.0.1:11434"),
        check=False,
    )
    if result.returncode:
        raise RuntimeError(f"Download failed. Retry with 'ollama pull {name}'.")
    names = _models(client)
    if not names:
        raise RuntimeError("Ollama still has no models. Check 'ollama list'.")
    return names


@contextmanager
def local_models(name: str, provider: ProviderConfig, wanted: str | None) -> Generator[list[str]]:
    """Manage only the standard local Ollama endpoint. Leave custom providers alone."""
    if name != "ollama" or provider != BUILTIN_PROVIDERS["ollama"]:
        yield []
        return
    executable = shutil.which("ollama")
    with httpx.Client(base_url="http://127.0.0.1:11434", timeout=5, trust_env=False) as client:
        try:
            names = _prepare(client, executable, wanted)
        except httpx.ConnectError:
            if not executable:
                raise RuntimeError(
                    "Install Ollama from https://ollama.com/download and run kestrel again, "
                    "or choose a running backend with kestrel chat --provider NAME."
                ) from None
        else:
            err_console.print(
                "Ollama was already running. Quitting leaves it running.", style="dim"
            )
            yield names
            return
        with _owned_server(executable):
            for _ in range(60):
                time.sleep(0.2)
                try:
                    names = _prepare(client, executable, wanted)
                    break
                except httpx.ConnectError:
                    continue
            else:
                raise RuntimeError("Could not start Ollama. Run 'ollama serve' to see the error.")
            err_console.print("Ollama started here. Quitting will stop it.", style="dim")
            yield names
