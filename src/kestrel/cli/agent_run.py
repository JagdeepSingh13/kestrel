"""Start one agent run with live output and a log file. Shared by the shell (every message
is a run) and the terminal's `kestrel run`, so both behave the same."""

import asyncio
import contextlib
from collections.abc import Mapping, Sequence
from pathlib import Path

from rich.markup import escape

from kestrel.agents.schema import AgentConfig
from kestrel.cli.frontend import BottomBox, CliFrontend
from kestrel.cli.output import err_console, window_fix
from kestrel.core.config import KestrelConfig, ProviderConfig
from kestrel.core.context import ContextManager
from kestrel.core.events import EventBus
from kestrel.core.types import (
    EventType,
    RunResult,
)
from kestrel.ladder import OpenProvider, RungSpec
from kestrel.providers.profiles import Profile, ProfileCache, cache_path, probe
from kestrel.runtime import execute
from kestrel.safety.paths import Workspace
from kestrel.tools.mcp import McpHub, McpStartError, command_line, mcp_tools
from kestrel.tools.registry import FileStamp, Tool, ToolError


async def probe_profile(name: str, base_url: str, model: str, known: Profile | None) -> Profile:
    """Ask the backend about the model (a few metadata calls). Tests replace this."""
    return await probe(name, base_url, model, known=known)


def default_workspace(config: KestrelConfig) -> Workspace:
    """Open the configured workspace for one-shot runs."""
    return Workspace.open(config.workspace)


def start_run(
    task: str,
    *,
    agent: AgentConfig,
    workspace: Workspace,
    provider_name: str,
    provider_config: ProviderConfig,
    open_provider: OpenProvider,
    model: str,
    env: Mapping[str, str],
    show_thinking: bool = False,
    conversation: ContextManager | None = None,
    box: BottomBox | None = None,
    think: bool | None = False,
    seen_files: dict[Path, FileStamp] | None = None,
    uppers: Sequence[RungSpec] = (),
    start: int = 0,
    cloud: bool = False,
    cloud_chat: bool = False,
    session_id: str | None = None,
    mcp_hub: McpHub | None = None,
) -> RunResult | None:
    """Run `task` with `agent` to the end. Returns None if it could not start or the user
    pressed Ctrl-C.

    `conversation` carries earlier turns (the shell); the run adds to it. A turn that is
    stopped or fails is taken back out, so the next message starts from the last good one.
    `think=False` (the default) asks the model not to think first; None leaves it be.
    `seen_files` remembers which files the model has read, across a shell conversation.
    `uppers` are the ladder's rungs above `model` (M4.5); `start` > 0 begins that many
    rungs up (`/up`). `cloud` is the shell's `/cloud on`: cloud models are allowed for
    this session even if the agent file does not say `allow_cloud`.
    """
    # Explicit chat consent covers inference only. MCP still checks agent.allow_cloud.
    if provider_config.is_remote and not (agent.allow_cloud or cloud_chat):
        err_console.print(
            f"[red]Agent {escape(agent.name)} may not use a remote backend[/red] "
            f"({escape(provider_config.base_url)}). Switch back with /provider, or set "
            "allow_cloud: true in its file. (/cloud on is for stuck steps only.)"
        )
        return None
    cache = ProfileCache(cache_path(env))
    profile = load_profile(provider_name, provider_config, model, cache)
    if agent.tools and profile.native_tools is False:
        err_console.print(
            f"[red]{escape(model)} cannot use tools on this backend[/red] (its chat template "
            "has no tool support). Pick another model with /model, or an agent without tools."
        )
        return None
    window = agent.context.window
    if (
        profile.window is not None
        and profile.window < window
        and (model, profile.window) not in _warned_windows
    ):  # once per session
        _warned_windows.add((model, profile.window))
        err_console.print(
            f"[bold yellow]Small context: {escape(model)} is loaded with a "
            f"{profile.window}-token window[/bold yellow] (the agent wants {window}), so "
            "long chats get trimmed early and the model forgets.\n"
            f"  To fix: {escape(window_fix(profile.kind, window))}",
            highlight=False,
        )

    frontend = CliFrontend(show_thinking=show_thinking, box=box)

    async def work() -> RunResult | None:
        return await execute(
            task,
            agent=agent,
            workspace=workspace,
            provider_name=provider_name,
            provider_config=provider_config,
            open_provider=open_provider,
            model=model,
            env=env,
            profile=profile,
            cache=cache,
            load_profile=load_profile_async,
            confirm=frontend.confirm,
            approve=frontend.approve,
            ask=frontend.ask,
            on_event=frontend.on_event,
            warn=lambda text: err_console.print(
                f"  [yellow]ladder:[/yellow] {escape(text)}", highlight=False
            ),
            extra_tools=lambda bus: _mcp_tools(agent, mcp_hub, bus),
            conversation=conversation,
            think=think,
            seen_files=seen_files,
            uppers=uppers,
            start=start,
            cloud=cloud,
            cloud_chat=cloud_chat,
            session_id=session_id,
        )

    async def go() -> RunResult | None:
        task = asyncio.current_task()
        assert task is not None

        def stop() -> None:
            if not task.done():
                task.cancel()

        if box is None:  # `kestrel run`: Ctrl-C stops it
            return await work()
        loop = asyncio.get_running_loop()  # the box's Esc stops the turn (from its thread)

        def stop_from_box() -> None:
            with contextlib.suppress(RuntimeError):  # the turn's loop already closed
                loop.call_soon_threadsafe(stop)

        box.set_cancel(stop_from_box)
        try:
            return await work()
        finally:
            box.set_cancel(None)

    try:
        return asyncio.run(go())
    except (KeyboardInterrupt, asyncio.CancelledError):
        return None
    finally:
        frontend.stop()


_probed: set[tuple[str, str]] = set()
"""(backend, model) pairs asked this session: once per session keeps profiles fresh
(a re-pulled model, a restarted backend) without asking on every turn."""
_warned_windows: set[tuple[str, int]] = set()


MANY_TOOLS = 12
"""More tools than this and a small model often picks the wrong one: a warning."""
TOO_MANY_TOOLS = 24


def _mcp_tools(agent: AgentConfig, hub: McpHub | None, bus: EventBus) -> list[Tool] | None:
    """The agent's MCP tools, starting their servers if needed; None if the run cannot
    start (a missing or failing server, too many tools)."""
    if not agent.mcp:
        return []
    if hub is None:
        err_console.print("[red]MCP tools are not available here.[/red]")
        return None
    found: list[Tool] = []
    for server, wanted in agent.mcp.items():
        config = hub.servers.get(server)
        if config is None:
            known = ", ".join(hub.servers) or "none configured"
            err_console.print(
                f"[red]Agent {escape(agent.name)} wants MCP server {escape(server)}, which "
                f"is not in your config[/red] (servers: {escape(known)})."
            )
            return None
        if config.is_remote and not agent.allow_cloud:
            err_console.print(
                f"[red]MCP server {escape(server)} is remote ({escape(config.url or '')}); "
                f"agent {escape(agent.name)} needs allow_cloud: true.[/red]"
            )
            return None
        first = server not in hub.running()
        if first:
            err_console.print(
                f"[dim]Starting MCP server {escape(server)} (up to 2 minutes the first "
                f"time; Esc cannot stop it): "
                f"{escape(command_line(server, config, hub.workspace))}[/dim]"
            )
        try:
            listed = hub.tools(server)
            tools = mcp_tools(hub, server, wanted, listed)
        except (McpStartError, ToolError) as exc:
            err_console.print(f"[red]{escape(str(exc))}[/red]")
            return None
        if first:
            bus.emit(
                EventType.mcp_start,
                0,
                {
                    "server": server,
                    "command": command_line(server, config, hub.workspace),
                    "tools": [t.name for t in listed],
                },
            )
        found += tools
    total = len(agent.tools) + len(found)
    if total > TOO_MANY_TOOLS:
        err_console.print(
            f"[red]Agent {escape(agent.name)} would have {total} tools; at most "
            f"{TOO_MANY_TOOLS}. List fewer MCP tools by name in its file.[/red]"
        )
        return None
    if total > MANY_TOOLS:
        err_console.print(
            f"[yellow]{total} tools: small models choose better from fewer. Consider "
            "listing only the MCP tools this agent needs.[/yellow]"
        )
    return found


def load_profile(name: str, config: ProviderConfig, model: str, cache: ProfileCache) -> Profile:
    """The cached profile, or a fresh probe of the backend's metadata (a few local calls,
    no prompt). Never fails: an unreachable backend gives an empty profile."""
    try:
        return asyncio.run(load_profile_async(name, config, model, cache))
    except KeyboardInterrupt:
        return cache.get(config.base_url, model) or Profile(backend=config.base_url, model=model)


async def load_profile_async(
    name: str, config: ProviderConfig, model: str, cache: ProfileCache
) -> Profile:
    """`load_profile` from inside a running loop (a ladder rung probed mid-run)."""
    known = cache.get(config.base_url, model)
    if known is not None and (config.base_url, model) in _probed:
        return known  # asked once this session already
    if not known:
        err_console.print(f"[dim]Checking {escape(model)} on {escape(name)}...[/dim]")
    fresh = await probe_profile(name, config.base_url, model, known)
    _probed.add((config.base_url, model))
    cache.save(fresh)
    return fresh
