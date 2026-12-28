"""Sequential paired local trials. Only the evaluator can access hidden examples."""

import asyncio
import hashlib
import json
import os
import tempfile
import time
from collections.abc import Callable
from importlib.resources import files
from pathlib import Path

import yaml

from kestrel.agents.loader import load_builtin
from kestrel.agents.schema import AgentConfig, Limits
from kestrel.core.config import BUILTIN_PROVIDERS, ProviderConfig, default_data_dir
from kestrel.core.events import new_run_id
from kestrel.core.types import (
    ConfirmAnswer,
    Event,
    ProviderError,
    RunResult,
    StopReason,
    ToolCall,
    ToolSpec,
)
from kestrel.providers.openai_compat import open_provider
from kestrel.providers.profiles import Profile, ProfileCache, probe
from kestrel.reliability.handoff import checklist
from kestrel.reliability.progress import Progress
from kestrel.runtime import execute
from kestrel.safety.paths import Workspace
from kestrel.team import Handoff
from kestrel.tools.registry import OutsideError, Tool, tool

from . import sandbox, shell_eval
from .reports import (
    LIMITS,
    REPO_TOOLS,
    REPO_VARIANTS,
    TOOLS,
    VARIANTS,
    Report,
    Suite,
    Trial,
    Variant,
    new_report,
)
from .repositories import Repo, grade, repositories
from .smoke_grader import Task, check, smoke

SUPPORTED = {*REPO_VARIANTS, "kestrel"}


def production_agent() -> AgentConfig:
    """Ignore user overrides and fail closed if the shipped tool set changes."""
    config = load_builtin("coder")
    if (
        config.tools != ["read_file", "edit_file", "write_file", "search_files", "run_shell"]
        or config.mcp
    ):
        raise ValueError("Review the isolated coder adapter for the new tool set.")
    return config


BACKEND = BUILTIN_PROVIDERS["ollama"]


def selection(suite: Suite, task_id: str | None) -> list[Task | Repo]:
    """Reserve holdout tasks for an explicit request."""
    tasks: list[Task | Repo] = []
    if suite == "smoke":
        tasks.extend(smoke())
    elif suite in ("repo", "holdout"):
        tasks.extend(t for t in repositories() if t.holdout == (suite == "holdout"))
    elif suite == "handoff":
        tasks = [
            t
            for t in selection("extended", None)
            if t.id in {"unique", "intervals", "duration", "tax", "labels"}
        ]
    elif suite == "extended":
        tasks.extend(t for t in repositories() if not t.holdout)
        data = files(__package__).joinpath("tasks", "extended.yaml").read_text("utf8")
        tasks.extend(Repo.model_validate(item) for item in yaml.safe_load(data))
    else:
        raise RuntimeError("Choose smoke, repo, extended, handoff or holdout.")
    if task_id:
        tasks = [t for t in tasks if t.id == task_id]
        if not tasks:
            raise RuntimeError(f"Unknown {suite} task: {task_id}")
    return tasks


def coding_instructions(repo: bool = False) -> str:
    """Structured tool instructions for the smoke suite and older comparisons."""
    return (
        "Read the target with read_file. Apply the smallest correct fix with edit_file. "
        "Run run_tests to verify it. Inspect failures before editing again. "
        "Report only observed results."
        + (" Use list_dir and search_files to locate unknown files." if repo else "")
    )


def public_tool(task: Task | Repo, root: Path) -> Tool:
    """Expose only the public cases through the agent tool registry."""

    if isinstance(task, Task):

        @tool()
        def run_tests() -> str:
            """Run public examples for solution.py."""
            diagnostic = check(task, root)
            if diagnostic != "passed":
                raise OutsideError(diagnostic)
            return diagnostic

        return run_tests
    return repo_tool(task, root)


def repo_tool(task: Repo, root: Path) -> Tool:
    """Use the isolated runner for the visible project checks."""

    @tool(timeout=20)
    async def run_tests() -> str:
        """Run the public checks in this workspace."""
        diagnostic = await grade(task, root)
        if diagnostic != "passed":
            raise OutsideError(diagnostic)
        return diagnostic

    return run_tests


async def agent(
    task: Task | Repo,
    root: Path,
    profile: Profile,
    row: Trial,
    limits: Limits,
    *,
    require_edit: bool = False,
) -> None:
    """Use the production runtime with a fixed isolated tool set."""

    async def known(name: str, config: ProviderConfig, model: str, cache: ProfileCache) -> Profile:
        return profile

    config = AgentConfig(
        name="eval",
        tools=REPO_TOOLS if isinstance(task, Repo) else TOOLS,
        permissions={"edit_file": "allow"},
        system=coding_instructions(isinstance(task, Repo)),
        temperature=0,
        limits=limits,
    )

    instruction = task.instruction
    progress = None
    if row.variant in REPO_VARIANTS:
        if not isinstance(task, shell_eval.ProductionRepo):
            raise ValueError("Production requires an isolated repository.")
        shipped = production_agent()
        config = shipped.model_copy(
            update={"tools": shipped.tools[:-1], "temperature": 0.0, "limits": limits}
        )
        action = shell_eval.shell_tool(task, root)
        progress = Progress.for_task(instruction, shell_eval.CHECK)
        if require_edit:
            progress.requires_edit = True
            progress.inferred = False
    else:
        action = public_tool(task, root)
        if isinstance(task, Repo):
            progress = Progress(True, require_check=True)

    handoff = Handoff()
    workspace = (
        shell_eval.ContainerWorkspace.open(root)
        if row.variant in REPO_VARIANTS
        else Workspace.open(root)
    )

    async def inspect(role: str, request: str) -> RunResult | None:
        reader = load_builtin(role)
        if reader.mcp or set(reader.tools) != {"list_dir", "search_files", "read_file"}:
            raise ValueError("Benchmark inspection must be read-only.")

        def record(event: Event) -> None:
            row.role_traces[role] = event.run_id
            if role == "reviewer":
                handoff.reviewing(event)

        started = time.monotonic()
        try:
            async with asyncio.timeout(60):
                outcome = await execute(
                    request,
                    agent=reader,
                    workspace=workspace,
                    provider_name="ollama",
                    provider_config=BACKEND,
                    open_provider=open_provider,
                    model=profile.model,
                    env=dict(os.environ),
                    profile=profile,
                    cache=ProfileCache(root.parent / "profiles.json"),
                    load_profile=known,
                    on_event=record,
                )
        except TimeoutError:
            row.role_stops[role] = "timeout"
            return None
        finally:
            row.role_seconds[role] = round(time.monotonic() - started, 2)
        assert outcome
        row.role_stops[role] = outcome.stopped_reason.value
        if outcome.stopped_reason == StopReason.error:
            row.verdict = "infrastructure error"
        return outcome

    def track(event: Event) -> None:
        if row.variant == "team":
            handoff.coding(event)
        row.trace = event.run_id
        row.steps = event.step

    async def confirm(call: ToolCall, spec: ToolSpec) -> ConfirmAnswer:
        if row.variant in REPO_VARIANTS and call.name in {"run_shell", "write_file", "edit_file"}:
            row.approvals += 1
            return "yes"
        return "no"

    explorer = None
    if row.variant == "team":
        explorer = await inspect("explorer", instruction)
        if explorer and explorer.stopped_reason == StopReason.final:
            row.handoff_rows = len(checklist(explorer.answer or ""))
        if row.verdict != "pending":
            return
    started = time.monotonic()
    async with asyncio.timeout(limits.max_wall_seconds):
        result = await execute(
            confirm=confirm,
            on_event=track,
            progress=progress,
            task=instruction,
            explorer=explorer,
            agent=config,
            workspace=workspace,
            provider_name="ollama",
            provider_config=BACKEND,
            open_provider=open_provider,
            model=profile.model,
            env=dict(os.environ),
            profile=profile,
            cache=ProfileCache(root.parent / "profiles.json"),
            load_profile=known,
            extra_tools=lambda bus: [action],
        )
    row.role_seconds["coder"] = round(time.monotonic() - started, 2)
    assert result
    row.trace = result.run_id
    row.steps = result.steps
    row.stop = result.stopped_reason.value
    if row.variant == "team" and result.stopped_reason == StopReason.final:
        review = await inspect("reviewer", handoff.request(task.instruction))
        if review and review.stopped_reason == StopReason.final:
            row.review_outcome = review.answer
        row.review_inspected = handoff.inspected
    if result.stopped_reason == StopReason.error:
        row.verdict = "infrastructure error"


async def trial(
    task: Task | Repo,
    variant: Variant,
    profile: Profile,
    *,
    limits: Limits = LIMITS,
    require_edit: bool = False,
    on_cancel: Callable[[Trial], None] | None = None,
) -> Trial:
    """Grade a single attempt in a disposable workspace."""
    if variant not in SUPPORTED or (isinstance(task, Task) and variant != "kestrel"):
        raise ValueError("Unsupported approach for this suite.")
    if variant in REPO_VARIANTS:
        task = shell_eval.ProductionRepo.model_validate(task, from_attributes=True)
    row = Trial(task=task.id, variant=variant, checks="unchecked")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "work"
        root.mkdir()
        initial = task.workspace() if isinstance(task, Repo) else {"solution.py": task.source}
        for name, text in initial.items():
            (root / name).write_text(text, encoding="utf8")
        start = time.monotonic()
        try:
            await agent(task, root, profile, row, limits, require_edit=require_edit)
            if row.verdict == "pending":
                if isinstance(task, Repo):
                    row.verdict = await grade(task, root, hidden=True)
                    row.diagnosis = row.verdict
                else:
                    row.verdict = check(task, root, hidden=True)
                    row.diagnosis = row.verdict
                    if row.verdict == "wrong answer":
                        row.diagnosis = (
                            "hidden failure" if check(task, root) == "passed" else "public failure"
                        )
                row.changed = any(
                    (root / n).is_symlink()
                    or not (root / n).is_file()
                    or (root / n).read_bytes() != v.encode()
                    for n, v in (task.files if isinstance(task, Repo) else initial).items()
                )
                if row.verdict in ("public failure", "wrong answer") and not row.changed:
                    row.diagnosis = "no change"
        except asyncio.CancelledError:
            row.verdict = row.stop = "cancelled"
            raise
        except TimeoutError:
            row.verdict = "timeout"
            row.stop = "timeout"
        except (ProviderError, sandbox.SandboxError):
            row.verdict = "infrastructure error"
        finally:
            row.seconds = round(time.monotonic() - start, 2)
            row.collect()
            row.diagnosis = row.diagnosis or row.verdict
            if row.stop == "cancelled" and on_cancel:
                on_cancel(row)
    return row


async def evaluate(
    model: str,
    progress: Callable[[Trial], None],
    task_id: str | None = None,
    *,
    suite: Suite = "smoke",
    variants: tuple[Variant, ...] | None = None,
    require_edit: bool = False,
    limits: Limits = LIMITS,
) -> tuple[Report, Path]:
    """Run a complete paired comparison or a single named task."""
    tasks = selection(suite, task_id)
    if variants is None:
        variants = VARIANTS if suite == "smoke" else REPO_VARIANTS
    if require_edit and not set(variants).intersection(REPO_VARIANTS):
        raise ValueError("--require-edit needs a production trial.")
    if not set(variants).issubset(SUPPORTED):
        raise RuntimeError("Legacy baselines are supported only in historical reports.")
    if not variants or len(set(variants)) != len(variants):
        raise RuntimeError("Choose distinct variants.")
    if suite != "smoke":
        await sandbox.preflight()
    if set(REPO_VARIANTS).intersection(variants):
        if suite == "smoke":
            raise RuntimeError("Shell comparisons require repository tasks.")
        probe_output = await sandbox.run(
            json.dumps([{}, "bash --version"]),
            worker_name="bash_worker.txt",
            image=shell_eval.IMAGE,
        )
        if not probe_output:
            raise RuntimeError("Bash sandbox unavailable.")
    profile = await probe("ollama", BACKEND.base_url, model)
    if profile.native_tools is False:
        raise RuntimeError(f"{model} lacks native tool support.")
    report = await asyncio.to_thread(new_report, profile, variants)
    report.limits = limits
    report.require_edit = require_edit
    report.suite = suite
    report.tasks = [t.id for t in tasks]
    if suite != "smoke":
        report.agent_tools = (
            production_agent().tools
            if set(variants).intersection(REPO_VARIANTS)
            else [*REPO_TOOLS, "run_tests"]
        )
        report.image = sandbox.IMAGE
        if set(REPO_VARIANTS).intersection(variants):
            report.shell_image = shell_eval.IMAGE
            for variant in variants:
                report.tools_by_variant[variant] = {
                    "kestrel": [*REPO_TOOLS, "run_tests"],
                    "production": production_agent().tools,
                    "team": [*production_agent().tools, "list_dir"],
                }.get(variant, report.agent_tools)
        report.suite_hash = hashlib.sha256(
            b"".join(
                files(__package__).joinpath(name).read_bytes()
                for name in (
                    "tasks/repos.yaml",
                    *(["tasks/extended.yaml"] if suite in ("extended", "handoff") else []),
                    "workers/worker.txt",
                    "repositories.py",
                    "sandbox.py",
                )
            )
        ).hexdigest()
    path = default_data_dir(os.environ) / "evals" / f"{new_run_id()}.json"
    path.parent.mkdir(parents=True, exist_ok=True)

    def save(row: Trial) -> None:
        report.trials.append(row)
        partial = path.with_suffix(".tmp")
        partial.write_text(report.model_dump_json(indent=2), encoding="utf8")
        partial.replace(path)
        progress(row)

    for index, task in enumerate(tasks):
        order = variants[::-1] if index % 2 and set(variants) == set(REPO_VARIANTS) else variants
        for variant in order:
            row = await trial(
                task, variant, profile, limits=limits, require_edit=require_edit, on_cancel=save
            )
            save(row)
            if row.verdict == "infrastructure error":
                raise RuntimeError(f"Backend or sandbox error. Incomplete results in {path}")
    return report, path
