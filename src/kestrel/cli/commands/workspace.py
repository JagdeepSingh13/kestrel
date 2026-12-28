"""Select the agent, workspace and tools for the current session."""

from pathlib import Path
from tempfile import TemporaryDirectory

from rich.markup import escape

from kestrel.agents.loader import AgentError, load_agent, load_builtin
from kestrel.cli.commands.history import clear
from kestrel.cli.shell import Session, Shell
from kestrel.cli.ui.output import err_console
from kestrel.core.context import estimate_tokens, estimate_tool_tokens
from kestrel.safety.paths import PathNotAllowedError, Workspace
from kestrel.tools.builtin import BUILTIN_TOOLS
from kestrel.tools.mcp import McpStartError, command_line, tool_name


def mcp(shell: Shell, arg: str) -> bool:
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
    err_console.print(
        "[dim]/tools mcp tools NAME lists a server's tools; /tools mcp restart NAME.[/dim]"
    )
    return True


def tools(shell: Shell, arg: str) -> bool:
    agent = shell.session.agent
    if shell.session.team:
        err_console.print("Explorer and Reviewer · read-only · list_dir, search_files, read_file")
        err_console.print("Coder")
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


def context(shell: Shell, arg: str) -> bool:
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
        shell.local_session.team = False
        shell.local_session.agent = agent
        if agent.model:
            shell.local_session.model = agent.model[0]
    err_console.print(f"CLOUD · {name} · {escape(shell.session.model or '')}", style="bold magenta")
    return True


def chat(shell: Shell, arg: str) -> bool:
    if shell.chat_model:
        return _cloud_mode(shell, "default")
    try:
        agent = load_agent("default", shell.env)
    except AgentError as exc:
        err_console.print(escape(str(exc)), style="red")
        return True
    shell.session.team = False
    shell.session.agent = agent
    if agent.model:
        shell.session.model = agent.model[0]
    err_console.print(f"  Chat · {escape(str(shell.workspace.root))}", style="cyan")
    return True


def team(shell: Shell, arg: str) -> bool:
    if shell.config.provider(shell.session.provider).is_remote:
        err_console.print("Choose a local model with /model to use /team.")
        return True
    if arg == "demo" or arg.startswith("demo "):
        choice = arg[4:].strip()
        if not choice and shell.box:
            choice = shell.run_async(
                shell.box.choose(
                    "Try the team in a temporary project",
                    [
                        ("repair", "Repair a failing test"),
                        ("review", "Find a bug missed by passing tests"),
                        ("", "Cancel"),
                    ],
                )
            )
            if not choice:
                return True
        if choice not in ("repair", "review"):
            err_console.print("Try /team demo repair or /team demo review.")
            return True
        _demo(shell, choice)
        return True
    shell.session.agent = load_builtin("coder")
    shell.session.team = True
    shell.session.up = 0
    err_console.print(
        f"Team · {escape(str(shell.workspace.root))} · local · explorer → coder → reviewer\n"
        "Enter a task · /team demo to try · /code or /chat to leave",
        style="cyan",
    )
    if arg:
        shell.send(arg)
    return True


def _demo(shell: Shell, choice: str) -> None:
    """Use a separate session so the demo cannot reuse project history or file reads."""
    with TemporaryDirectory(prefix="kestrel-team-") as folder:
        root = Path(folder)
        project = root / "project"
        project.mkdir()
        repair = choice == "repair"
        expression = (
            "sum(values) / (len(values) - 1)"
            if repair
            else "0 if len(values) == 1 else sum(values) / len(values)"
        )
        (project / "stats.py").write_text(
            "def mean(values):\n    if not values:\n        raise ValueError('empty')\n"
            f"    return {expression}\n"
        )
        (project / "test_stats.py").write_text(
            "import unittest\nfrom stats import mean\n\nclass TestMean(unittest.TestCase):\n"
            "    def test_mean(self):\n        self.assertEqual(mean([2, 4, 6]), 4)\n"
            "    def test_empty(self):\n        self.assertRaises(ValueError, mean, [])\n"
        )
        demo = Shell(
            shell.config,
            Session(
                shell.session.provider, shell.session.model, agent=load_builtin("coder"), team=True
            ),
            open_provider=shell.open_provider,
            env={**shell.env, "KESTREL_DATA_DIR": str(root / "data")},
            workspace=Workspace(project),
        )
        demo.box = shell.box
        task = (
            "Fix mean in stats.py without changing tests. Run python3 -m unittest."
            if repair
            else "Read only. Does mean in stats.py compute the arithmetic mean for every nonempty "
            "list of floats? Check test_stats.py for gaps."
        )
        err_console.print(f"Temporary project · {escape(str(project))}\n{task}", style="cyan")
        if repair:
            err_console.print("Approved shell commands can access files outside this folder.")
        else:
            # A read-only demo never needs permission to execute model-supplied commands.
            demo.session.agent = demo.session.agent.model_copy(
                update={"tools": ["read_file", "search_files"], "permissions": {}}
            )
        demo.send(task)
        if not repair:
            err_console.print("Planted bug · mean([5.0]) returns 0 instead of 5.0.", markup=False)
    err_console.print(f"Demo closed · back in {escape(str(shell.workspace.root))}")


def code(shell: Shell, arg: str) -> bool:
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
    shell.session.team = False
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
        clear(shell, "")


def switch_workspace(shell: Shell, arg: str) -> bool:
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
