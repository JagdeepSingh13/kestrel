"""Seam: `kestrel run` and `kestrel trace`, with FakeProvider and a temp data dir."""

import json
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from typer.testing import CliRunner

from kestrel.cli import agent_run
from kestrel.cli import app as cli
from kestrel.core.config import KestrelConfig, ProviderConfig
from kestrel.core.events import read_events
from kestrel.core.types import EventType, Provider
from kestrel.safety.paths import Workspace
from tests.providers.fake import FakeProvider

runner = CliRunner()


def setup(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fake: FakeProvider) -> Path:
    monkeypatch.setenv("KESTREL_CONFIG", str(tmp_path / "none.toml"))
    monkeypatch.setenv("KESTREL_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("TEST_API_KEY", "verysecretvalue")

    @asynccontextmanager
    async def fake_open(name: str, cfg: ProviderConfig) -> AsyncGenerator[Provider]:
        yield fake

    monkeypatch.setattr(cli, "open_provider", fake_open)
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    def in_tmp(config: KestrelConfig) -> Workspace:
        return Workspace(workspace)

    monkeypatch.setattr(agent_run, "default_workspace", in_tmp)
    return tmp_path / "data" / "runs"


def adding_run() -> FakeProvider:
    return FakeProvider([FakeProvider.tool_call("list_dir", {}), FakeProvider.text("It is 42.")])


def test_run_answers_and_writes_a_log(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    runs = setup(monkeypatch, tmp_path, adding_run())
    result = runner.invoke(cli.app, ["run", "add 17 and 25 verysecretvalue", "-m", "m"])
    assert result.exit_code == 0, result.output
    assert result.stdout == "It is 42.\n"
    assert "⏺ list_dir" in result.stderr
    assert " · run " in result.stderr  # the run id, for /trace
    [log] = runs.glob("*.jsonl")
    assert [e.type for e in read_events(log)][-2:] == [EventType.final, EventType.run_end]
    assert "verysecretvalue" not in log.read_text(encoding="utf-8")


def test_run_that_hits_max_steps_exits_1(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    fake = FakeProvider([FakeProvider.tool_call("list_dir", {}) for _ in range(3)])
    setup(monkeypatch, tmp_path, fake)
    agent = tmp_path / "short.yaml"
    agent.write_text("name: short\ntools: [list_dir]\nlimits:\n  max_steps: 2\n", encoding="utf-8")
    result = runner.invoke(cli.app, ["run", "loop", "-m", "m", "--agent", str(agent)])
    assert result.exit_code == 1
    assert "hit the step limit · 2 steps" in result.stderr


def test_trace_shows_the_last_run(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    setup(monkeypatch, tmp_path, adding_run())
    runner.invoke(cli.app, ["run", "add 17 and 25", "-m", "m"])
    result = runner.invoke(cli.app, ["trace"])
    assert result.exit_code == 0
    for text in ["run_start", "tool_call", "list_dir", "final", "It is 42.", "run_end"]:
        assert text in result.stdout
    listing = runner.invoke(cli.app, ["trace", "--list"])
    assert "add 17 and 25" in listing.stdout


def test_trace_unknown_run(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    setup(monkeypatch, tmp_path, FakeProvider())
    result = runner.invoke(cli.app, ["trace", "nope"])
    assert result.exit_code == 2
    assert "No single run matches" in result.stderr
    assert "No runs yet" in result.stderr


def test_loosening_agent_needs_trust(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    setup(monkeypatch, tmp_path, FakeProvider([FakeProvider.text("done")]))
    agent = tmp_path / "loose.yaml"
    agent.write_text(
        "name: loose\ntools: [run_shell]\npermissions:\n  run_shell: allow\n", encoding="utf-8"
    )
    refused = runner.invoke(cli.app, ["run", "x", "-m", "m", "--agent", str(agent)])
    assert refused.exit_code == 2
    assert "run_shell: confirm to allow" in " ".join(refused.stderr.split())
    trusted = runner.invoke(
        cli.app, ["run", "x", "-m", "m", "--agent", str(agent), "--trust-agent"]
    )
    assert trusted.exit_code == 0


def test_trace_inspection(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    fake = FakeProvider([FakeProvider.text("answer one"), FakeProvider.text("answer two")])
    runs = setup(monkeypatch, tmp_path, fake)
    assert runner.invoke(cli.app, ["run", "private question", "-m", "m"]).exit_code == 0
    [first] = runs.glob("*.jsonl")
    assert runner.invoke(cli.app, ["run", "private question", "-m", "m"]).exit_code == 0
    [other] = [p for p in runs.glob("*.jsonl") if p != first]
    args = ["trace", first.stem, "--compare", other.stem]
    comparison = runner.invoke(cli.app, [*args, "--json"])
    assert comparison.exit_code == 0
    assert "private question" not in comparison.stdout
    assert "answer one" not in comparison.stdout
    data = json.loads(comparison.stdout)
    assert data["first_difference"] == "Step 1 model_response.content"
    assert data["left"]["settings"]["kestrel_version"]
    assert data["left"]["settings"]["temperature"] == 0.2
    assert data["right"]["models"][0]["model"] == "m"
    assert "First difference" in runner.invoke(cli.app, args).stdout
    assert "private question" in runner.invoke(cli.app, ["trace", "--prompt", "1"]).stdout
    assert runner.invoke(cli.app, ["trace", "--compare", "missing"]).exit_code == 2
    assert len(fake.calls) == 2


def test_trace_summarizes_latest_revision_and_read_reuse() -> None:
    from datetime import UTC, datetime

    from kestrel.cli.ui.trace import summary
    from kestrel.core.types import Event

    events = [
        Event(
            ts=datetime.now(UTC),
            run_id="example",
            step=step,
            type=EventType.progress,
            data={
                "revision": step,
                "verified_revision": 1,
                "destructive_edits": int(step == 2),
                "read_reused": step == 1,
            },
        )
        for step in (1, 2)
    ]
    assert "revision 1 (check passed)" in "\n".join(summary(events[:1]))
    assert "revision 2 (unverified) · risks 1 · cached reads 1" in "\n".join(summary(events))


def test_team_review_is_fresh_and_read_only(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fake = FakeProvider(
        [
            FakeProvider.text("Target: app.py | answer | Explorer hints"),
            FakeProvider.tool_call("read_file", {"path": "app.py"}),
            FakeProvider.text("Coder opinion"),
            FakeProvider.tool_call("read_file", {"path": "app.py"}),
            FakeProvider.text("Review opinion"),
        ]
    )
    runs = setup(monkeypatch, tmp_path, fake)
    monkeypatch.chdir(tmp_path / "workspace")
    Path("app.py").write_text("answer = 42")
    result = runner.invoke(cli.app, ["team", "Explain the answer", "-m", "m"])
    assert result.exit_code == 0, result.output
    assert len(list(runs.glob("*.jsonl"))) == 3
    assert "Explorer hints" in str(fake.calls[1].messages)
    review = fake.calls[3]
    assert {tool.name for tool in review.tools or []} == {"list_dir", "read_file", "search_files"}
    assert "Coder opinion" not in str(review.messages)
    assert "app.py" in str(review.messages)
    assert "Explain the answer" in str(review.messages)
    assert "advisory review only" in result.stderr
    assert "Review opinion" not in result.stdout and "Review inconclusive" in result.stdout


def test_team_flags_review_without_inspection(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fake = FakeProvider(
        [FakeProvider.text("Hints"), FakeProvider.text("Done"), FakeProvider.text("Looks fine")]
    )
    setup(monkeypatch, tmp_path, fake)
    monkeypatch.chdir(tmp_path / "workspace")
    result = runner.invoke(cli.app, ["team", "Explain the answer", "-m", "m"])
    assert result.exit_code == 1
    assert "Review incomplete" in result.stderr
