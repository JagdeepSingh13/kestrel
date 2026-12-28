"""Saved report schema, trace measurements and source provenance."""

import hashlib
import json
import os
import subprocess
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from kestrel.__about__ import __version__
from kestrel.agents.schema import Limits
from kestrel.core.events import read_events, runs_dir
from kestrel.core.types import EventType
from kestrel.providers.profiles import Profile

from . import shell_eval

# Keep retired identifiers readable in reports from previous releases.
type Variant = Literal["raw", "basic", "kestrel", "bash", "hybrid", "coder", "production", "team"]
VARIANTS: tuple[Variant, ...] = ("kestrel",)
REPO_VARIANTS: tuple[Variant, ...] = ("production", "team")
TOOLS = ["read_file", "edit_file"]
LIMITS = Limits(max_steps=10, max_wall_seconds=120)


REPO_TOOLS = [*TOOLS, "search_files", "list_dir"]
type Suite = Literal["smoke", "repo", "extended", "handoff", "holdout"]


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
    approvals: int = 0
    patch_calls: int = 0
    skipped_commands: int = 0
    reused_reads: int = 0
    destructive_edits: int = 0
    tool_errors: int = 0
    failed_checks: int = 0
    nudges: int = 0
    repairs: int = 0
    diagnosis: str = ""
    role_traces: dict[str, str] = {}
    role_seconds: dict[str, float] = {}
    role_stops: dict[str, str] = {}
    review_inspected: bool = False
    handoff_rows: int = 0
    review_outcome: str | None = None
    changed: bool | None = None

    def collect(self) -> None:
        """Measure recorded requests, including interrupted trials."""
        if not self.trace:
            return
        log = runs_dir(os.environ) / f"{self.trace}.jsonl"
        if not log.exists():
            return
        public_step = None
        for event in read_events(log):
            if event.type == EventType.loop_warning and event.data.get("signal") == "shell_guard":
                self.skipped_commands += 1
            if event.type == EventType.progress:
                self.reused_reads += int(bool(event.data.get("read_reused")))
                if isinstance(count := event.data.get("destructive_edits"), int):
                    self.destructive_edits += count
            if event.type == EventType.model_request:
                self.model_calls += 1
                if not self.prompt_hash:
                    self.prompt_hash = hashlib.sha256(
                        json.dumps(event.data.get("messages"), sort_keys=True).encode()
                    ).hexdigest()
            elif event.type == EventType.tool_call:
                self.tool_calls += 1
                args = event.data.get("arguments")
                if (
                    self.variant in REPO_VARIANTS
                    and event.data.get("name") == "run_shell"
                    and isinstance(args, dict)
                    and args.get("command") == shell_eval.CHECK
                ):
                    public_step = event.step
                if event.data.get("name") == "run_tests":
                    self.checks = "unchecked"
            elif event.type == EventType.nudge:
                self.nudges += 1
            elif event.type == EventType.repair:
                self.repairs += 1
            elif event.type == EventType.tool_result:
                failed = bool(event.data.get("is_error"))
                self.tool_errors += int(failed)
                self.unchanged += int(bool(event.data.get("unchanged")))
                if event.data.get("name") == "run_tests" or public_step == event.step:
                    self.failed_checks += int(failed)
                    self.checks = "failed" if failed else "passed"
                elif (
                    self.variant not in REPO_VARIANTS
                    and event.data.get("name") == "edit_file"
                    and not failed
                ):
                    self.edits += 1
                    self.checks = "unchecked"
            elif event.type == EventType.progress and self.variant in REPO_VARIANTS:
                if event.data.get("changed"):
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
    repo = Path(__file__).resolve().parents[2]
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
    require_edit: bool = False
    trials: list[Trial] = []


def new_report(profile: Profile, variants: tuple[Variant, ...]) -> Report:
    import kestrel

    package = Path(kestrel.__file__).resolve().parent
    suite = Path(__file__).resolve().parent
    digest = hashlib.sha256()
    for source in sorted(
        [
            *package.rglob("*.py"),
            *(package / "agents" / "builtin").glob("*.yaml"),
            *suite.glob("*.py"),
            suite / "workers" / "worker.txt",
            suite / "workers" / "bash_worker.txt",
        ]
    ):
        digest.update(
            (
                source.relative_to(package)
                if source.is_relative_to(package)
                else Path("evals") / source.name
            )
            .as_posix()
            .encode()
        )
        digest.update(source.read_bytes())
    return Report(
        profile=profile,
        revision=revision(),
        variants=variants,
        source_hash=digest.hexdigest(),
        suite_hash=hashlib.sha256((suite / "tasks" / "smoke.yaml").read_bytes()).hexdigest(),
    )
