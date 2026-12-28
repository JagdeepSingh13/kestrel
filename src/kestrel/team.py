"""Local coding team with a fresh read-only review of the resulting workspace."""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from kestrel.agents.loader import load_builtin
from kestrel.core.context import wrap_untrusted
from kestrel.core.types import Event, EventType, RunResult, StopReason
from kestrel.ladder import OpenProvider
from kestrel.providers.openai_compat import open_provider as default_provider
from kestrel.runtime import run
from kestrel.safety.permissions import Confirm


@dataclass(frozen=True)
class TeamResult:
    coder: RunResult
    reviewer: RunResult | None
    inspected: bool = False
    explorer: RunResult | None = None

    @property
    def tokens(self) -> int:
        return sum(
            r.prompt_tokens + r.completion_tokens
            for r in (self.explorer, self.coder, self.reviewer)
            if r
        )


class Handoff:
    """Carry path hints across roles without forwarding the coder's conclusions."""

    def __init__(self) -> None:
        self.paths: dict[str, None] = {}
        self.inspected = False

    def coding(self, event: Event) -> None:
        if event.type == EventType.tool_call:
            args = event.data.get("arguments")
            if isinstance(args, dict) and isinstance(path := args.get("path"), str):
                self.paths[path] = None

    def reviewing(self, event: Event) -> None:
        if (
            event.type == EventType.tool_result
            and event.data.get("name") == "read_file"
            and not event.data.get("is_error")
        ):
            self.inspected = True

    def request(self, task: str) -> str:
        review = f"Review the current files for this original request:\n{task}"
        if self.paths:
            review += "\n" + wrap_untrusted("file hints", "\n".join(self.paths)[:1200])
        return review


async def run_team(
    task: str,
    *,
    workspace: str | Path,
    model: str,
    provider: str | None = None,
    confirm: Confirm | None = None,
    on_event: Callable[[str, Event], None] | None = None,
    open_provider: OpenProvider = default_provider,
) -> TeamResult:
    """Run shipped roles sequentially. Only the coder can request side effects."""
    handoff = Handoff()

    def coding(event: Event) -> None:
        handoff.coding(event)
        if on_event:
            on_event("coder", event)

    def reviewing(event: Event) -> None:
        handoff.reviewing(event)
        if on_event:
            on_event("reviewer", event)

    explorer = await run(
        task,
        workspace=workspace,
        model=model,
        provider=provider,
        agent=load_builtin("explorer"),
        open_provider=open_provider,
        on_event=(lambda event: on_event("explorer", event)) if on_event else None,
    )
    if explorer.stopped_reason in (StopReason.error, StopReason.cancelled):
        raise RuntimeError("Exploration interrupted before coding.")
    coder = await run(
        task,
        explorer=explorer,
        workspace=workspace,
        model=model,
        provider=provider,
        agent=load_builtin("coder"),
        confirm=confirm,
        on_event=coding,
        open_provider=open_provider,
    )
    if coder.stopped_reason != StopReason.final:
        return TeamResult(coder, None, explorer=explorer)
    reviewer = await run(
        handoff.request(task),
        workspace=workspace,
        model=model,
        provider=provider,
        agent=load_builtin("reviewer"),
        on_event=reviewing,
        open_provider=open_provider,
    )
    return TeamResult(coder, reviewer, handoff.inspected, explorer)
