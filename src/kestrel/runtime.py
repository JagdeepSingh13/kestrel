"""Shared async execution for terminal sessions and individual Python tasks."""

import asyncio
import contextlib
import dataclasses
import os
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import date
from pathlib import Path

from kestrel.__about__ import __version__
from kestrel.agents.loader import load_agent
from kestrel.agents.schema import AgentConfig
from kestrel.core.config import ProviderConfig, load_config
from kestrel.core.context import NOTE_PREFIX, UNTRUSTED_RULE, ContextManager
from kestrel.core.events import EventBus, JsonlWriter, new_run_id, runs_dir
from kestrel.core.loop import DEFAULT_SYSTEM_PROMPT, Budgets, run_agent
from kestrel.core.types import (
    ConfirmAnswer,
    Event,
    EventType,
    JSONObject,
    Message,
    Role,
    Rung,
    RunResult,
    StopReason,
    ToolCall,
    ToolSpec,
)
from kestrel.ladder import Approve, CloudView, LoadProfile, ModelLadder, OpenProvider, RungSpec
from kestrel.providers.openai_compat import open_provider as default_provider
from kestrel.providers.profiles import Profile, ProfileCache, cache_path, probe
from kestrel.reliability.edits import FileEvidence
from kestrel.reliability.handoff import ReviewEvidence, brief
from kestrel.reliability.progress import Progress, snapshot
from kestrel.safety.paths import Workspace
from kestrel.safety.permissions import Confirm, Permissions
from kestrel.safety.redact import Redactor
from kestrel.tools.builtin import BUILTIN_TOOLS
from kestrel.tools.registry import FileStamp, Tool, ToolContext, ToolRegistry
from kestrel.tools.research import urls_in


def _workspace(path: str | Path) -> Workspace:
    return Workspace.open(Path(path).expanduser().resolve(strict=True))


async def _deny(call: ToolCall, spec: ToolSpec) -> ConfirmAnswer:
    return "no"


async def _decline(question: str, lines: list[str]) -> ConfirmAnswer:
    return "no"


async def run(
    task: str,
    *,
    workspace: str | Path,
    model: str,
    agent: str | AgentConfig = "coder",
    require_edit: bool = False,
    explorer: RunResult | None = None,
    provider: str | None = None,
    confirm: Confirm | None = None,
    on_event: Callable[[Event], None] | None = None,
    open_provider: OpenProvider = default_provider,
) -> RunResult:
    """Run locally without prompts. Set require_edit for tasks that must change files."""
    if not task.strip() or not model.strip():
        raise ValueError("A task and model are required")
    env = dict(os.environ)
    config = load_config(env=env)
    chosen = load_agent(agent, env) if isinstance(agent, str) else agent
    name = provider or chosen.provider or config.default_provider
    backend = config.provider(name)
    if backend.is_remote or chosen.mcp:
        raise ValueError("Standalone runs require a local provider and an agent without MCP")
    # Preserve explicit denials and require consent even for creating new files.
    permissions = chosen.permissions.copy()
    for tool in chosen.tools:
        spec = BUILTIN_TOOLS[tool].spec
        if spec.side_effects and permissions.get(tool, spec.permission) == "allow":
            permissions[tool] = "confirm"
    chosen = chosen.model_copy(update={"permissions": permissions})
    folder = await asyncio.to_thread(_workspace, workspace)
    cache = ProfileCache(cache_path(env))

    async def discover(
        name: str, config: ProviderConfig, model: str, cache: ProfileCache
    ) -> Profile:
        if open_provider is not default_provider:
            return Profile(backend=config.base_url, model=model)
        return await probe(name, config.base_url, model, known=cache.get(config.base_url, model))

    profile = await discover(name, backend, model, cache)
    if chosen.tools and profile.native_tools is False:
        raise ValueError(f"{model} cannot use tools on this backend")
    result = await execute(
        task,
        agent=chosen,
        explorer=explorer,
        progress=Progress(True, chosen.test_command) if require_edit else None,
        workspace=folder,
        provider_name=name,
        provider_config=backend,
        open_provider=open_provider,
        model=model,
        env=env,
        profile=profile,
        cache=cache,
        load_profile=discover,
        confirm=confirm or _deny,
        on_event=on_event,
    )
    assert result is not None  # only interactive MCP startup can abort
    return result


async def execute(
    task: str,
    *,
    agent: AgentConfig,
    workspace: Workspace,
    provider_name: str,
    provider_config: ProviderConfig,
    open_provider: OpenProvider,
    model: str,
    env: Mapping[str, str],
    profile: Profile,
    cache: ProfileCache,
    load_profile: LoadProfile,
    confirm: Confirm = _deny,
    approve: Approve = _decline,
    ask: Callable[[str], Awaitable[str]] | None = None,
    on_event: Callable[[Event], None] | None = None,
    warn: Callable[[str], None] = lambda _: None,
    extra_tools: Callable[[EventBus], list[Tool] | None] | None = None,
    conversation: ContextManager | None = None,
    think: bool | None = False,
    seen_files: dict[Path, FileStamp] | None = None,
    uppers: Sequence[RungSpec] = (),
    start: int = 0,
    cloud: bool = False,
    cloud_chat: bool = False,
    session_id: str | None = None,
    progress: Progress | None = None,
    explorer: RunResult | None = None,
    shell_root: str | None = None,
) -> RunResult | None:
    """Own the log and the lifetime of one turn, including cancellation and rollback."""
    allow_cloud = agent.allow_cloud or cloud
    window = min(agent.context.window, profile.window or agent.context.window)
    run_id = new_run_id()
    writer = JsonlWriter(runs_dir(env) / f"{run_id}.jsonl", Redactor(env).json)
    with contextlib.closing(writer):
        bus = EventBus(run_id)
        bus.subscribe(writer)  # every step goes to the log file...
        review = ReviewEvidence() if agent.name == "reviewer" else None
        if review:
            bus.subscribe(review.record)
        if on_event is not None:
            bus.subscribe(on_event)
        step_now = 0

        def track_step(event: Event) -> None:
            nonlocal step_now
            step_now = event.step

        bus.subscribe(track_step)

        def emit(kind: str, data: JSONObject) -> None:
            bus.emit(EventType(kind), step_now, data)

        extra = extra_tools(bus) if extra_tools else []
        if extra is None:
            return None
        tools = ToolRegistry(
            [*(BUILTIN_TOOLS[name] for name in agent.tools), *extra],
            ToolContext(
                workspace=workspace,
                env=env,
                ask=ask,
                seen=seen_files if seen_files is not None else {},
                emit=emit,
                user_urls=frozenset(_user_urls(task, conversation)),
                window=window,
            ),
        )
        context = conversation or ContextManager(None)
        notes = [today_note(date.today())]
        if agent.test_command:
            notes.append(f"Project test command: {agent.test_command}")
        if extra and agent.mcp:
            notes.append(outside_paths_note(workspace.root))
        context.system_prompt = "\n\n".join(
            [agent.system or DEFAULT_SYSTEM_PROMPT, *notes, UNTRUSTED_RULE]
        )
        context.window = window
        context.max_tool_result_tokens = agent.context.max_tool_result_tokens
        context.tools = tools.specs()  # the agent may have changed since the last turn
        kept = len(context.history)
        seen_before = dict(tools.context.seen)
        limits = agent.limits

        result = None
        try:
            bus.emit(
                EventType.profile,
                0,
                {**profile.model_dump(mode="json"), "wanted_window": agent.context.window},
            )
            async with contextlib.AsyncExitStack() as stack:
                provider = await stack.enter_async_context(
                    open_provider(provider_name, provider_config)
                )

                if cloud_chat:
                    key = provider_config.api_key(env) or ""
                    provider = CloudView(
                        provider, Redactor({**env, "KESTREL_CLOUD_KEY": key}), full_chat=True
                    )

                async def complete(system: str, user: str, max_tokens: int) -> str:
                    reply = await provider.chat(
                        [
                            Message(role=Role.system, content=system),
                            Message(role=Role.user, content=user),
                        ],
                        None,
                        model=model,
                        temperature=0.1,
                        max_tokens=max_tokens,
                        think=False,
                    )
                    return reply.message.content or ""

                tools.context = dataclasses.replace(tools.context, complete=complete)
                ladder = ModelLadder(
                    Rung(provider, model, model, window),
                    uppers,
                    stack=stack,
                    open_provider=open_provider,
                    load_profile=load_profile,
                    cache=cache,
                    env=dict(env),
                    allow_cloud=allow_cloud,
                    approve=approve,
                    warn=warn,
                    agent_window=agent.context.window,
                    start=start,
                    emit=emit,
                )
                await ladder.begin()
                if progress is None and agent.name == "coder":
                    progress = Progress.for_task(task, agent.test_command)
                result = await run_agent(
                    brief(task, explorer),
                    finalize=review.validate if review else None,
                    ladder=ladder,
                    progress=progress,
                    snapshot=lambda: snapshot(workspace.root),
                    evidence=FileEvidence(workspace.root, shell_root),
                    labels={
                        "agent": agent.name,
                        "base_model_digest": profile.digest,
                        "kestrel_version": __version__,
                        "permissions": {
                            spec.name: agent.permissions.get(spec.name, spec.permission)
                            for spec in context.tools
                        },
                        "ladder": [f"{r.provider}:{r.model}" for r in uppers],
                        **({"session_id": session_id} if session_id else {}),
                    },
                    toolbox=tools,
                    bus=bus,
                    context=context,
                    budgets=Budgets(
                        limits.max_steps,
                        limits.max_tokens_total,
                        limits.max_wall_seconds,
                    ),
                    gate=Permissions(confirm, agent.permissions),
                    temperature=agent.temperature,
                    think=think,
                )

            return result
        finally:
            if explorer and len(context.history) > kept and context.history[kept].role is Role.user:
                # Generated hints belong to one turn, never a saved request or a retry.
                context.history[kept] = Message(role=Role.user, content=task)
            while context.history[kept:] and _is_note(context.history[-1]):
                context.history.pop()  # a nudge the run ended before answering: the reply stands
            unanswered = context.history[-1:] and context.history[-1].role is Role.user
            if result is None or result.stopped_reason is StopReason.error or unanswered:
                del context.history[kept:]  # never leave the conversation ending on a question
                tools.context.seen.clear()  # discard reads from the dropped turn
                tools.context.seen.update(seen_before)


def _user_urls(task: str, conversation: ContextManager | None) -> set[str]:
    """Links the user typed, in this message or earlier ones (never in tool output)."""
    found: set[str] = urls_in(task)
    for message in conversation.history if conversation else []:
        if message.role is Role.user and not _is_note(message):
            found |= urls_in(message.content or "")
    return found


def _is_note(message: Message) -> bool:
    return message.role is Role.user and (message.content or "").startswith(NOTE_PREFIX)


def today_note(today: date) -> str:
    """Small models think it is still their training year; tell them the date."""
    return (
        f"Today is {today:%A}, {today.isoformat()}. Your training data is older than this: "
        "when a year or date is needed and the user gave none, use today's, and say so."
    )


def outside_paths_note(root: Path) -> str:
    """MCP servers know nothing of Kestrel's relative paths; small models guess
    "/workspace". Give them the real folder."""
    return (
        f"The workspace folder is {root}. Tools named server__tool come from outside "
        f"servers: give them full paths inside it, like {root / 'notes.txt'}."
    )
