"""Slash commands for the interactive shell. Add a command: write a handler, add a row."""

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import httpx
from pydantic import SecretStr
from rich.markup import escape
from rich.table import Table

from kestrel.agents.loader import AgentError, list_agents, load_agent
from kestrel.agents.schema import AgentConfig
from kestrel.cli import agent_run, credentials
from kestrel.cli.ladder import ladder_home, looks_remote, parse_rung
from kestrel.cli.output import console, describe_profile, err_console, print_reports
from kestrel.cli.report import ReportError, build_case, write_case
from kestrel.cli.shell import RETRY_MARK, Session, Shell
from kestrel.cli.trace import print_prompt, print_run_list, print_trace
from kestrel.core.config import ConfigError, ProviderConfig, default_data_dir
from kestrel.core.context import estimate_tokens, estimate_tool_tokens
from kestrel.core.events import find_run, runs_dir
from kestrel.core.types import ProviderError
from kestrel.providers.discovery import discover
from kestrel.providers.openrouter import (
    OPENROUTER_URL,
    RemoteModel,
    is_openrouter,
    openrouter_models,
)
from kestrel.providers.profiles import THINK_STYLES, ProfileCache, backend_kind, cache_path
from kestrel.safety.paths import PathNotAllowedError
from kestrel.safety.redact import Redactor
from kestrel.tools.builtin import BUILTIN_TOOLS
from kestrel.tools.mcp import McpStartError, command_line, tool_name

type Handler = Callable[[Shell, str], bool]
"""Gets the shell and the text after the command name. Returns False to leave the shell."""


@dataclass(frozen=True)
class Command:
    """One slash command."""

    handler: Handler
    usage: str
    help: str


BASICS = ("model", "chat", "code", "tools", "clear", "resume", "workspace", "cloud", "exit", "help")
CLOUD_COMMANDS = (
    "model",
    "chat",
    "code",
    "tools",
    "clear",
    "context",
    "trace",
    "color",
    "exit",
    "help",
)


def command_names(cloud: bool) -> list[str]:
    """Use the same order and availability for help and completion."""
    if cloud:
        return list(CLOUD_COMMANDS)
    return [*BASICS, *sorted(set(COMMANDS) - set(BASICS))]


def run_command(shell: Shell, line: str) -> bool:
    """Run a `/command args` line. Returns False when the shell should exit."""
    name, _, arg = line[1:].partition(" ")
    command = COMMANDS.get(name.lower())
    if command is None:
        err_console.print(f"Unknown command /{escape(name)}. Type /help for the list.")
        return True
    if shell.chat_model and name.lower() not in CLOUD_COMMANDS:
        err_console.print("Choose a local model with /model to use this command.")
        return True
    return command.handler(shell, arg.strip())


def _help(shell: Shell, arg: str) -> bool:
    brief = not shell.chat_model and arg != "all"
    names = list(BASICS) if brief else command_names(bool(shell.chat_model))
    for name in names:
        if name == "help":
            continue
        command = COMMANDS[name]
        usage = escape(f"{command.usage:<22}")
        err_console.print(f"  [bold cyan]{usage}[/bold cyan] {command.help}")
    if brief:
        err_console.print("  [bold cyan]/help all[/bold cyan]             show advanced commands")
    err_console.print(
        "  Anything else goes to the agent, which uses its tools when needed. "
        "Esc stops a turn, Ctrl-D quits."
    )
    return True


def _exit(shell: Shell, arg: str) -> bool:
    return False


def _color(shell: Shell, arg: str) -> bool:
    if arg not in ("on", "off"):
        err_console.print("Use /color on or /color off for this session.")
        return True
    shell.color = arg == "on"
    console.no_color = err_console.no_color = not shell.color
    err_console.print(f"Terminal colors {arg}.", style="bold cyan")
    return True


def _clear(shell: Shell, arg: str) -> bool:
    shell.session.conversation.clear()
    shell.session.seen_files.clear()  # forgotten with the conversation that held them
    shell.session.session_id = None  # the next message starts a new saved session
    if shell.shared_chat and shell.local_session:
        shell.local_session.session_id = None
    err_console.print(
        "Cloud chat cleared."
        if shell.chat_model
        else "Conversation cleared. The old one stays saved (/resume list)."
    )
    return True


def _mcp(shell: Shell, arg: str) -> bool:
    """MCP servers: list, their tools, restart one."""
    word, _, rest = arg.strip().partition(" ")
    servers = shell.config.mcp_servers
    if not servers:
        err_console.print(
            "No MCP servers configured. Add one to your config file, for example:\n"
            '[dim]  [mcp_servers.fs]\n  command = "npx"\n'
            '  args = ["-y", "@modelcontextprotocol/server-filesystem", "{workspace}"][/dim]'
        )
        return True
    hub = shell.mcp
    if word in ("tools", "restart"):
        name = rest.strip() or (next(iter(servers)) if len(servers) == 1 else "")
        if name not in servers:
            err_console.print(f"Which server? One of: {escape(', '.join(servers))}")
            return True
        if name not in hub.running() or word == "restart":
            err_console.print(
                f"[dim]Starting {escape(name)}: "
                f"{escape(command_line(name, servers[name], hub.workspace))}[/dim]"
            )
        try:
            listed = hub.restart(name) if word == "restart" else hub.tools(name)
        except McpStartError as exc:
            err_console.print(f"[red]{escape(str(exc))}[/red]")
            return True
        allow = set(servers[name].allow)
        for t in listed:
            mark = "allowed" if t.name in allow else "asks first"
            first = " ".join((t.description or "").split())[:90]
            err_console.print(
                f"  {escape(tool_name(name, t.name)):<36} [dim]{mark} · {escape(first)}[/dim]"
            )
        err_console.print(
            f"[dim]An agent uses them with  mcp: {{{escape(name)}: [tool, ...]}}  "
            "in its file.[/dim]"
        )
        return True
    agent_uses = shell.session.agent.mcp
    for name, config in servers.items():
        state = "running" if name in hub.running() else "not started"
        used = " · used by this agent" if name in agent_uses else ""
        where = "remote" if config.is_remote else "local"
        err_console.print(
            f"  {escape(name):<10} {state}, {where}{used}  "
            f"[dim]{escape(command_line(name, config, hub.workspace))}[/dim]"
        )
    err_console.print("[dim]/mcp tools NAME lists a server's tools; /mcp restart NAME.[/dim]")
    return True


def _sessions(shell: Shell, arg: str) -> bool:
    try:
        recent = shell.sessions.recent(20)
    except sqlite3.Error as exc:
        err_console.print(f"[red]Could not read saved sessions:[/red] {escape(str(exc))}")
        return True
    if not recent:
        err_console.print("No saved sessions yet. Each conversation is saved after every turn.")
        return True
    table = Table(title="Saved sessions (newest first)")
    for column in ("Id", "Updated", "Msgs", "Agent", "First message"):
        table.add_column(column, overflow="fold")
    for info in recent:
        mark = " *" if info.id == shell.session.session_id else ""
        table.add_row(
            info.id + mark,
            info.updated[:16].replace("T", " "),
            str(info.messages),
            escape(info.agent),
            escape(info.title),
        )
    err_console.print(table)
    err_console.print("[dim]/resume ID (or /resume last) picks one up.[/dim]")
    return True


def _resume(shell: Shell, arg: str) -> bool:
    if arg == "list":
        return _sessions(shell, "")
    try:
        return _resume_from(shell, arg.strip())
    except (sqlite3.Error, ValueError) as exc:
        err_console.print(f"[red]Could not resume that session:[/red] {escape(str(exc))}")
        return True


def _resume_from(shell: Shell, wanted: str) -> bool:
    recent = shell.sessions.recent(9)
    if not recent:
        err_console.print("No saved sessions yet.")
        return True
    if not wanted and shell.box is not None:
        options = [(i.id, f"{i.updated[:16].replace('T', ' ')}  {i.title[:50]}") for i in recent]
        options.append(("", "Cancel"))  # Esc picks the last option
        wanted = shell.run_async(shell.box.choose("Resume which session?", options))
        if not wanted:
            return True
    if wanted in ("", "last"):
        wanted = recent[0].id
    matches = [i.id for i in shell.sessions.recent(1000) if i.id.startswith(wanted)]
    if len(matches) != 1:
        err_console.print(
            f"No single saved session matches {escape(wanted)!r}. /resume list lists them."
        )
        return True
    loaded = shell.sessions.load(matches[0])
    if loaded is None:
        return True
    info, messages = loaded
    shell.resume(info, messages)
    return True


def _return_local(shell: Shell) -> None:
    if shell.local_session is None:
        return
    shell.session = shell.local_session
    shell.local_session = None
    shell.chat_model = None
    shell.session.cloud = False
    shell.session.up = 0


def _model(shell: Shell, arg: str) -> bool:
    """Pick a model without changing the conversation or the active mode."""
    home = shell.local_session or shell.session
    config = shell.config.provider(home.provider)
    if config.is_remote:
        if not arg and is_openrouter(config.base_url):
            return _openrouter_models(shell, config.base_url)
        if arg:
            shell.session.model = arg
            err_console.print(f"Model: {escape(arg)}")
            return True
    catalog: list[RemoteModel] | None = None
    if not arg or arg.startswith("search "):

        async def local_names() -> list[str]:
            async with shell.open_provider(home.provider, config) as provider:
                return await provider.list_models()

        try:
            names = shell.run_async(local_names())
        except (ProviderError, httpx.HTTPError, OSError) as exc:
            err_console.print(f"[yellow]Model list unavailable: {escape(str(exc))}[/yellow]")
            names = []
        shell.model_names = list(names)
        if not shell.box or config.is_remote:
            for name in names:
                marker = "*" if name == home.model else " "
                err_console.print(f" {marker} {escape(name)}")
            if not names:
                err_console.print("The backend lists no models.")
            return True

        query = arg.removeprefix("search ").strip().casefold()
        saved = credentials.preferred(shell.env)
        # Public catalogue only. Never open the keyring or send history to list models.
        try:
            catalog = shell.run_async(openrouter_models(OPENROUTER_URL))
        except (httpx.HTTPError, ValueError, OSError):
            catalog = []
            err_console.print("OpenRouter list unavailable. Local models are still selectable.")
        if home.model and home.model not in names:
            names.insert(0, home.model)
        names.sort(key=lambda n: n != home.model)
        catalog.sort(key=lambda m: (m.id != shell.session.model, m.id != saved, not m.free, m.id))
        shell.model_names = names + ["openrouter:" + m.id for m in catalog]
        local = [("local:" + n, f"Local · {n}") for n in names if query in n.casefold()]
        remote = [
            ("openrouter:" + m.id, f"Cloud · {m.id} · {m.estimate()}")
            for m in catalog
            if (
                m.free
                if query == "free"
                else not m.free
                if query == "paid"
                else query in m.id.casefold()
            )
        ]
        options = local[:3] + remote[:3] + local[3:] + remote[3:]
        if shell.local_session and not shell.shared_chat and not query:
            options.insert(0, ("restore", f"Return to previous chat · {home.model}"))
        if not options:
            err_console.print("No matches. Use /model to see all models.")
            return True
        active = ("openrouter:" if shell.chat_model else "local:") + (shell.session.model or "")
        page = 0
        while True:
            choices = [
                (v, ("* " if v == active else "  ") + label)
                for v, label in options[page : page + 6]
            ]
            if page + 6 < len(options):
                choices.append((">", "Next page"))
            if page:
                choices.append(("<", "Previous page"))
            choices.append(("", "Cancel"))
            arg = shell.run_async(
                shell.box.choose("Switch model · same conversation · /model search NAME", choices)
            )
            if arg not in ("<", ">"):
                break
            page += 6 if arg == ">" else -6
        if arg == "restore":
            _return_local(shell)
            err_console.print("Previous conversation restored.")
            return True
        if not arg or arg == active:
            return True

    if arg == "openrouter:":
        err_console.print("Choose an OpenRouter model with /model.")
        return True
    if arg.startswith("openrouter:"):
        try:
            _configure(shell, "switch", arg.removeprefix("openrouter:"), catalog)
        except (RuntimeError, OSError, httpx.HTTPError, ValueError) as exc:
            err_console.print(
                escape(str(exc))
                if isinstance(exc, RuntimeError)
                else "Could not switch OpenRouter models.",
                style="red",
            )
        return True
    name = arg.removeprefix("local:")
    if not name:
        err_console.print("Choose a model with /model.")
        return True
    if shell.local_session:
        if not shell.shared_chat:
            # Continue this separate thread locally without merging into the parked chat.
            home.conversation = shell.session.conversation
            home.seen_files = shell.session.seen_files
            home.session_id = shell.session.session_id
            if shell.session.agent.name != "cloud-chat":
                home.agent = shell.session.agent
        _return_local(shell)
    home.model = name
    err_console.print(f"Local · {escape(name)}", style="bold cyan")
    home.up = 0
    shell.save_session()
    if shell.model_names and name not in shell.model_names:
        err_console.print(f"[yellow]{escape(name)} is not in the list from the backend.[/yellow]")
    return True


def _openrouter_models(shell: Shell, base_url: str) -> bool:
    """OpenRouter has hundreds of models: show the free ones that take tools."""
    try:
        models = shell.run_async(openrouter_models(base_url))
    except (httpx.HTTPError, ValueError) as exc:
        err_console.print(f"[red]Error:[/red] could not list OpenRouter models: {escape(str(exc))}")
        return True
    shell.model_names = [m.id for m in models]
    free = [m for m in models if m.free]
    err_console.print(
        f"{len(models)} OpenRouter models take tools; the {len(free)} free ones "
        "(20 requests a minute, 50 a day):"
    )
    for m in free:
        marker = "*" if m.id == shell.session.model else " "
        window = f"{m.window // 1024}K" if m.window else "?"
        err_console.print(f" {marker} {escape(m.id):<50} {window}")
    err_console.print("[dim]Any other id from openrouter.ai/models works too (paid).[/dim]")
    return True


def _ladder(shell: Shell, arg: str) -> bool:
    session = shell.session
    if arg == "off":
        session.ladder = []
        err_console.print("Ladder off: only the current model.")
        return True
    if arg:
        first, *rest = arg.split()
        try:
            home = ladder_home(shell.config, session.agent.provider)
            for name in [first, *rest]:
                parse_rung(name, shell.config, home)
        except (ConfigError, ValueError) as exc:
            err_console.print(f"[red]{escape(str(exc))}[/red]")
            return True
        for name in [first, *rest]:
            if (meant := looks_remote(name, shell.config)) is not None:
                err_console.print(
                    f"[red]{escape(name)} has no provider prefix, so it would run on "
                    f"{escape(home)}.[/red] For the cloud write {escape(meant)}"
                )
                return True
        session.model = first
        session.ladder = rest
    uppers = shell.ladder_names()
    home = ladder_home(shell.config, session.agent.provider)
    shown = (
        [_where(n, shell, home) for n in [session.model or "(no model)", *uppers]]
        if uppers
        else [session.model or "(no model)"]
    )
    err_console.print(f"Ladder: {escape(' then '.join(shown))}")
    if not uppers:
        err_console.print("[dim]Only one rung. Set more with /ladder MODEL MODEL ...[/dim]")
    else:
        err_console.print(
            "[dim]A stuck step goes one rung up, then back down after one good step "
            "(at most 2 step-ups per run). Cloud rungs need cloud on (/cloud on) and "
            "your yes for each step.[/dim]"
        )
    return True


def _where(name: str, shell: Shell, home: str) -> str:
    """`qwen3:8b (ollama)`: each rung with the backend it runs on."""
    try:
        spec = parse_rung(name, shell.config, home)
    except ValueError:
        return name
    return spec.label if spec.remote else f"{spec.model} ({spec.provider})"


def _retry(shell: Shell, arg: str) -> bool:
    """Send your last message again, on the same model or (`up`) the next one up."""
    up = arg.strip() == "up"
    if arg.strip() not in ("", "up"):
        err_console.print("Use /retry (same model) or /retry up (the next model up).")
        return True
    if up and not _prepare_up(shell):
        return True
    if up and not shell.ladder_names():
        err_console.print(
            "No model above the current one. Add one with /cloud setup (OpenRouter) "
            "or /ladder MODEL MODEL."
        )
        return True
    history = shell.session.conversation.history
    before, seen_before = list(history), dict(shell.session.seen_files)
    turn = shell.take_back_last_turn()
    if turn is None:
        err_console.print("Nothing to retry yet.")
        return True
    task, answer = turn
    cut = len(history)
    said = " ".join(answer.split())[:600] or "(no answer)"
    text = (
        f"{task}{RETRY_MARK} because the user judged the previous answer wrong or not good "
        f'enough. That answer was: "{said}". Do not repeat it; check facts with tools.)'
    )
    shell.session.up = 1 if up else 0
    where = shell.ladder_names()[0] if up else (shell.session.model or "the same model")
    err_console.print(f"[dim]Retrying on {escape(where)}: {escape(task[:80])}[/dim]")
    shell.send(text)
    shell.session.up = 0
    if len(history) <= cut:  # the retry did not run or was not kept: keep the old turn
        history[:] = before
        shell.session.seen_files.clear()
        shell.session.seen_files.update(seen_before)
        err_console.print("[dim]The retry did not finish; your earlier turn is kept.[/dim]")
        shell.save_session()
    return True


def _cloud(shell: Shell, arg: str) -> bool:
    """Manage a saved OpenRouter preference, a ladder or a separate conversation."""
    word, _, rest = arg.strip().partition(" ")
    try:
        if word == "off":
            shell.session.cloud = False
            err_console.print("Cloud escalation off.")
        elif word == "forget":
            if (
                shell.box
                and shell.run_async(
                    shell.box.choose(
                        "Remove the saved OpenRouter key and model?",
                        [("yes", "Remove"), ("", "Cancel")],
                    )
                )
                == "yes"
            ):
                credentials.vault("delete")
                credentials.preference(shell.env).unlink(missing_ok=True)
                shell.session.cloud = False
                shell.session.ladder = [
                    n for n in shell.session.ladder if not n.startswith("openrouter:")
                ]
                shell.config.providers["openrouter"] = ProviderConfig(
                    base_url=OPENROUTER_URL, api_key_env=credentials.KEY_ENV
                )
                err_console.print(
                    "Saved key and model removed. Environment variables are unchanged."
                )
        elif word == "key":
            _credential(shell, replace=True)
        elif word in ("setup", "on"):
            if word == "on" and _cloud_rung(shell) and not _cloud_rung_is_router(shell):
                shell.session.cloud = True
            else:
                _configure(shell, word, rest.strip())
        else:
            current = _cloud_rung(shell) or credentials.preferred(shell.env) or "none"
            state = "on" if shell.session.cloud or shell.session.agent.allow_cloud else "off"
            err_console.print(f"Cloud {state} · {escape(current)}")
            err_console.print(
                "/model to switch · /cloud setup · /cloud on|off · /cloud key · /cloud forget"
            )
    except (RuntimeError, OSError, httpx.HTTPError, ValueError) as exc:
        err_console.print(
            escape(str(exc))
            if isinstance(exc, RuntimeError)
            else "OpenRouter setup failed. Check connectivity and config permissions.",
            style="red",
        )
    return True


def _cloud_rung(shell: Shell) -> str | None:
    for name in shell.ladder_names():
        head = name.partition(":")[0]
        if head in shell.config.providers and shell.config.providers[head].is_remote:
            return name
    return None


def _cloud_rung_is_router(shell: Shell) -> bool:
    return (_cloud_rung(shell) or "").startswith("openrouter:")


def _credential(shell: Shell, *, replace: bool = False) -> str:
    if not replace:
        current = shell.config.providers.get("openrouter")
        key = current.api_key(shell.env) if current and current.base_url == OPENROUTER_URL else None
        key = key or shell.env.get(credentials.KEY_ENV) or credentials.vault("get")
        if key:
            return key
    if shell.box is None:
        raise RuntimeError("Run /cloud setup in an interactive terminal.")
    key = shell.run_async(shell.box.secret())
    if not key:
        raise RuntimeError("Cancelled. No credential saved.")
    shell.run_async(credentials.verify(key))
    credentials.vault("save", key)
    shell.config.providers["openrouter"] = _router(key)
    err_console.print("OpenRouter key verified and saved in the OS keyring.")
    return key


def _router(key: str) -> credentials.RouterConfig:
    return credentials.RouterConfig(base_url=OPENROUTER_URL, credential=SecretStr(key))


def _pick_model(shell: Shell, models: list[RemoteModel], query: str) -> RemoteModel | None:
    matches = sorted(
        (
            m
            for m in models
            if m.tools
            and (
                (query == "paid" and not m.free)
                or (query == "free" and m.free)
                or (query not in ("free", "paid") and query.casefold() in m.id.casefold())
            )
        ),
        key=lambda m: (not m.free, -(m.window or 0), m.id),
    )
    if not matches:
        raise RuntimeError("No matching tool-capable models. Try /model.")
    if not shell.box:
        return matches[0]
    page = 0
    while True:
        chunk = matches[page : page + 6]
        options = [(m.id, f"{m.id} · {m.estimate()}") for m in chunk]
        if page + 6 < len(matches):
            options.append((">", "Next page"))
        if page:
            options.append(("<", "Previous page"))
        options.append(("", "Cancel"))
        picked = shell.run_async(
            shell.box.choose(
                f"OpenRouter · {len(matches)} matches · /model search NAME to filter", options
            )
        )
        if picked not in (">", "<"):
            return next((m for m in chunk if m.id == picked), None)
        page += 6 if picked == ">" else -6


def _configure(
    shell: Shell, mode: str, query: str, catalog: list[RemoteModel] | None = None
) -> None:
    saved = credentials.preferred(shell.env)
    existing = shell.config.providers.get("openrouter")
    if existing and existing.base_url != OPENROUTER_URL:
        raise RuntimeError(
            "The openrouter provider has a custom URL. Use a separate name for that provider."
        )
    key = _credential(shell)
    models = catalog if catalog is not None else shell.run_async(openrouter_models(OPENROUTER_URL))
    wanted = query or (saved if mode == "on" else "")
    chosen = next((m for m in models if m.tools and m.id == wanted), None)
    if not chosen:
        if wanted:
            raise RuntimeError("Model unavailable. Choose another with /model.")
        chosen = _pick_model(shell, models, query)
    if chosen is None:
        err_console.print("Cancelled.")
        return
    agent = shell.session.agent
    shared = False
    if mode == "switch":
        if not shell.box:
            raise RuntimeError("Use an interactive terminal to confirm cloud chat.")
        warning = (
            f"{chosen.id} · {chosen.estimate()}. Continue sends prior messages and tool "
            "results to OpenRouter. With tools, agent instructions and new results "
            "including files may be shared automatically. Local logs are kept."
        )
        options = [
            ("continue", f"Continue here · {agent.name} tools and permissions"),
            ("continue_plain", "Continue here · no tools"),
            ("tools", f"Separate chat · {agent.name} tools and permissions"),
            ("yes", "Separate chat · no tools"),
            ("", "Cancel"),
        ]
        if shell.chat_model:
            options = [
                ("continue", "Switch model · keep conversation and current tools"),
                ("", "Cancel"),
            ]
        access = shell.run_async(shell.box.choose(warning, options))
        if shell.chat_model and access != "continue":
            return
        shared = access in ("continue", "continue_plain")
        if access in ("continue", "tools"):
            # Preserve the agent's permissions, including its remote MCP policy.
            # Only routing changes. Never inherit a local provider or model ladder.
            agent = agent.model_copy(deep=True, update={"provider": None, "model": []})
        elif access in ("yes", "continue_plain"):
            agent = AgentConfig(
                name="cloud-chat",
                system="You are a helpful chat assistant. You have no file or tool access.",
            )
        else:
            return
    if mode == "setup" or not saved:
        credentials.remember(shell.env, chosen.id)
    shell.config.providers["openrouter"] = _router(key)
    if mode == "switch" and shell.chat_model:
        shell.chat_model = chosen
        shell.session.model = chosen.id
        err_console.print(f"CLOUD · {escape(chosen.id)} · conversation kept", style="bold magenta")
        return
    if mode == "switch":
        shell.local_session = shell.session
        shell.chat_model = chosen
        shell.session = Session(
            provider="openrouter",
            model=chosen.id,
            agent=agent,
        )
        if shared:
            shell.session.conversation = shell.local_session.conversation
            shell.session.seen_files = shell.local_session.seen_files
            shell.session.session_id = shell.local_session.session_id
        scope = "same conversation" if shared else "separate chat"
        access_label = f"{agent.name} tools" if agent.tools or agent.mcp else "chat only"
        err_console.print(
            f"CLOUD · {scope} · {access_label} · /code · /chat · /model",
            style="bold magenta",
        )
    else:
        shell.session.ladder = [
            *(n for n in shell.session.ladder if not n.startswith("openrouter:")),
            f"openrouter:{chosen.id}",
        ]
        shell.session.cloud = True
        err_console.print(
            f"OpenRouter · {escape(chosen.id)} · {chosen.estimate()} · /up once · /model to switch"
        )


def _prepare_up(shell: Shell) -> bool:
    """Use the saved model on explicit requests, never on an ordinary local turn."""
    names = shell.ladder_names()
    if (
        (not names or names[0].startswith("openrouter:"))
        and not shell.session.cloud
        and credentials.preferred(shell.env)
    ):
        _cloud(shell, "on")
        return shell.session.cloud
    return True


def _up(shell: Shell, arg: str) -> bool:
    if not _prepare_up(shell):
        return True
    if not shell.ladder_names():
        err_console.print("No rung above the current model. Set one with /ladder.")
        return True
    shell.session.up = 1
    err_console.print("Your next message starts one rung up.")
    return True


def _provider(shell: Shell, arg: str) -> bool:
    if not arg:
        for name, config in shell.config.providers.items():
            marker = "*" if name == shell.session.provider else " "
            err_console.print(f" {marker} {escape(name):<10} {escape(config.base_url)}")
        return True
    try:
        config = shell.config.provider(arg)
    except ConfigError as exc:
        err_console.print(f"[red]{escape(str(exc))}[/red]")
        return True
    shell.session.provider = arg
    shell.model_names = []
    err_console.print(f"Provider: {escape(arg)} ({escape(config.base_url)})")
    if config.is_remote:
        err_console.print("[bold yellow]REMOTE[/bold yellow]: your messages leave this machine.")
    err_console.print("[dim]Model names differ between backends; /model lists this one's.[/dim]")
    return True


def _think(shell: Shell, arg: str) -> bool:
    session = shell.session
    word = arg.lower()
    if word in ("on", "off"):
        session.think = word == "on"
    elif word in ("show", "hide"):
        session.show_thinking = word == "show"
    elif word:
        err_console.print("Usage: /think on|off (let the model think) or /think show|hide.")
        return True
    thinking = "on" if session.think else "off (faster)"
    shown = "shown" if session.show_thinking else "hidden"
    err_console.print(f"Thinking: {thinking}; display: {shown}")
    config = shell.config.provider(session.provider)
    if not session.think and THINK_STYLES[backend_kind(session.provider, config.base_url)] == (
        "none"
    ):
        err_console.print(
            "[dim]This backend has no known way to switch thinking off; "
            "the model may still think.[/dim]"
        )
    return True


def _profile(shell: Shell, arg: str) -> bool:
    model = shell.session.model
    if model is None:
        err_console.print("No model chosen. /model NAME picks one.")
        return True
    name = shell.session.provider
    config = shell.config.provider(name)
    if config.is_remote:
        err_console.print(
            f"{escape(name)} is a remote backend: Kestrel does not ask it about models."
        )
        return True
    cache = ProfileCache(cache_path(shell.env))
    known = cache.get(config.base_url, model)
    if arg == "probe" or known is None:
        known = shell.run_async(agent_run.probe_profile(name, config.base_url, model, known))
        cache.save(known)
    elif arg:
        err_console.print("Usage: /profile, or /profile probe to ask the backend again.")
        return True
    for line in describe_profile(known, shell.session.agent.context.window):
        err_console.print(line, highlight=False)
    return True


def _agents(shell: Shell, arg: str) -> bool:
    for name, where in list_agents(shell.env).items():
        marker = "*" if name == shell.session.agent.name else " "
        err_console.print(f" {marker} {escape(name):<12} [dim]{escape(where)}[/dim]")
    return True


def _agent(shell: Shell, arg: str, *, compact: bool = False) -> bool:
    words = arg.split()
    trusted = "--trust-agent" in words
    names = [w for w in words if w != "--trust-agent"]
    if not names:
        agent = shell.session.agent
        err_console.print(f"Agent: {escape(agent.name)}. {escape(agent.description)}")
        err_console.print("[dim]/agent NAME switches agents. /tools shows permissions.[/dim]")
        return _agents(shell, "")
    try:
        agent = load_agent(names[0], shell.env, trusted=trusted)
    except AgentError as exc:
        err_console.print(f"[red]{escape(str(exc))}[/red]")
        return True
    shell.session.agent = agent
    if agent.model:
        shell.session.model = agent.model[0]
    if compact:
        err_console.print(f"  Chat · {escape(str(shell.workspace.root))}", style="cyan")
        return True
    model = shell.session.model or "no model"
    err_console.print(f"Agent: {escape(agent.name)} ({escape(model)}). {escape(agent.description)}")
    err_console.print(f"[dim]tools: {escape(', '.join(agent.tools) or 'none')}[/dim]")
    return True


def _tools(shell: Shell, arg: str) -> bool:
    agent = shell.session.agent
    if not agent.tools:
        err_console.print(f"Agent {escape(agent.name)} has no tools.")
    for name in agent.tools:
        spec = BUILTIN_TOOLS[name].spec
        level = agent.permissions.get(name, spec.permission)
        if spec.confirm_if_true:
            level += f" ({spec.confirm_if_true}: confirm)"
        err_console.print(
            f"  [bold]{name:<12}[/bold] [dim]{escape(level):<22}[/dim] {escape(spec.description)}"
        )
    for server, wanted in agent.mcp.items():
        allow = shell.config.mcp_servers[server].allow if server in shell.config.mcp_servers else []
        for name in wanted:
            level = "allow (config)" if name in allow else "confirm"
            shown = tool_name(server, name) if name != "*" else f"{server}__* (all its tools)"
            err_console.print(f"  [bold]{escape(shown)}[/bold] [dim]{level}[/dim]")
    return True


def _context(shell: Shell, arg: str) -> bool:
    ctx = shell.session.conversation
    prompt = ctx.build()
    err_console.print(
        f"  Estimated context   {prompt.est_tokens:,} / {ctx.window:,}", style="bold cyan"
    )
    for label, num in [
        ("Instructions", estimate_tokens(prompt.messages[:1]) if ctx.system_prompt else 0),
        ("Tools", estimate_tool_tokens(ctx.tools)),
        (
            "Conversation",
            estimate_tokens(prompt.messages[1:] if ctx.system_prompt else prompt.messages),
        ),
        ("Reply reserve", ctx.response_reserve),
        ("Available", max(0, ctx.window - ctx.response_reserve - prompt.est_tokens)),
    ]:
        err_console.print(f"  {label:<16} {num:>6,}  " + "━" * round(26 * num / ctx.window))
    return True


def _cloud_mode(shell: Shell, name: str) -> bool:
    """Change tools without letting agent routing override OpenRouter."""
    try:
        agent = load_agent(name, shell.env)
    except AgentError as exc:
        err_console.print(escape(str(exc)), style="red")
        return True
    current = shell.session.agent
    if not current.tools and not current.mcp and (agent.tools or agent.mcp):
        warning = f"Enable {name} tools? Files and results may go to OpenRouter automatically."
        if (
            not shell.box
            or shell.run_async(
                shell.box.choose(
                    warning,
                    [("enable", "Enable tools"), ("", "Cancel")],
                )
            )
            != "enable"
        ):
            return True
    shell.session.agent = agent.model_copy(update={"provider": None, "model": []})
    if shell.shared_chat and shell.local_session:
        shell.local_session.agent = agent
        if agent.model:
            shell.local_session.model = agent.model[0]
    err_console.print(f"CLOUD · {name} · {escape(shell.session.model or '')}", style="bold magenta")
    return True


def _chat(shell: Shell, arg: str) -> bool:
    if shell.chat_model:
        return _cloud_mode(shell, "default")
    return _agent(shell, "default", compact=True)


def _code(shell: Shell, arg: str) -> bool:
    if shell.chat_model:
        if arg:
            err_console.print("Use /code here. Choose a local model with /model to change folders.")
            return True
        return _cloud_mode(shell, "coder")
    try:
        agent = load_agent("coder", shell.env)
        if arg:
            _switch_folder(shell, arg)
    except (AgentError, PathNotAllowedError, OSError) as exc:
        err_console.print(escape(str(exc)), style="red")
        return True
    shell.session.agent = agent
    if agent.model:
        shell.session.model = agent.model[0]
    err_console.print(
        f"  Coding in {escape(str(shell.workspace.root))} · /chat to return", style="cyan"
    )
    return True


def _switch_folder(shell: Shell, name: str) -> None:
    previous = shell.workspace.root
    shell.narrow(name)
    if previous != shell.workspace.root and shell.session.history:
        _clear(shell, "")


def _workspace(shell: Shell, arg: str) -> bool:
    """Show the agents' folder; `/workspace NAME` narrows it to a folder inside the
    workspace (a repo you copied there), `/workspace` alone goes back to all of it."""
    name = arg.strip()
    if name in ("/", "~", ".."):
        name = ""
    elif Path(name).expanduser().is_absolute():  # a full path inside the workspace is fine
        full = Path(name).expanduser().resolve()
        name = shell.top.relative(full) if full.is_relative_to(shell.top.root) else name
    try:
        _switch_folder(shell, name)
    except PathNotAllowedError as exc:
        err_console.print(f"[red]{escape(str(exc))}[/red]")
        folders = sorted(
            p.name for p in shell.top.root.iterdir() if p.is_dir() and not p.name.startswith(".")
        )
        if folders:
            err_console.print(f"[dim]Folders in the workspace: {escape(', '.join(folders))}[/dim]")
        return True
    if shell.workspace.root == shell.top.root:
        err_console.print(f"Agents use the whole workspace: {shell.top.root}")
        err_console.print("[dim]/workspace NAME limits them to one folder in it (a repo).[/dim]")
    else:
        err_console.print(
            f"Agents now use only {shell.workspace.root}; paths start there. "
            "Files must be read again before an edit. /workspace / goes back."
        )
    return True


def _trace(shell: Shell, arg: str) -> bool:
    words = arg.split()
    full = "--full" in words
    words = [w for w in words if w != "--full"]
    prompt_step: int | None = None
    if "--prompt" in words:
        at = words.index("--prompt")
        if at + 1 >= len(words) or not words[at + 1].isdigit():
            err_console.print("Usage: /trace [id] --prompt STEP")
            return True
        prompt_step = int(words[at + 1])
        del words[at : at + 2]
    directory = runs_dir(shell.env)
    if words == ["list"]:
        print_run_list(directory, console)
        return True
    if words[:1] == ["session"]:
        sid = words[1] if len(words) > 1 else shell.session.session_id
        runs = shell.sessions.runs(sid) if sid else []
        if not runs:
            err_console.print("No runs saved for that session yet.")
            return True
        print_run_list(directory, console, only=runs, title=f"Runs of session {sid}")
        return True
    wanted = words[0] if words else "last"
    path = find_run(directory, wanted)
    if path is None:
        err_console.print(f"No single run matches {escape(wanted)!r}.")
        print_run_list(directory, err_console)
        return True
    if prompt_step is not None:
        if not print_prompt(path, prompt_step, console):
            err_console.print(f"Step {prompt_step} has no logged prompt in run {path.stem}.")
        return True
    print_trace(path, console, full=full)
    return True


def _report_failure(shell: Shell, arg: str) -> bool:
    words = arg.split()
    step: int | None = None
    if "--step" in words:
        at = words.index("--step")
        if at + 1 >= len(words) or not words[at + 1].isdigit():
            err_console.print("Usage: /report-failure [run] [--step N]")
            return True
        step = int(words[at + 1])
        del words[at : at + 2]
    wanted = words[0] if words else "last"
    path = find_run(runs_dir(shell.env), wanted)
    if path is None:
        err_console.print(f"No single run matches {escape(wanted)!r}. /trace list shows runs.")
        return True
    try:
        case = build_case(path, step, Redactor(shell.env).json)
    except ReportError as exc:
        err_console.print(escape(str(exc)))
        return True
    saved = write_case(case, default_data_dir(shell.env) / "reports")
    err_console.print(f"Saved that step as a test case: {saved}")
    err_console.print(
        "[dim]Secrets removed; nothing was uploaded. Fill in its expect block, then copy it "
        "to tests/fixtures/bad_outputs/ to keep it as a test.[/dim]"
    )
    return True


def _doctor(shell: Shell, arg: str) -> bool:
    providers = shell.config.providers
    skipped = [] if shell.session.cloud else [n for n, c in providers.items() if c.is_remote]
    checked = {n: c for n, c in providers.items() if n not in skipped}
    reports = shell.run_async(discover(checked, env=shell.env))
    print_reports(reports, err_console)
    if skipped:
        err_console.print(
            f"[dim]Not contacted (cloud is off): {escape(', '.join(skipped))}. /cloud on "
            "to include them.[/dim]"
        )
    return True


COMMANDS: dict[str, Command] = {
    "color": Command(_color, "/color on|off", "change terminal colors for this session"),
    "chat": Command(_chat, "/chat", "return to normal chat"),
    "code": Command(_code, "/code [NAME]", "use the coder here or in a subfolder"),
    "context": Command(_context, "/context", "show context usage"),
    "help": Command(_help, "/help [all]", "show commands"),
    "model": Command(_model, "/model [name]", "switch local or cloud models · /model search NAME"),
    "provider": Command(_provider, "/provider [name]", "list backends, or switch"),
    "ladder": Command(_ladder, "/ladder [models|off]", "show or set the models to step up to"),
    "up": Command(_up, "/up", "start the next message on the next model up"),
    "retry": Command(_retry, "/retry [up]", "send your last message again (up: on a bigger model)"),
    "cloud": Command(_cloud, "/cloud", "OpenRouter setup, key, forget or escalation on/off"),
    "think": Command(_think, "/think [on|off|show|hide]", "let the model think; show it"),
    "profile": Command(_profile, "/profile [probe]", "what Kestrel knows about this model"),
    "agent": Command(_agent, "/agent [name]", "show or switch the agent (keeps the conversation)"),
    "tools": Command(_tools, "/tools", "the agent's tools and their permissions"),
    "workspace": Command(_workspace, "/workspace [NAME]", "choose folder · /workspace / resets"),
    "trace": Command(
        _trace, "/trace [id] [--full]", "show a run step by step (/trace list, --prompt N)"
    ),
    "report-failure": Command(
        _report_failure, "/report-failure [id]", "save a bad step as a test case (--step N)"
    ),
    "clear": Command(_clear, "/clear", "start a new conversation (the old one stays saved)"),
    "mcp": Command(_mcp, "/mcp [tools|restart] [name]", "MCP servers and their tools"),
    "resume": Command(_resume, "/resume [list|id|last]", "list or resume saved conversations"),
    "doctor": Command(_doctor, "/doctor", "check which backends are running"),
    "exit": Command(_exit, "/exit", "leave (also Ctrl-D)"),
}
