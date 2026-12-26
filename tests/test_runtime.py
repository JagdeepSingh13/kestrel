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
