"""One command list for dispatch, help and completion."""

from collections.abc import Callable
from dataclasses import dataclass

from rich.markup import escape

from kestrel.cli.commands import history, models, routing, workspace
from kestrel.cli.shell import Shell
from kestrel.cli.ui.output import err_console

type Handler = Callable[[Shell, str], bool]


@dataclass(frozen=True)
class Command:
    handler: Handler
    help: str
    local_only: bool = False
    options: tuple[str, ...] = ()


def command_names(cloud: bool) -> list[str]:
    return [name for name, cmd in COMMANDS.items() if not (cloud and cmd.local_only)]


def run_command(shell: Shell, line: str) -> bool:
    name, _, arg = line[1:].partition(" ")
    name = name.lower()
    arg = arg.strip()
    word, _, rest = arg.partition(" ")
    sub = SUBCOMMANDS.get(name, {}).get(word)
    command = sub or COMMANDS.get(name)
    if command is None:
        err_console.print(f"Unknown command /{escape(name)}. Type /help for the list.")
        return True
    if shell.chat_model and command.local_only:
        err_console.print("Choose a local model with /model to use this command.")
        return True
    return command.handler(shell, rest.strip() if sub else arg)


def _help(shell: Shell, arg: str) -> bool:
    cloud = bool(shell.chat_model)
    for name in command_names(cloud):
        command = COMMANDS[name]
        options = [
            key for key, sub in SUBCOMMANDS.get(name, {}).items() if not (cloud and sub.local_only)
        ]
        suffix = f"  [dim]{' · '.join(options)}[/dim]" if options else ""
        err_console.print(f"  [bold cyan]/{name:<11}[/bold cyan] {command.help}{suffix}")
    return True


def _exit(shell: Shell, arg: str) -> bool:
    return False


COMMANDS = {
    "model": Command(models.model, "Local or OpenRouter", options=("search",)),
    "chat": Command(workspace.chat, "Return to chat"),
    "code": Command(workspace.code, "Start coding here or in a subfolder"),
    "team": Command(
        workspace.team,
        "Explore, code, review · /team demo to try",
        local_only=True,
        options=("demo",),
    ),
    "tools": Command(workspace.tools, "Inspect tools and permissions"),
    "workspace": Command(
        workspace.switch_workspace, "Choose a folder or reset with /", local_only=True
    ),
    "clear": Command(history.clear, "Start a new conversation"),
    "resume": Command(
        history.resume, "Resume a saved chat", local_only=True, options=("list", "last")
    ),
    "retry": Command(
        routing.retry, "Retry the last message or use /retry up", local_only=True, options=("up",)
    ),
    "trace": Command(
        history.trace,
        "Inspect a run or /trace list",
        options=("list", "last", "session", "--full", "--prompt", "--compare"),
    ),
    "help": Command(_help, "Show commands"),
    "exit": Command(_exit, "Quit (Ctrl+D)"),
}

SUBCOMMANDS = {
    "model": {
        "info": Command(
            routing.profile, "Show model capabilities", local_only=True, options=("probe",)
        ),
        "think": Command(
            routing.think,
            "Configure reasoning",
            local_only=True,
            options=("on", "off", "show", "hide"),
        ),
        "up": Command(routing.up, "Use the next model once", local_only=True),
        "cloud": Command(
            models.cloud,
            "Manage OpenRouter",
            local_only=True,
            options=("setup", "key", "forget", "on", "off"),
        ),
    },
    "tools": {
        "context": Command(workspace.context, "Show the token budget"),
        "mcp": Command(
            workspace.mcp, "Inspect MCP servers", local_only=True, options=("tools", "restart")
        ),
    },
    "trace": {
        "export": Command(
            history.report_failure,
            "Save a redacted test case",
            local_only=True,
            options=("--step",),
        ),
    },
}
