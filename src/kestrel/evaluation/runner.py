"""Sequential paired local trials. Only the evaluator can access hidden examples."""

import asyncio
import hashlib
import json
import os
import subprocess
import tempfile
import time
from collections.abc import Callable
from importlib.resources import files
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from kestrel.__about__ import __version__
from kestrel.agents.loader import parse_agent
from kestrel.agents.schema import AgentConfig, Limits
from kestrel.core.config import BUILTIN_PROVIDERS, ProviderConfig, default_data_dir
from kestrel.core.events import new_run_id, read_events, runs_dir
from kestrel.core.types import Event, EventType, ProviderError, StopReason
from kestrel.providers.factory import open_provider
from kestrel.providers.profiles import Profile, ProfileCache, probe
from kestrel.runtime import execute
from kestrel.safety.paths import Workspace
from kestrel.tools.builtin import BUILTIN_TOOLS
from kestrel.tools.registry import OutsideError, Tool, ToolContext, ToolRegistry, tool

from . import sandbox, shell_eval
from .baselines import baseline
from .grading import Task, check, smoke
from .repositories import Repo, grade, repositories

type Variant = Literal["raw", "basic", "kestrel", "kestrel-countdown", "bash", "hybrid"]
VARIANTS: tuple[Variant, ...] = ("raw", "basic", "kestrel")
BACKEND = BUILTIN_PROVIDERS["ollama"]
TOOLS = ["read_file", "edit_file"]
LIMITS = Limits(max_steps=10, max_wall_seconds=120)


REPO_TOOLS = [*TOOLS, "repo_map", "search_files", "list_dir"]
type Suite = Literal["smoke", "repo", "holdout"]


def selection(suite: Suite, task_id: str | None) -> list[Task | Repo]:
    """Reserve holdout tasks for an explicit request."""
    tasks: list[Task | Repo] = []
    if suite == "smoke":
        tasks.extend(smoke())
    elif suite in ("repo", "holdout"):
        tasks.extend(t for t in repositories() if t.holdout == (suite == "holdout"))
    else:
        raise RuntimeError("Choose smoke, repo or holdout.")
    if task_id:
        tasks = [t for t in tasks if t.id == task_id]
        if not tasks:
            raise RuntimeError(f"Unknown {suite} task: {task_id}")
    return tasks


def coding_instructions(repo: bool = False) -> str:
    """Use the packaged coder's file-editing instructions, excluding repository discovery."""
    source = files("kestrel.agents").joinpath("builtin/coder.yaml").read_text("utf8")
    prompt = parse_agent(source, "builtin/coder.yaml").system
    assert prompt
    return prompt if repo else prompt.partition("\n\n")[0]


class Trial(BaseModel):
    task: str
    variant: Variant
    verdict: str = "pending"
    steps: int = 0
    seconds: float = 0
    trace: str | None = None
    stop: str = ""
    model_calls: int = 0
    tool_calls: int = 0
    tokens: int = 0
    prompt_hash: str = ""
    unchanged: int = 0
    checks: str | None = None
    edits: int = 0
    tool_errors: int = 0
    failed_checks: int = 0
    nudges: int = 0
    repairs: int = 0
    diagnosis: str = ""

    def collect(self) -> None:
        """Measure recorded requests, including interrupted trials."""
        if not self.trace:
            return
        log = runs_dir(os.environ) / f"{self.trace}.jsonl"
        if not log.exists():
            return
        for event in read_events(log):
            if event.type == EventType.model_request:
                self.model_calls += 1
                if not self.prompt_hash:
                    self.prompt_hash = hashlib.sha256(
                        json.dumps(event.data.get("messages"), sort_keys=True).encode()
                    ).hexdigest()
            elif event.type == EventType.tool_call:
                self.tool_calls += 1
            elif event.type == EventType.nudge:
                self.nudges += 1
            elif event.type == EventType.repair:
                self.repairs += 1
            elif event.type == EventType.tool_result:
                failed = bool(event.data.get("is_error"))
                self.tool_errors += int(failed)
                self.unchanged += int(bool(event.data.get("unchanged")))
                if event.data.get("name") == "run_tests":
                    self.failed_checks += int(failed)
                    self.checks = "failed" if failed else "passed"
                elif event.data.get("name") == "edit_file" and not failed:
                    self.edits += 1
                    self.checks = "unchecked"
            elif event.type == EventType.run_end:
                if isinstance(checks := event.data.get("checks"), str):
                    self.checks = checks
                for key in ("prompt_tokens", "completion_tokens"):
                    count = event.data.get(key)
                    if isinstance(count, int):
                        self.tokens += count


def revision() -> str:
    """Identify an editable source checkout without inspecting the user's project."""
    repo = Path(__file__).resolve().parents[3]
    if not (repo / ".git").exists() or not (repo / "src/kestrel").is_dir():
        return "installed"

    def git(*args: str) -> str:
        return subprocess.check_output(
            ["git", "--no-optional-locks", *args],
            cwd=repo,
            text=True,
            timeout=3,
            stderr=subprocess.DEVNULL,
        ).strip()

    try:
        return git("rev-parse", "HEAD") + ("-dirty" if git("status", "--porcelain") else "")
    except (OSError, subprocess.SubprocessError):
        return "unknown"


class Report(BaseModel):
    suite: Suite = "smoke"
    shell_image: str | None = None
    tools_by_variant: dict[str, list[str]] = {}
    image: str | None = None
    tasks: list[str] = []
    version: str = __version__
    profile: Profile
    revision: str = ""
    suite_hash: str = ""
    source_hash: str = ""
    thinking: bool = False
    variants: tuple[Variant, ...] = VARIANTS
    agent_tools: list[str] = [*TOOLS, "run_tests"]
    limits: Limits = LIMITS
    temperature: float = 0
    trials: list[Trial] = []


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
    task: Task | Repo, root: Path, profile: Profile, row: Trial, limits: Limits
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

    def track(event: Event) -> None:
        row.trace = event.run_id
        row.steps = event.step

    result = await execute(
        on_event=track,
        coding_last_turn=row.variant == "kestrel",
        task=task.instruction,
        agent=config,
        workspace=Workspace.open(root),
        provider_name="ollama",
        provider_config=BACKEND,
        open_provider=open_provider,
        model=profile.model,
        env=dict(os.environ),
        profile=profile,
        cache=ProfileCache(root.parent / "profiles.json"),
        load_profile=known,
        extra_tools=lambda bus: [public_tool(task, root)],
    )
    assert result
    row.trace = result.run_id
    row.steps = result.steps
    row.stop = result.stopped_reason.value
    if result.stopped_reason == StopReason.error:
        row.verdict = "infrastructure error"


async def trial(
    task: Task | Repo,
    variant: Variant,
    profile: Profile,
    *,
    limits: Limits = LIMITS,
    on_cancel: Callable[[Trial], None] | None = None,
) -> Trial:
    """Grade a single attempt in a disposable workspace."""
    row = Trial(task=task.id, variant=variant, checks="unchecked" if variant != "raw" else None)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "work"
        root.mkdir()
        initial = task.workspace() if isinstance(task, Repo) else {"solution.py": task.source}
        for name, text in initial.items():
            (root / name).write_text(text, encoding="utf8")
        tools = REPO_TOOLS if isinstance(task, Repo) else TOOLS
        start = time.monotonic()
        try:
            async with asyncio.timeout(limits.max_wall_seconds):
                if variant in ("kestrel", "kestrel-countdown"):
                    await agent(task, root, profile, row, limits)
                else:
                    async with open_provider("ollama", BACKEND) as provider:
                        row.trace = new_run_id()
                        registry = None
                        if variant in ("bash", "hybrid"):
                            assert isinstance(task, Repo)
                            specs = [shell_eval.shell_tool(task, root)]
                            if variant == "hybrid":
                                specs.append(BUILTIN_TOOLS["edit_file"])
                            registry = ToolRegistry(
                                specs, ToolContext(workspace=Workspace.open(root), env={})
                            )
                        if variant == "basic":
                            registry = ToolRegistry(
                                [*(BUILTIN_TOOLS[t] for t in tools), public_tool(task, root)],
                                ToolContext(workspace=Workspace.open(root), env={}),
                            )
                        row.steps, row.stop = await baseline(
                            task,
                            root,
                            provider,
                            profile.model,
                            registry,
                            limits.max_steps,
                            row.trace,
                            variant=variant,
                        )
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
                if row.verdict in ("public failure", "wrong answer") and all(
                    (root / n).read_text("utf8") == v for n, v in initial.items()
                ):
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
    limits: Limits = LIMITS,
) -> tuple[Report, Path]:
    """Run a complete paired comparison or a single named task."""
    tasks = selection(suite, task_id)
    if variants is None:
        variants = VARIANTS if suite == "smoke" else ("basic", "kestrel")
    if not variants or len(set(variants)) != len(variants):
        raise RuntimeError("Choose distinct variants.")
    if {"bash", "hybrid"}.intersection(variants):
        if suite == "smoke":
            raise RuntimeError("Shell comparisons require repository tasks.")
        probe_output = await sandbox.run(
            json.dumps([{}, "bash --version"]),
            worker_name="bash_worker.txt",
            image=shell_eval.IMAGE,
        )
        if not probe_output:
            raise RuntimeError("Bash sandbox unavailable.")
    if suite != "smoke":
        if "raw" in variants:
            raise RuntimeError("Raw answers only support single-file smoke tasks.")
        await sandbox.preflight()
    profile = await probe("ollama", BACKEND.base_url, model)
    if profile.native_tools is False:
        raise RuntimeError(f"{model} lacks native tool support.")
    report = await asyncio.to_thread(_report, profile, variants)
    report.limits = limits
    report.suite = suite
    report.tasks = [t.id for t in tasks]
    if suite != "smoke":
        report.agent_tools = [*REPO_TOOLS, "run_tests"]
        report.image = sandbox.IMAGE
        if {"bash", "hybrid"}.intersection(variants):
            report.shell_image = shell_eval.IMAGE
            for variant in variants:
                report.tools_by_variant[variant] = {
                    "bash": ["bash"],
                    "hybrid": ["bash", "edit_file"],
                }.get(variant, report.agent_tools)
        report.suite_hash = hashlib.sha256(
            b"".join(
                files(__package__).joinpath(name).read_bytes()
                for name in ("repos.yaml", "worker.txt", "repositories.py", "sandbox.py")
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

    for task in tasks:
        for variant in variants:
            row = await trial(task, variant, profile, limits=limits, on_cancel=save)
            save(row)
            if row.verdict == "infrastructure error":
                raise RuntimeError(f"Backend or sandbox error. Incomplete results in {path}")
    return report, path


def _report(profile: Profile, variants: tuple[Variant, ...]) -> Report:
    package = Path(__file__).resolve().parents[1]
    digest = hashlib.sha256()
    for source in sorted(
        [
            *package.rglob("*.py"),
            package / "evaluation/worker.txt",
            package / "evaluation/bash_worker.txt",
            package / "agents/builtin/coder.yaml",
        ]
    ):
        digest.update(str(source.relative_to(package)).encode())
        digest.update(source.read_bytes())
    return Report(
        profile=profile,
        revision=revision(),
        variants=variants,
        source_hash=digest.hexdigest(),
        suite_hash=hashlib.sha256(Path(__file__).with_name("smoke.yaml").read_bytes()).hexdigest(),
    )
