"""Slash commands for the interactive shell. Add a command: write a handler, add a row."""

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from rich.markup import escape
from rich.table import Table

from kestrel.agents.loader import AgentError, list_agents, load_agent
from kestrel.cli import model_commands, routing_commands
from kestrel.cli.output import console, err_console, print_reports
from kestrel.cli.report import ReportError, build_case, write_case
from kestrel.cli.shell import Shell
from kestrel.cli.trace import (
    inspection,
    print_comparison,
    print_prompt,
    print_run_list,
    print_trace,
)
from kestrel.core.config import default_data_dir
from kestrel.core.context import estimate_tokens, estimate_tool_tokens
from kestrel.core.events import find_run, runs_dir
from kestrel.providers.discovery import discover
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
    if "--compare" in words:
        at = words.index("--compare")
        if (
            at + 2 != len(words)
            or at > 1
            or any(word.startswith("--") for i, word in enumerate(words) if i != at)
        ):
            err_console.print("Usage: /trace [id] --compare OTHER")
            return True
        wanted = words[0] if at else "last"
        path = find_run(runs_dir(shell.env), wanted)
        if path is None:
            err_console.print(f"No single run matches {escape(wanted)!r}.")
            return True
        try:
            print_comparison(inspection(path, words[-1]), console)
        except LookupError as exc:
            err_console.print(str(exc), markup=False)
        except (OSError, ValueError):
            err_console.print("Could not read the run log. It may be empty or damaged.")
        return True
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
    "model": Command(
        model_commands.model, "/model [name]", "switch local or cloud models · /model search NAME"
    ),
    "provider": Command(routing_commands.provider, "/provider [name]", "list backends, or switch"),
    "ladder": Command(
        routing_commands.ladder, "/ladder [models|off]", "show or set the models to step up to"
    ),
    "up": Command(routing_commands.up, "/up", "start the next message on the next model up"),
    "retry": Command(
        routing_commands.retry,
        "/retry [up]",
        "send your last message again (up: on a bigger model)",
    ),
    "cloud": Command(
        model_commands.cloud, "/cloud", "OpenRouter setup, key, forget or escalation on/off"
    ),
    "think": Command(
        routing_commands.think, "/think [on|off|show|hide]", "let the model think; show it"
    ),
    "profile": Command(
        routing_commands.profile, "/profile [probe]", "what Kestrel knows about this model"
    ),
    "agent": Command(_agent, "/agent [name]", "show or switch the agent (keeps the conversation)"),
    "tools": Command(_tools, "/tools", "the agent's tools and their permissions"),
    "workspace": Command(_workspace, "/workspace [NAME]", "choose folder · /workspace / resets"),
    "trace": Command(
        _trace, "/trace [id] [--full]", "inspect runs (list, --prompt N, --compare ID)"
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
