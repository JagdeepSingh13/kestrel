"""Standalone runs share the CLI's loop without terminal input or model discovery."""

import shlex
import shutil
import sys
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

import kestrel
from kestrel.cli.ui.frontend import CliFrontend
from kestrel.core.config import ProviderConfig
from kestrel.core.events import read_events
from kestrel.core.types import ConfirmAnswer, Event, EventType, Provider, ToolCall, ToolSpec
from kestrel.ladder import OpenProvider
from tests.providers.fake import FakeProvider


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
        agent="default",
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
@pytest.mark.parametrize("action", ["run_shell", "write_file"])
async def test_writes_require_consent(shell_data_dir: Path, approve: bool, action: str) -> None:
    async def consent(call: ToolCall, spec: ToolSpec) -> ConfirmAnswer:
        assert call.name == action
        return "yes"

    project = shell_data_dir / "project"
    project.mkdir()
    fake = FakeProvider(
        [
            FakeProvider.tool_call(
                action,
                {"command": "echo ok > example.txt"}
                if action == "run_shell"
                else {"path": "example.txt", "content": "ok"},
            ),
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


async def test_coder_repairs_and_verifies_fixture(shell_data_dir: Path) -> None:
    project = shutil.copytree(
        Path(__file__).parents[1] / "fixtures/coder/calc", shell_data_dir / "calc"
    )
    events: list[Event] = []
    approved: list[str] = []

    async def consent(call: ToolCall, spec: ToolSpec) -> ConfirmAnswer:
        approved.append(call.name)
        return "yes"

    check = f"{shlex.quote(sys.executable)} -m unittest discover -s tests"
    path = "calc/stats.py"
    fake = FakeProvider(
        [
            FakeProvider.tool_call("run_shell", {"command": check}, call_id="1"),
            FakeProvider.tool_call("search_files", {"text": "def mean"}, call_id="2"),
            FakeProvider.tool_call("read_file", {"path": path}, call_id="3"),
            FakeProvider.tool_call(
                "edit_file",
                {"path": path, "old_text": "(count(values) - 1)", "new_text": "count(values)"},
                call_id="4",
            ),
            FakeProvider.tool_call("run_shell", {"command": check}, call_id="5"),
            FakeProvider.text("Fixed mean. Unit tests passed."),
        ]
    )
    ui = CliFrontend()

    def display(event: Event) -> None:
        events.append(event)
        ui.on_event(event)

    result = await kestrel.run(
        "Fix mean",
        workspace=project,
        model="test",
        open_provider=scripted(fake),
        confirm=consent,
        on_event=display,
    )
    assert approved == ["run_shell", "edit_file", "run_shell"]
    assert {t.name for t in fake.calls[0].tools or []} == {
        "read_file",
        "edit_file",
        "write_file",
        "search_files",
        "run_shell",
    }
    results = [e.data for e in events if e.type == EventType.tool_result]
    assert results[0]["is_error"] and "FAILED" in str(results[0]["content"])
    assert not results[-1]["is_error"] and "OK" in str(results[-1]["content"])
    assert "<untrusted" in str(fake.calls[1].messages[-1].content)
    assert result.stopped_reason == "final" and result.steps == 6
    assert "checks" not in events[-1].data  # exit zero is not a test-status assertion


async def test_repeated_premature_finish_stops_without_false_final(shell_data_dir: Path) -> None:
    (shell_data_dir / "project").mkdir()
    events: list[Event] = []
    fake = FakeProvider(
        [FakeProvider.text("Let's make the changes."), FakeProvider.text("Blocked. Which file?")]
    )
    result = await kestrel.run(
        "Which cache?",
        require_edit=True,
        workspace=shell_data_dir / "project",
        model="test",
        open_provider=scripted(fake),
        on_event=events.append,
    )
    assert result.stopped_reason == "loop"
    assert not any(e.type == EventType.final for e in events)
    assert [e.data["kind"] for e in events if e.type == EventType.nudge] == ["no_change"]


async def test_cached_cat_still_needs_consent_and_diff_is_untrusted(shell_data_dir: Path) -> None:
    project = shell_data_dir / "project"
    project.mkdir()
    file = project / "teams.py"
    file.write_text('QUEUES = {"sales": "leads"}\nvalue = 1\n')
    commands = ["cat teams.py"] * 3 + [
        'python3 -c \'open("teams.py", "w").write("value = 2")\'',
        "cat teams.py",
    ]
    decisions = iter(["yes", "yes", "no", "yes", "yes"])
    events: list[Event] = []

    async def consent(call: ToolCall, spec: ToolSpec) -> ConfirmAnswer:
        return "no" if next(decisions) == "no" else "yes"

    fake = FakeProvider(
        [
            *(
                FakeProvider.tool_call("run_shell", {"command": cmd}, call_id=str(i))
                for i, cmd in enumerate(commands)
            ),
            FakeProvider.text("Review needed."),
        ]
    )
    await kestrel.run(
        "Fix routing",
        workspace=project,
        model="test",
        open_provider=scripted(fake),
        confirm=consent,
        on_event=events.append,
    )
    results = [e.data for e in events if e.type == EventType.tool_result]
    assert [r.get("cached", False) for r in results] == [False, True, False, False, False]
    assert results[2]["is_error"] and "value = 2" in str(results[-1]["content"])
    assert any(e.data.get("signal") == "destructive_edit" for e in events)
    assert '<untrusted source="removed lines">\nteams.py\n- QUEUES' in str(
        fake.calls[4].messages[-1].content
    )
    assert sum("QUEUES" in (m.content or "") for m in fake.calls[2].messages) == 1


async def test_overwrite_is_skipped_before_consent(shell_data_dir: Path) -> None:
    project = shell_data_dir / "project"
    project.mkdir()
    file = project / "teams.py"
    file.write_text("QUEUES = {}")
    fake = FakeProvider(
        [
            FakeProvider.tool_call("run_shell", {"command": "echo broken > teams.py"}),
            FakeProvider.text("I am blocked."),
            FakeProvider.text("I am blocked."),
        ]
    )
    events: list[Event] = []
    await kestrel.run(
        "Can you explain routing?",
        workspace=project,
        model="test",
        open_provider=scripted(fake),
        on_event=events.append,
    )
    assert file.read_text() == "QUEUES = {}"
    assert not any(e.type == EventType.permission for e in events)
    assert any(e.data.get("signal") == "shell_guard" for e in events)
    assert "overwrite" in str(fake.calls[1].messages[-1].content)
    assert "apply_patch" not in str(fake.calls[1].messages)


async def test_empty_retry_drops_empty_assistant_reply(shell_data_dir: Path) -> None:
    project = shell_data_dir / "project"
    project.mkdir()
    fake = FakeProvider([FakeProvider.text(""), FakeProvider.text("Blocked: need details.")])
    await kestrel.run("Fix routing", workspace=project, model="test", open_provider=scripted(fake))
    assert len(fake.calls) == 2
    assert all(m.content or m.tool_calls for m in fake.calls[1].messages)
    assert "continue the task" in str(fake.calls[1].messages[-1].content)


@pytest.mark.parametrize("task", ["Fix routing", "Can you explain routing?"])
async def test_task_wording_does_not_force_a_write(shell_data_dir: Path, task: str) -> None:
    project = shell_data_dir / "project"
    project.mkdir()
    (project / "teams.py").write_text("teams = {}")
    fake = FakeProvider(
        [
            FakeProvider.tool_call("read_file", {"path": "teams.py"}),
            FakeProvider.text("Which team should I add?"),
        ]
    )
    result = await kestrel.run(task, workspace=project, model="test", open_provider=scripted(fake))
    assert result.answer == "Which team should I add?"
    assert len(fake.calls) == 2
