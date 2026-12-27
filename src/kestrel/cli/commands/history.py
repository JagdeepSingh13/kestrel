"""Manage conversations, inspect runs and export failure cases."""

import sqlite3

from rich.markup import escape
from rich.table import Table

from kestrel.cli.commands.report import ReportError, build_case, write_case
from kestrel.cli.shell import Shell
from kestrel.cli.ui.output import console, err_console
from kestrel.cli.ui.trace import (
    print_run_list,
    show_run,
)
from kestrel.core.config import default_data_dir
from kestrel.core.events import find_run, runs_dir
from kestrel.safety.redact import Redactor


def clear(shell: Shell, arg: str) -> bool:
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


def resume(shell: Shell, arg: str) -> bool:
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


def trace(shell: Shell, arg: str) -> bool:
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
        show_run(runs_dir(shell.env), wanted, compare=words[-1])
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
    show_run(directory, wanted, prompt=prompt_step, full=full)
    return True


def report_failure(shell: Shell, arg: str) -> bool:
    words = arg.split()
    step: int | None = None
    if "--step" in words:
        at = words.index("--step")
        if at + 1 >= len(words) or not words[at + 1].isdigit():
            err_console.print("Usage: /trace export [run] [--step N]")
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
