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

from .baselines import baseline
from .grading import Task, check, smoke

type Variant = Literal["raw", "basic", "kestrel", "kestrel-countdown"]
VARIANTS: tuple[Variant, ...] = ("raw", "basic", "kestrel")
BACKEND = BUILTIN_PROVIDERS["ollama"]
TOOLS = ["read_file", "edit_file"]
LIMITS = Limits(max_steps=10, max_wall_seconds=120)


def coding_instructions() -> str:
    """Use the packaged coder's file-editing instructions, excluding repository discovery."""
    source = files("kestrel.agents").joinpath("builtin/coder.yaml").read_text("utf8")
    prompt = parse_agent(source, "builtin/coder.yaml").system
    assert prompt
    return prompt.partition("\n\n")[0]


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
            elif event.type == EventType.tool_result and event.data.get("unchanged"):
                self.unchanged += 1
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


def public_tool(task: Task, root: Path) -> Tool:
    """Expose only the public cases through the agent tool registry."""

    @tool()
    def run_tests() -> str:
        """Run public examples for solution.py."""
        diagnostic = check(task, root)
        if diagnostic != "passed":
            raise OutsideError(diagnostic)
        return diagnostic

    return run_tests


async def agent(task: Task, root: Path, profile: Profile, row: Trial, limits: Limits) -> None:
    """Use the production runtime with a fixed isolated tool set."""

    async def known(name: str, config: ProviderConfig, model: str, cache: ProfileCache) -> Profile:
        return profile

    config = AgentConfig(
        name="eval",
        tools=TOOLS,
        permissions={"edit_file": "allow"},
        system=coding_instructions(),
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
    task: Task,
    variant: Variant,
    profile: Profile,
    *,
    limits: Limits = LIMITS,
    on_cancel: Callable[[Trial], None] | None = None,
) -> Trial:
    """Grade a single attempt in a disposable workspace."""
    row = Trial(task=task.id, variant=variant)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "work"
        root.mkdir()
        (root / "solution.py").write_text(task.source, encoding="utf8")
        start = time.monotonic()
        try:
            async with asyncio.timeout(limits.max_wall_seconds):
                if variant in ("kestrel", "kestrel-countdown"):
                    await agent(task, root, profile, row, limits)
                else:
                    async with open_provider("ollama", BACKEND) as provider:
                        row.trace = new_run_id()
                        registry = None
                        if variant == "basic":
                            registry = ToolRegistry(
                                [*(BUILTIN_TOOLS[t] for t in TOOLS), public_tool(task, root)],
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
                        )
            if row.verdict == "pending":
                row.verdict = check(task, root, hidden=True)
        except asyncio.CancelledError:
            row.verdict = row.stop = "cancelled"
            raise
        except TimeoutError:
            row.verdict = "timeout"
            row.stop = "timeout"
        except ProviderError:
            row.verdict = "infrastructure error"
        finally:
            row.seconds = round(time.monotonic() - start, 2)
            row.collect()
            if row.stop == "cancelled" and on_cancel:
                on_cancel(row)
    return row


async def evaluate(
    model: str,
    progress: Callable[[Trial], None],
    task_id: str | None = None,
    *,
    variants: tuple[Variant, ...] = VARIANTS,
    limits: Limits = LIMITS,
) -> tuple[Report, Path]:
    """Run a complete paired comparison or a single named task."""
    tasks = [task for task in smoke() if task_id is None or task.id == task_id]
    if not tasks:
        raise RuntimeError(f"Unknown smoke task: {task_id}")
    profile = await probe("ollama", BACKEND.base_url, model)
    if profile.native_tools is False:
        raise RuntimeError(f"{model} lacks native tool support.")
    report = await asyncio.to_thread(_report, profile, variants)
    report.limits = limits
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
                raise RuntimeError(f"Backend error. Incomplete results in {path}")
    return report, path


def _report(profile: Profile, variants: tuple[Variant, ...]) -> Report:
    package = Path(__file__).resolve().parents[1]
    digest = hashlib.sha256()
    for source in sorted(package.rglob("*.py")):
        digest.update(str(source.relative_to(package)).encode())
        digest.update(source.read_bytes())
    return Report(
        profile=profile,
        revision=revision(),
        variants=variants,
        source_hash=digest.hexdigest(),
        suite_hash=hashlib.sha256(Path(__file__).with_name("smoke.yaml").read_bytes()).hexdigest(),
    )
