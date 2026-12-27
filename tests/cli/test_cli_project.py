"""Project shell entry points, state isolation and local Ollama startup."""

from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document
from prompt_toolkit.output import ColorDepth
from typer.testing import CliRunner

from kestrel.cli import project
from kestrel.cli.app import app
from kestrel.cli.shell import Shell
from kestrel.cli.ui.output import console, err_console
from kestrel.cli.ui.prompt import Suggestions
from kestrel.cli.ui.tui import Tui
from kestrel.core.config import BUILTIN_PROVIDERS, KestrelConfig
from kestrel.safety.paths import PathNotAllowedError

OLLAMA = BUILTIN_PROVIDERS["ollama"]


@pytest.mark.parametrize(
    ("args", "agent", "model"),
    [
        ([], "default", "qwen3:8b"),
        (["code"], "coder", "qwen3:8b"),
        (["--resume"], "default", "qwen3:8b"),
        (["chat", "--resume", "last", "--model", "other"], "default", "other"),
    ],
)
def test_project_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, args: list[str], agent: str, model: str
) -> None:
    folder = tmp_path / "project one"
    folder.mkdir()
    (folder / "notes.txt").touch()
    (folder / "nested").mkdir()
    monkeypatch.chdir(folder)
    monkeypatch.setenv("KESTREL_CONFIG", str(tmp_path / "none.toml"))
    monkeypatch.setenv("KESTREL_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setattr(console, "no_color", True)
    monkeypatch.setattr(err_console, "no_color", True)
    opened: list[Shell] = []

    def capture(tui: Tui) -> None:
        assert not console.no_color and not err_console.no_color
        assert tui.app.color_depth == ColorDepth.DEPTH_8_BIT
        opened.append(tui.shell)

    with (
        patch("kestrel.cli.app.sys") as terminal,
        patch.object(project, "local_models", return_value=nullcontext(["other", "qwen3:8b"])),
        patch.object(Tui, "run", capture),
    ):
        terminal.stdin.isatty.return_value = True
        terminal.stdout.isatty.return_value = True
        result = CliRunner().invoke(app, args)
    assert result.exit_code == 0, result.output
    assert console.no_color and err_console.no_color
    (shell,) = opened
    assert shell.session.agent.name == agent
    assert shell.session.model == model
    assert shell.workspace.root == folder.resolve()
    assert ("No saved sessions" in result.output) == ("--resume" in args)
    files = Suggestions(shell).get_completions(Document("look at @no"), CompleteEvent())
    assert [c.text for c in files] == ["notes.txt"]
    shell.handle("/code nested")
    assert shell.session.agent.name == "coder"
    assert shell.workspace.root == folder.resolve() / "nested"
    shell.handle("/chat")
    shell.handle("/workspace /")
    assert shell.session.agent.name == "default"
    assert shell.workspace.root == shell.top.root


def test_folder_and_history(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    Path.home().mkdir(exist_ok=True)
    monkeypatch.chdir(Path.home())
    ws = project.project_workspace(KestrelConfig(workspace=str(tmp_path / "safe")))
    assert ws.root == (tmp_path / "safe").resolve()
    monkeypatch.chdir(Path.home().anchor)
    with pytest.raises(PathNotAllowedError):
        project.project_workspace(KestrelConfig())
    env = {"KESTREL_DATA_DIR": str(tmp_path)}
    assert project.project_env(ws.root, env) != project.project_env(tmp_path, env)
    assert env == {"KESTREL_DATA_DIR": str(tmp_path)}


def test_reuse_server_and_skip_other_providers() -> None:
    with (
        patch.object(project, "_models", return_value=["small"]) as listing,
        patch("subprocess.Popen") as spawn,
    ):
        with project.local_models("ollama", OLLAMA, None) as names:
            assert names == ["small"]
        with project.local_models("lmstudio", BUILTIN_PROVIDERS["lmstudio"], None) as names:
            assert not names
        listing.assert_called_once()
        spawn.assert_not_called()


def test_managed_server_stops_on_failure() -> None:
    with (
        patch.object(project, "_models", side_effect=[httpx.ConnectError("down"), ["small"]]),
        patch("shutil.which", return_value="ollama"),
        patch("subprocess.Popen") as spawn,
        patch("time.sleep"),
    ):
        server = spawn.return_value.__enter__.return_value
        server.poll.return_value = None
        with (
            pytest.raises(RuntimeError, match="test failure"),
            project.local_models("ollama", OLLAMA, None),
        ):
            raise RuntimeError("test failure")
        server.terminate.assert_called_once()
        server.wait.assert_called_once_with(timeout=5)


@pytest.mark.parametrize("accept", [True, False])
def test_first_download_requires_consent(accept: bool) -> None:
    with (
        patch.object(project, "_models", side_effect=[[], ["qwen3:8b"]]),
        patch("shutil.which", return_value="ollama"),
        patch("typer.confirm", return_value=accept),
        patch("subprocess.run") as run,
    ):
        run.return_value.returncode = 0
        if accept:
            with project.local_models("ollama", OLLAMA, None) as names:
                assert names == ["qwen3:8b"]
            assert run.call_args.args[0] == ["ollama", "pull", "--", "qwen3:8b"]
        else:
            with (
                pytest.raises(RuntimeError, match="ollama pull"),
                project.local_models("ollama", OLLAMA, None),
            ):
                pytest.fail("should not start")
            run.assert_not_called()
