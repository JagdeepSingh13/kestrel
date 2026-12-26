from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from kestrel.core.config import ProviderConfig
from kestrel.evaluation import runner
from kestrel.evaluation.grading import Task, check, smoke
from kestrel.providers.fake import FakeProvider
from kestrel.providers.profiles import Profile

FIXES = {
    "pagination": "(items + size - 1) // size",
    "overlap": "max(0, min(b, d) - max(a, c))",
    "billing": "min(max(units-10,0),20)*3 + max(units-30,0)*2",
    "rounding": "(cents+50)//100 if cents>=0 else -((-cents+50)//100)",
    "clock": "(target-now) if target>now else (target-now+1440)",
}


def test_all_fixtures_start_red_and_have_a_solution(tmp_path: Path):
    path = tmp_path / "solution.py"
    tasks = smoke()
    assert len(tasks) == len(FIXES)
    for task in tasks:
        path.write_text(task.source)
        assert check(task, tmp_path) != "passed"
        path.write_text(task.source.split("return")[0] + "return " + FIXES[task.id])
        assert check(task, tmp_path, hidden=True) == "passed"


def test_public_example_is_insufficient(tmp_path: Path):
    task = smoke()[0]
    path = tmp_path / "solution.py"
    path.write_text("def pages(items,size): return 3")
    assert check(task, tmp_path) == "passed"
    assert check(task, tmp_path, hidden=True) == "wrong answer"
    for code in (
        "def pages(a,b): return 3",
        "def pages(items,size): return 2**1000000",
        "import os",
        "def pages(items,size): return open('file','w')",
        "bad code!",
    ):
        path.write_text(code)
        assert check(task, tmp_path) != "passed"


@pytest.mark.parametrize("variant", runner.VARIANTS)
async def test_paired_trial(
    variant: runner.Variant, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    task = smoke()[0]
    solution = task.source.replace("items // size", FIXES[task.id])
    fake = FakeProvider()
    if variant == "raw":
        fake.script = [fake.text(f"```python\n{solution}```")]
    else:
        fake.script = [
            fake.tool_call("read_file", {"path": "solution.py"}),
            fake.tool_call(
                "edit_file",
                {"path": "solution.py", "old_text": task.source, "new_text": solution},
                call_id="c2",
            ),
            fake.tool_call("run_tests", call_id="c3"),
            fake.text("Fixed and verified."),
        ]

    install_backend(monkeypatch, tmp_path, fake)
    row = await runner.trial(task, variant, Profile(backend="local", model="test"))
    assert row.verdict == "passed"
    assert row.steps == (1 if variant == "raw" else 4)
    if variant != "raw":
        assert {t.name for t in fake.calls[0].tools} == {"read_file", "edit_file", "run_tests"}
        assert "repo_map" not in str(fake.calls[0].messages)
    assert row.trace and (tmp_path / "runs" / f"{row.trace}.jsonl").is_file()


def test_billing_supports_augmented_assignment(tmp_path: Path):
    task = next(t for t in smoke() if t.id == "billing")
    path = tmp_path / "solution.py"
    path.write_text("""def charge(units):
    total = 0
    if units > 10:
        total += min(20, units - 10) * 3
    if units > 30:
        total += (units - 30) * 2
    return total
""")
    assert check(task, tmp_path, hidden=True) == "passed"
    path.write_text(path.read_text().replace("min(20, units - 10)", "(units - 10)"))
    assert "got 65" in check(task, tmp_path)


def test_single_task_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from contextlib import nullcontext

    from typer.testing import CliRunner

    from kestrel.cli import project
    from kestrel.cli.app import app

    async def probe(name: str, url: str, model: str) -> Profile:
        return Profile(backend=url, model=model)

    async def attempt(
        task: Task, variant: runner.Variant, profile: Profile, **kwargs: object
    ) -> runner.Trial:
        return runner.Trial(
            task=task.id,
            variant=variant,
            verdict="passed" if variant == "kestrel" else "wrong answer",
        )

    def local_models(*args: object) -> nullcontext[list[str]]:
        return nullcontext(["qwen3:8b"])

    monkeypatch.setattr(project, "local_models", local_models)
    monkeypatch.setattr(runner, "probe", probe)
    monkeypatch.setattr(runner, "trial", attempt)
    monkeypatch.setenv("KESTREL_DATA_DIR", str(tmp_path))
    result = CliRunner().invoke(app, ["eval", "--task", "billing"])
    assert result.exit_code == 0, result.output
    assert "Kestrel vs basic: 1 gained, 0 lost" in result.output
    (path,) = (tmp_path / "evals").glob("*.json")
    report = runner.Report.model_validate_json(path.read_text())
    assert [r.variant for r in report.trials] == list(runner.VARIANTS)
    assert all(r.task == "billing" for r in report.trials)


def install_backend(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fake: FakeProvider) -> None:
    @asynccontextmanager
    async def backend(name: str, config: ProviderConfig) -> AsyncGenerator[FakeProvider]:
        yield fake

    monkeypatch.setattr(runner, "open_provider", backend)
    monkeypatch.setenv("KESTREL_DATA_DIR", str(tmp_path))


@pytest.mark.parametrize("variant", ["basic", "kestrel"])
async def test_failed_public_check_is_an_error(
    variant: runner.Variant, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kestrel.core.events import read_events
    from kestrel.core.types import EventType

    fake = FakeProvider(
        [
            FakeProvider.tool_call("run_tests"),
            FakeProvider.text("Finished."),
            FakeProvider.text("Stopped."),
        ]
    )
    install_backend(monkeypatch, tmp_path, fake)
    row = await runner.trial(smoke()[0], variant, Profile(backend="local", model="test"))
    events = read_events(tmp_path / "runs" / f"{row.trace}.jsonl")
    result = next(e for e in events if e.type == EventType.tool_result)
    assert result.data["is_error"] and "expected 3" in str(result.data["content"])
    assert "server__tool" not in str(fake.calls[0].messages)
    assert row.verdict == "wrong answer" and row.tool_calls == 1
    if variant == "kestrel":
        assert row.checks == "failed"
        assert any(e.type == EventType.nudge and e.data["kind"] == "after_failure" for e in events)


@pytest.mark.parametrize("change", ["real", "same"])
async def test_checks_follow_workspace_revision(
    change: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = smoke()[0]
    fixed = task.source.replace("items // size", FIXES[task.id])
    call = FakeProvider.tool_call
    fake = FakeProvider(
        [
            call("read_file", {"path": "solution.py"}),
            call(
                "edit_file",
                {"path": "solution.py", "old_text": task.source, "new_text": fixed},
                call_id="2",
            ),
            call("run_tests", call_id="3"),
            call(
                "edit_file",
                {
                    "path": "solution.py",
                    "old_text": fixed,
                    "new_text": fixed if change == "same" else task.source,
                },
                call_id="4",
            ),
        ]
    )
    install_backend(monkeypatch, tmp_path, fake)
    row = await runner.trial(
        task, "kestrel", Profile(backend="local", model="test"), limits=runner.Limits(max_steps=4)
    )
    assert row.checks == ("passed" if change == "same" else "unchecked")
    assert row.unchanged == int(change == "same")


async def test_coding_last_turn_can_edit_without_extra_inference(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = smoke()[0]
    fixed = task.source.replace("items // size", FIXES[task.id])
    fake = FakeProvider(
        [
            FakeProvider.tool_call("read_file", {"path": "solution.py"}),
            FakeProvider.tool_call("run_tests", call_id="2"),
            FakeProvider.tool_call(
                "edit_file",
                {"path": "solution.py", "old_text": task.source, "new_text": fixed},
                call_id="3",
            ),
        ]
    )
    install_backend(monkeypatch, tmp_path, fake)
    row = await runner.trial(
        task,
        "kestrel",
        Profile(backend="local", model="test"),
        limits=runner.Limits(max_steps=3),
    )
    assert "last step" not in str(fake.calls[-1].messages[-1].content)
    assert row.steps == row.model_calls == len(fake.calls) == 3
    assert row.stop == "max_steps" and row.verdict == "passed" and row.checks == "unchecked"


async def test_cancelled_check_preserves_trace_and_clears_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    from kestrel.tools.registry import Tool, tool

    task = smoke()[0]
    fake = FakeProvider(
        [FakeProvider.tool_call("run_tests"), FakeProvider.tool_call("run_tests", call_id="2")]
    )
    install_backend(monkeypatch, tmp_path, fake)

    def checks(task: Task, root: Path) -> Tool:
        @tool()
        async def run_tests() -> str:
            """Check the current solution."""
            if len(fake.calls) > 1:
                raise asyncio.CancelledError()
            return "passed"

        return run_tests

    monkeypatch.setattr(runner, "public_tool", checks)
    saved: list[runner.Trial] = []
    with pytest.raises(asyncio.CancelledError):
        await runner.trial(
            task, "kestrel", Profile(backend="local", model="test"), on_cancel=saved.append
        )
    (row,) = saved
    assert row.verdict == "cancelled" and row.trace
    assert row.checks == "unchecked" and row.model_calls == 2


@pytest.mark.parametrize("variant", ["basic", "kestrel"])
async def test_repo_attempt_and_diagnostics(
    variant: runner.Variant, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from kestrel.evaluation.repositories import Repo, repositories

    task = repositories()[0]
    observed: list[bool] = []

    async def grade(repo: Repo, root: Path, *, hidden: bool = False) -> str:
        observed.append(hidden)
        if "tag.strip()" in (root / "teams.py").read_text():
            return "passed"
        return "public failure"

    monkeypatch.setattr(runner, "grade", grade)
    call = FakeProvider.tool_call
    fake = FakeProvider(
        [
            call("run_tests"),
            call("read_file", {"path": "teams.py"}, call_id="2"),
            call(
                "edit_file",
                {
                    "path": "teams.py",
                    "old_text": "get(tag,",
                    "new_text": "get(tag.strip().lower(),",
                },
                call_id="3",
            ),
            call("run_tests", call_id="4"),
            FakeProvider.text("Done."),
        ]
    )
    install_backend(monkeypatch, tmp_path, fake)
    row = await runner.trial(task, variant, Profile(backend="local", model="test"))
    assert observed == [False, False, True]
    assert row.verdict == row.checks == "passed"
    assert row.failed_checks == row.edits == row.tool_errors == 1
    assert {t.name for t in fake.calls[0].tools} == {*runner.REPO_TOOLS, "run_tests"}
    assert "solution.py" not in str(fake.calls[0].messages)


async def test_repo_preflight_before_inference(monkeypatch: pytest.MonkeyPatch):
    async def missing() -> None:
        raise runner.sandbox.SandboxError("offline")

    monkeypatch.setattr(runner.sandbox, "preflight", missing)
    with pytest.raises(runner.sandbox.SandboxError, match="offline"):
        await runner.evaluate("mock", lambda row: None, suite="repo")
    with pytest.raises(RuntimeError, match="Raw answers"):
        await runner.evaluate("mock", lambda row: None, suite="repo", variants=("raw",))
