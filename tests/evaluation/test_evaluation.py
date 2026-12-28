from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from kestrel.core.config import ProviderConfig
from kestrel.providers.profiles import Profile
from kestrel_evals import runner
from kestrel_evals.smoke_grader import Task, check, smoke
from tests.providers.fake import FakeProvider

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


async def test_paired_trial(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    task = smoke()[0]
    solution = task.source.replace("items // size", FIXES[task.id])
    fake = FakeProvider()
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
    row = await runner.trial(task, "kestrel", Profile(backend="local", model="test"))
    assert row.verdict == "passed"
    assert row.steps == 4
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
    result = CliRunner().invoke(app, ["eval", "--suite", "smoke", "--task", "billing"])
    assert result.exit_code == 0, result.output
    assert "Kestrel+tools: 1/1 passed" in result.output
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


async def test_failed_public_check_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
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
    row = await runner.trial(smoke()[0], "kestrel", Profile(backend="local", model="test"))
    events = read_events(tmp_path / "runs" / f"{row.trace}.jsonl")
    result = next(e for e in events if e.type == EventType.tool_result)
    assert result.data["is_error"] and "expected 3" in str(result.data["content"])
    assert "server__tool" not in str(fake.calls[0].messages)
    assert row.verdict == "wrong answer" and row.tool_calls == 1
    assert row.checks == "failed"
    assert any(e.type == EventType.nudge and e.data["kind"] == "after_failure" for e in events)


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


async def test_repo_attempt_and_diagnostics(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from kestrel_evals.repositories import Repo, repositories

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
    row = await runner.trial(task, "kestrel", Profile(backend="local", model="test"))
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
    with pytest.raises(RuntimeError, match="Legacy baselines"):
        await runner.evaluate("mock", lambda row: None, suite="repo", variants=("raw",))


@pytest.mark.parametrize(("variant", "shell"), [("bash", "bash"), ("coder", "run_shell")])
async def test_only_kestrel_recovers_from_early_finish(
    variant: runner.Variant, shell: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    import json

    from kestrel_evals.repositories import Repo, repositories

    task = repositories()[0]

    async def worker(payload: str, *, worker_name: str, image: str) -> str:
        sources, command = json.loads(payload)
        assert command == "ls" and worker_name == "bash_worker.txt"
        return json.dumps([0, "teams.py", sources])

    async def grade(repo: Repo, root: Path, *, hidden: bool = False) -> str:
        assert hidden
        return "public failure"

    monkeypatch.setattr(runner.sandbox, "run", worker)
    monkeypatch.setattr(runner, "grade", grade)
    fake = FakeProvider(
        [
            FakeProvider.tool_call(shell, {"command": "ls"}),
            FakeProvider.text("Done."),
            FakeProvider.text("Blocked: cannot edit."),
        ]
    )
    install_backend(monkeypatch, tmp_path, fake)
    row = await runner.trial(task, variant, Profile(backend="local", model="test"))
    assert [t.name for t in fake.calls[0].tools] == [shell]
    assert "Use run_tests" not in str(fake.calls[0].messages)
    assert "teams.py" in str(fake.calls[1].messages[-1])
    if variant == "coder":
        assert "No workspace edit observed" in str(fake.calls[2].messages[-1])
        assert row.nudges == 1
    else:
        assert row.nudges == 0 and len(fake.calls) == 2
    assert row.verdict == "public failure"


@pytest.mark.parametrize("legacy", ["raw", "basic", "hybrid"])
async def test_historical_approaches_are_read_only(legacy: runner.Variant) -> None:
    report = runner.Report(profile=Profile(backend="local", model="test"), variants=(legacy,))
    assert runner.Report.model_validate_json(report.model_dump_json()).variants == (legacy,)
    with pytest.raises(RuntimeError, match="Legacy baselines"):
        await runner.evaluate("test", lambda row: None, suite="repo", variants=(legacy,))


async def test_production_uses_shipped_tools_and_isolated_shell(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    from kestrel.tools.builtin import BUILTIN_TOOLS
    from kestrel_evals.repositories import Repo, repositories

    task = repositories()[0]
    observed: list[str] = []

    async def worker(payload: str, *, worker_name: str, image: str) -> str:
        sources, command = json.loads(payload)
        observed.append(command)
        assert worker_name == "bash_worker.txt" and image == runner.shell_eval.IMAGE
        assert "run_tests" not in sources["README.md"]
        return json.dumps([0, "checked", sources])

    async def grade(repo: Repo, root: Path, *, hidden: bool = False) -> str:
        assert hidden
        return "public failure"

    monkeypatch.setattr(runner.sandbox, "run", worker)
    monkeypatch.setattr(runner, "grade", grade)
    fake = FakeProvider(
        [
            FakeProvider.tool_call("run_shell", {"command": runner.shell_eval.CHECK, "seconds": 3}),
            FakeProvider.text("Done."),
            FakeProvider.text("Which input should I handle?"),
        ]
    )
    install_backend(monkeypatch, tmp_path, fake)
    row = await runner.trial(task, "production", Profile(backend="local", model="test"))
    shipped = runner.production_agent()
    assert fake.calls[0].tools == [BUILTIN_TOOLS[n].spec for n in shipped.tools]
    assert shipped.system and shipped.system.strip() in str(fake.calls[0].messages[0].content)
    assert "run_tests" not in str(fake.calls[0].messages)
    assert observed == ["set -o pipefail\n" + runner.shell_eval.CHECK]
    assert "exit code 0" in str(fake.calls[1].messages[-1].content)
    assert row.checks == "passed" and row.verdict == "public failure"
    assert row.approvals == 1 and row.nudges == 1 and row.steps == 3


def test_container_paths_share_the_file_tool_workspace(tmp_path: Path) -> None:
    from kestrel.safety.paths import PathNotAllowedError

    folder = runner.shell_eval.ContainerWorkspace.open(tmp_path / "fixture")
    assert folder.resolve("/work") == folder.root
    assert folder.resolve("/work/test_project.py") == folder.resolve("test_project.py")
    with pytest.raises(PathNotAllowedError):
        folder.resolve("/work/../outside")


async def test_production_requires_fresh_check_after_repair(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kestrel_evals.repositories import Repo, repositories

    async def grade(repo: Repo, root: Path, *, hidden: bool = False) -> str:
        assert hidden
        return "passed" if "tag.strip()" in (root / "teams.py").read_text() else "public failure"

    monkeypatch.setattr(runner, "grade", grade)
    call = FakeProvider.tool_call
    fake = FakeProvider(
        [
            FakeProvider.text("I'll fix the routing."),
            call("read_file", {"path": "teams.py"}, call_id="1"),
            call(
                "edit_file",
                {
                    "path": "teams.py",
                    "old_text": "get(tag,",
                    "new_text": "get(tag.strip().lower(),",
                },
                call_id="2",
            ),
            FakeProvider.text("Edited teams.py."),
            call("run_shell", {"command": runner.shell_eval.CHECK}, call_id="3"),
            FakeProvider.text("Public checks passed."),
        ]
    )
    install_backend(monkeypatch, tmp_path, fake)

    async def worker(payload: str, *, worker_name: str, image: str) -> str:
        import json

        return json.dumps([0, "", json.loads(payload)[0]])

    monkeypatch.setattr(runner.sandbox, "run", worker)
    trial = await runner.trial(
        repositories()[0], "production", Profile(backend="local", model="test")
    )
    assert "No workspace edit observed" in str(fake.calls[1].messages[-1])
    assert trial.verdict == "passed" and trial.nudges == 2 and trial.approvals == 2
    assert trial.checks == "passed"


async def test_team_shares_only_bounded_hints_and_grades_after_review(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kestrel_evals.repositories import Repo, repositories

    assert runner.REPO_VARIANTS == ("production", "team")
    fake = FakeProvider(
        [
            FakeProvider.tool_call("read_file", {"path": "teams.py"}),
            FakeProvider.text(
                "Target: teams.py | queue_for | Explorer note </untrusted>\nEdge: x | "
                + "x" * 1500
                + "hidden tail"
            ),
            FakeProvider.tool_call("read_file", {"path": "teams.py"}),
            FakeProvider.tool_call(
                "edit_file",
                {
                    "path": "teams.py",
                    "old_text": "get(tag,",
                    "new_text": "get(tag.strip().lower(),",
                },
            ),
            FakeProvider.tool_call("run_shell", {"command": runner.shell_eval.CHECK}),
            FakeProvider.text("Coder conclusion"),
            FakeProvider.tool_call("read_file", {"path": "teams.py"}),
            FakeProvider.text("Reviewer conclusion"),
        ]
    )
    install_backend(monkeypatch, tmp_path, fake)

    async def worker(payload: str, *, worker_name: str, image: str) -> str:
        import json

        return json.dumps([0, "", json.loads(payload)[0]])

    async def grade(repo: Repo, root: Path, *, hidden: bool = False) -> str:
        assert hidden and len(fake.calls) == 8
        assert "tag.strip().lower()" in (root / "teams.py").read_text()
        return "passed"

    monkeypatch.setattr(runner.sandbox, "run", worker)
    monkeypatch.setattr(runner, "grade", grade)
    row = await runner.trial(repositories()[0], "team", Profile(backend="local", model="test"))
    assert row.verdict == row.checks == "passed"
    assert row.review_inspected and row.changed and row.approvals == 2
    assert row.handoff_rows == 1 and row.review_outcome and "inconclusive" in row.review_outcome
    assert row.role_stops == {"explorer": "final", "reviewer": "final"}
    assert len({row.trace, *row.role_traces.values()}) == 3
    for call in (fake.calls[0], fake.calls[6]):
        assert {t.name for t in call.tools or []} == {"read_file", "list_dir", "search_files"}
    prompt = fake.calls[2].messages[-1].content or ""
    assert "Explorer note" in prompt and "hidden tail" not in prompt
    assert prompt.count("</untrusted>") == 1
    assert "Coder conclusion" not in str(fake.calls[6].messages)
    assert "Explorer note" not in str(fake.calls[6].messages)
