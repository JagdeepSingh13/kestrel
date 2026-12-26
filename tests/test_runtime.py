"""Standalone runs share the CLI's loop without terminal input or model discovery."""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

import kestrel
from kestrel.core.config import ProviderConfig
from kestrel.core.events import read_events
from kestrel.core.types import ConfirmAnswer, Event, EventType, Provider, ToolCall, ToolSpec
from kestrel.ladder import OpenProvider
from kestrel.providers.fake import FakeProvider


def scripted(fake: FakeProvider) -> OpenProvider:
    @asynccontextmanager
    async def connect(name: str, config: ProviderConfig) -> AsyncGenerator[Provider]:
        yield fake

    return connect


async def test_run_without_terminal(
    shell_data_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = shell_data_dir / "project"
    project.mkdir()
    fake = FakeProvider([FakeProvider.tool_call("list_dir", {}), FakeProvider.text("done")])
    events: list[Event] = []
    result = await kestrel.run(
        "List files",
        workspace=project,
        model="test",
        open_provider=scripted(fake),
        on_event=events.append,
    )
    assert result.answer == "done"
    assert result.steps == 2
    log = shell_data_dir / "runs" / f"{result.run_id}.jsonl"
    assert [e.type for e in read_events(log)] == [
        e.type for e in events if e.type != EventType.model_delta
    ]
    assert events[-1].type == EventType.run_end
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize("approve", [False, True])
async def test_writes_require_consent(shell_data_dir: Path, approve: bool) -> None:
    async def consent(call: ToolCall, spec: ToolSpec) -> ConfirmAnswer:
        assert call.name == "write_file"
        return "yes"

    project = shell_data_dir / "project"
    project.mkdir()
    fake = FakeProvider(
        [
            FakeProvider.tool_call("write_file", {"path": "example.txt", "content": "ok"}),
            FakeProvider.text("finished"),
        ]
    )
    await kestrel.run(
        "Write example.txt",
        workspace=project,
        model="test",
        open_provider=scripted(fake),
        confirm=consent if approve else None,
    )
    assert (project / "example.txt").exists() == approve


async def test_remote_rejected_before_open(
    shell_data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = shell_data_dir / "config.toml"
    config.write_text('[providers.remote]\nbase_url = "https://example.org/v1"\n')
    monkeypatch.setenv("KESTREL_CONFIG", str(config))
    with pytest.raises(ValueError, match="local provider"):
        await kestrel.run(
            "hello",
            workspace=shell_data_dir,
            model="test",
            provider="remote",
            open_provider=scripted(FakeProvider()),
        )


async def test_denied_coder_edit_does_not_apply_prose_or_mark_checked(
    shell_data_dir: Path,
) -> None:
    project = shell_data_dir / "project"
    project.mkdir()
    file = project / "example.py"
    file.write_text("x = 1")
    fake = FakeProvider(
        [
            FakeProvider.tool_call("read_file", {"path": "example.py"}),
            FakeProvider.tool_call(
                "edit_file",
                {"path": "example.py", "old_text": "x = 1", "new_text": "x = 2"},
                call_id="2",
            ),
            FakeProvider.text("Tests passed.\n```python\nx = 2\n```"),
        ]
    )
    result = await kestrel.run(
        "Fix example.py", workspace=project, model="test", open_provider=scripted(fake)
    )
    assert result.checks == "unchecked"
    assert file.read_text() == "x = 1"
    assert len(fake.calls) == 3


async def test_coder_verifies_fixture_after_authorized_edit(shell_data_dir: Path) -> None:
    import shutil

    project = shutil.copytree(
        Path(__file__).parent / "fixtures/coder/calc", shell_data_dir / "calc"
    )
    events: list[Event] = []
    allowed: list[str] = []

    async def consent(call: ToolCall, spec: ToolSpec) -> ConfirmAnswer:
        assert call.name in {"run_tests", "edit_file"}
        allowed.append(call.name)
        return "yes"

    fake = FakeProvider(
        [
            FakeProvider.tool_call("run_tests"),
            FakeProvider.tool_call("read_file", {"path": "calc/stats.py"}, call_id="2"),
            FakeProvider.tool_call(
                "edit_file",
                {
                    "path": "calc/stats.py",
                    "old_text": "(count(values) - 1)",
                    "new_text": "count(values)",
                },
                call_id="3",
            ),
            FakeProvider.tool_call("run_tests", call_id="4"),
            FakeProvider.text("Done."),
        ]
    )
    result = await kestrel.run(
        "Fix mean",
        workspace=project,
        model="test",
        open_provider=scripted(fake),
        confirm=consent,
        on_event=events.append,
    )
    assert allowed == ["run_tests", "edit_file", "run_tests"]
    assert [e.data["exit_code"] for e in events if e.type == EventType.test_run] == [1, 0]
    assert next(e for e in events if e.type == EventType.run_start).data["coding_last_turn"]
    assert result.checks == events[-1].data["checks"] == "passed"
