"""Manage interactive chat sessions and shell commands."""

import asyncio
import contextlib
import sqlite3
from collections.abc import Callable, Coroutine, Mapping
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from pathlib import Path

from rich.markup import escape
from rich.text import Text

from kestrel.__about__ import __version__
from kestrel.agents.loader import load_builtin
from kestrel.agents.schema import AgentConfig
from kestrel.cli.agent_run import start_run
from kestrel.cli.ui.frontend import BottomBox
from kestrel.cli.ui.output import err_console
from kestrel.core.config import ConfigError, KestrelConfig, default_data_dir
from kestrel.core.context import NOTE_PREFIX, ContextManager, wrap_untrusted
from kestrel.core.types import Message, Provider, ProviderError, Role, StopReason
from kestrel.ladder import OpenProvider, ladder_home, parse_rung
from kestrel.memory.sessions import SessionInfo, SessionStore, new_session_id, sessions_db
from kestrel.providers.openrouter import RemoteModel
from kestrel.safety.paths import PathNotAllowedError, Workspace
from kestrel.safety.redact import Redactor
from kestrel.team import Handoff, TeamResult
from kestrel.tools.mcp import McpHub
from kestrel.tools.registry import FileStamp

type ReadLine = Callable[[str], str]
"""Show a prompt, return the typed line. Raises EOFError (Ctrl-D) or KeyboardInterrupt."""


@dataclass
class Session:
    """What the shell remembers between lines."""

    provider: str
    model: str | None
    agent: AgentConfig = field(default_factory=lambda: AgentConfig(name="default"))
    """The active chat or coding agent."""
    team: bool = False
    show_thinking: bool = False
    """Print the model's thinking, dimmed (`/model think show|hide`)."""
    think: bool = False
    """Let the model think before answering (`/model think on|off`). Off by default: on a
    laptop, thinking can take a minute per step (owner decision, M4)."""
    conversation: ContextManager = field(default_factory=lambda: ContextManager(None))
    """Every turn so far, tool calls and results included. Trimmed when sent, never here."""
    ladder: list[str] = field(default_factory=list[str])
    """Optional escalation models, otherwise inherited from the agent."""
    up: int = 0
    """Rungs up to start the next message on (`/model up`, `/retry up`)."""
    cloud: bool = False
    """`/model cloud on`: cloud models may be used this session (each cloud step still asks)."""
    session_id: str | None = None
    """The saved session this conversation is (M5); created by its first kept turn."""
    seen_files: dict[Path, FileStamp] = field(default_factory=dict[Path, FileStamp])
    """Files the model has read in this conversation (an edit needs a fresh read)."""

    @property
    def history(self) -> list[Message]:
        """The conversation's messages."""
        return self.conversation.history


RETRY_MARK = "\n\n(Kestrel: you are answering this again"
"""Start of the note `/retry` adds to the message it sends again."""


class Shell:
    """The read, handle, repeat loop. Input and provider are injected so tests need neither
    a terminal nor a model."""

    def __init__(
        self,
        config: KestrelConfig,
        session: Session,
        *,
        open_provider: OpenProvider,
        env: Mapping[str, str],
        workspace: Workspace,
        read_line: ReadLine | None = None,
    ) -> None:
        """Create a shell; call `run()` to start it."""
        self.config = config
        self.session = session
        self.local_session: Session | None = None
        self.chat_model: RemoteModel | None = None
        self.env = env
        self.model_names: list[str] = []
        """Models last listed by `/model`, used for Tab completion."""
        self.read_line = read_line
        """Set before `run()`; the terminal version needs the shell for Tab completion."""
        self.open_provider = open_provider
        self.top = workspace
        """The workspace from config: agents never get anything outside it."""
        self.workspace = workspace
        """The folder agents use now: `top`, or a folder inside it (`/workspace NAME`)."""
        self.box: BottomBox | None = None
        """The input box fixed at the bottom of the terminal (`cli.ui.tui`), when running."""
        self.sessions = SessionStore(sessions_db(default_data_dir(env)), Redactor(env).text)
        """Where conversations are saved after every kept turn (M5)."""
        self._mcp: McpHub | None = None

    @property
    def mcp(self) -> McpHub:
        """The MCP servers of this shell, started as agents need them (M5)."""
        if self._mcp is None:
            self._mcp = McpHub(
                self.config.mcp_servers,
                workspace=self.workspace.root,
                env=self.env,
                log_dir=default_data_dir(self.env) / "mcp",
            )
        return self._mcp

    def narrow(self, name: str) -> None:
        """Let agents use only the folder `name` inside the workspace ("" for all of it).
        Raises `PathNotAllowedError` for a folder outside it or one that does not exist.
        Files must be read again before an edit; MCP servers restart in the new folder."""
        folder = self.top.resolve(name) if name else self.top.root
        if not folder.is_dir():
            raise PathNotAllowedError(f"{name} is not a folder in the workspace")
        if folder == self.workspace.root:
            return  # same folder: keep what was read and the running servers
        self.workspace = self.top if folder == self.top.root else Workspace(folder)
        self.session.seen_files.clear()
        if self._mcp is not None:
            self._mcp.close()
            self._mcp = None

    def run(self) -> None:
        """Loop until `/exit` or Ctrl-D, reading lines with `read_line` (tests, no terminal).
        In a terminal the shell runs inside `cli.ui.tui` instead, which calls `handle`."""
        read_line = self.read_line
        if read_line is None:
            raise RuntimeError("Shell.read_line must be set before run()")
        self.start()
        while True:
            try:
                line = read_line(self.prompt())
            except KeyboardInterrupt:
                continue  # Ctrl-C at the prompt only clears the line
            except EOFError:
                break
            if not self.handle(line):
                break
        self.finish()

    def start(self) -> None:
        """Pick a model if none is set, then show the welcome panel."""
        if self.session.model is None:
            self._pick_first_model()
        self._banner()

    @property
    def shared_chat(self) -> bool:
        return self.local_session is not None and (
            self.session.conversation is self.local_session.conversation
        )

    def handle(self, line: str) -> bool:
        """Run one typed line: a /command or a message to the agent. False means leave."""
        from kestrel.cli.commands.registry import run_command

        line = line.strip()
        if not line:
            return True
        if line.startswith("/"):
            return run_command(self, line)
        self.send(line)
        return True

    def finish(self) -> None:
        """Stop MCP servers, say goodbye."""
        if self._mcp is not None:
            self._mcp.close()
        err_console.print("[dim]Bye.[/dim]")

    def prompt(self) -> str:
        """The status line under the input box: model, agent, how full the context is."""
        session = self.session
        wanted = session.agent.context.window
        # After a turn the conversation holds the window really used (the backend's
        # loaded one can be smaller than the agent asks for).
        window = min(wanted, session.conversation.window) if session.history else wanted
        used = session.conversation.build().est_tokens if session.history else 0
        small = " (backend loaded it small: /model info)" if window < wanted else ""
        inside = self.top.relative(self.workspace.root)
        folder = f" · in {inside}" if inside != "." else ""
        mode = "chat" if session.agent.name == "default" else session.agent.name
        status = self.ladder_status()
        if not self.chat_model:
            status += " · team" if session.team else f" · {mode}"
        return (
            f"{status}{folder} · "
            f"context {min(100, round(100 * used / window))}% of {window // 1024}K{small}"
        )

    def ladder_status(self) -> str:
        """`qwen3:8b ↑ ernie-5.5-flash-preview:free (cloud on)`: where a stuck step goes."""
        model = self.session.model or "no model"
        if self.local_session is not None:
            access = "TOOLS" if self.session.agent.tools or self.session.agent.mcp else "CHAT"
            mode = "code" if self.session.agent.name == "coder" else "chat"
            return f"CLOUD {access} · {mode} · {model} · /model"
        uppers = self.ladder_names()
        if not uppers:
            return model
        top = uppers[-1]
        head, _, rest = top.partition(":")
        provider = self.config.providers.get(head) if rest else None
        shown = (rest if provider is not None else top).rsplit("/", 1)[-1]
        if provider is None or not provider.is_remote:
            return f"{model} ↑ {shown}"
        cloud_ok = self.session.cloud or self.session.agent.allow_cloud
        return f"{model} ↑ {shown} ({'cloud on' if cloud_ok else 'cloud off'})"

    def take_back_last_turn(self) -> tuple[str, str] | None:
        """Remove the last message you sent and everything after it from the conversation;
        return (that message, the answer it got). None if there is nothing to retry."""
        history = self.session.conversation.history
        task_at = max(
            (
                i
                for i, m in enumerate(history)
                if m.role is Role.user and not (m.content or "").startswith(NOTE_PREFIX)
            ),
            default=None,
        )
        if task_at is None:
            return None
        task = (history[task_at].content or "").split(RETRY_MARK, 1)[0].rstrip()
        answers = [m for m in history[task_at:] if m.role is Role.assistant and m.content]
        final = [m for m in answers if not m.tool_calls]  # the real answer, not "let me look"
        chosen = (final or answers)[-1].content if (final or answers) else ""
        answer = chosen or ""
        del history[task_at:]
        return task, answer or ""

    def send(self, text: str) -> None:
        """Give one message to the agent, with the conversation so far and its tools."""
        model = self.session.model
        if model is None:
            err_console.print(
                "[red]No model chosen.[/red] Type /model to list models, /model NAME to pick one."
            )
            return
        if self.chat_model:
            text = Redactor(self.env).text(text)
            if not self.chat_model.free:
                tokens = self.session.conversation.build().est_tokens + len(text) // 3 + 100
                err_console.print(
                    "Estimated token cost "
                    + self.chat_model.estimate(tokens)
                    + " · actual cost varies."
                )
        agent = self.session.agent
        name = agent.provider or self.session.provider
        try:
            home = ladder_home(self.config, agent.provider)
            uppers = [parse_rung(n, self.config, home) for n in self.ladder_names()]
            if uppers:  # with a ladder, every model name says where it runs
                first = parse_rung(model, self.config, home)
                name, model = first.provider, first.model
            provider_config = self.config.provider(name)
        except (ConfigError, ValueError) as exc:
            err_console.print(f"[red]{escape(str(exc))}[/red]")
            return
        handoff = Handoff() if self.session.team else None
        explorer = None
        if handoff:
            if provider_config.is_remote or self.chat_model or uppers:
                err_console.print(
                    "Team requires a single local model. Use /model or leave with /code."
                )
                return
            err_console.print("1/3  Explorer · read-only", style="bold cyan")
            self.session.session_id = self.session.session_id or new_session_id()
            explorer = start_run(
                text,
                agent=load_builtin("explorer"),
                workspace=self.workspace,
                provider_name=name,
                provider_config=provider_config,
                open_provider=self.open_provider,
                model=model,
                env=self.env,
                session_id=self.session.session_id,
                box=self.box,
            )
            if explorer is None or explorer.stopped_reason in (
                StopReason.error,
                StopReason.cancelled,
            ):
                err_console.print("Exploration stopped. Coding skipped.")
                return
            if explorer.stopped_reason != StopReason.final:
                err_console.print("Explorer reached its limit. Continuing without notes.")
            err_console.print("2/3  Coder", style="bold cyan")
        before = len(self.session.history)
        if self.session.session_id is None:
            self.session.session_id = new_session_id()
        result = start_run(
            text,
            explorer=explorer,
            agent=agent,
            workspace=self.workspace,
            provider_name=name,
            provider_config=provider_config,
            open_provider=self.open_provider,
            model=model,
            env=self.env,
            show_thinking=self.session.show_thinking,
            think=None if self.session.think else False,
            conversation=self.session.conversation,
            seen_files=self.session.seen_files,
            uppers=uppers,
            start=self.session.up,
            cloud=self.session.cloud,
            cloud_chat=self.chat_model is not None,
            session_id=self.session.session_id,
            mcp_hub=self.mcp if self.session.agent.mcp else None,
            box=self.box,
            observe=handoff.coding if handoff else None,
        )
        self.session.up = 0  # /model up is for one message
        kept = len(self.session.history) > before
        if kept:
            self.save_session(result.run_id if result else None)
            if explorer and self.session.session_id:
                with contextlib.suppress(sqlite3.Error):
                    self.sessions.add_run(self.session.session_id, explorer.run_id)
        elif result is not None and self.session.session_id:
            with contextlib.suppress(sqlite3.Error):  # saving is a convenience
                self.sessions.add_run(self.session.session_id, result.run_id)
        if result is None or result.stopped_reason is StopReason.error:
            err_console.print("[dim]That turn was not kept.[/dim]")

        if not handoff:
            return
        if result is None or result.stopped_reason != StopReason.final:
            err_console.print("Coder stopped early. Review skipped.")
            return
        err_console.print("3/3  Reviewer · read-only", style="bold cyan")
        review = start_run(
            handoff.request(text),
            agent=load_builtin("reviewer"),
            workspace=self.workspace,
            provider_name=name,
            provider_config=provider_config,
            open_provider=self.open_provider,
            model=model,
            env=self.env,
            session_id=self.session.session_id,
            box=self.box,
            observe=handoff.reviewing,
        )
        if review is None:
            err_console.print("Review stopped. Coder turn kept.")
            return
        team = TeamResult(result, review, handoff.inspected, explorer)
        err_console.print(f"Team total {team.tokens:,} tokens · advisory review only")
        if not handoff.inspected or review.stopped_reason != StopReason.final:
            err_console.print("Review incomplete. No finished review with a successful file read.")
        elif review.answer and kept:
            # Preserve the finding for follow-ups without importing reviewer tool history.
            last = self.session.history[-1]
            note = wrap_untrusted("reviewer", review.answer[:2400])
            self.session.history[-1] = last.model_copy(
                update={"content": f"{last.content or ''}\n\n{note}"}
            )
        self.save_session(review.run_id)

    def resume(self, info: SessionInfo, messages: list[Message]) -> None:
        """Continue a saved conversation: its messages, agent, model and ladder."""
        from kestrel.agents.loader import AgentError, load_agent  # agents imports cli

        session = self.session
        session.conversation.clear()
        session.conversation.history.extend(messages)
        session.session_id = info.id
        session.seen_files.clear()  # files must be read again before an edit
        try:
            session.team = info.agent == "@team"
            session.agent = (
                load_builtin("coder") if session.team else load_agent(info.agent, self.env)
            )
        except AgentError as exc:
            err_console.print(
                f"[yellow]Could not load agent {escape(info.agent)} ({escape(str(exc))}); "
                f"keeping {escape(session.agent.name)}.[/yellow]"
            )
        if (
            info.provider in self.config.providers
            and not self.config.providers[info.provider].is_remote
        ):
            session.provider = info.provider
        session.model = info.model or session.model
        session.ladder = [
            n
            for n in info.ladder
            if not n.startswith("openrouter:") or "openrouter" in self.config.providers
        ]
        if info.workspace != str(self.workspace.root):
            saved = Path(info.workspace)
            try:
                self.narrow(self.top.relative(saved) if saved.is_relative_to(self.top.root) else "")
                err_console.print(f"Folder: {escape(_home(self.workspace.root))}")
            except PathNotAllowedError:
                pass
            if self.workspace.root != saved:
                err_console.print(
                    f"[yellow]That session used another folder ({escape(info.workspace)}); "
                    f"agents now use {escape(_home(self.workspace.root))}.[/yellow]"
                )
        err_console.print(
            f"Resumed {info.id}: {escape(info.title)} ({info.messages} messages, agent "
            f"{escape(session.agent.name)}, {escape(session.model or 'no model')})."
        )
        last = next(
            (m.content for m in reversed(messages) if m.role is Role.assistant and m.content), None
        )
        if last:
            err_console.print(f"[dim]Last answer: {escape(' '.join(last.split())[:200])}[/dim]")

    def save_session(self, run_id: str | None = None) -> None:
        """Save the conversation as it is now (after a kept turn, a retry, a resume)."""
        session = self.session
        if self.local_session is not None:
            if not self.shared_chat:
                return
            # Resume shared conversations locally, never reconnect without consent.
            self.local_session.session_id = session.session_id
            session = self.local_session
        if not session.history:
            return
        session.session_id = session.session_id or new_session_id()
        try:
            self.sessions.save(
                session.session_id,
                workspace=str(self.workspace.root),
                agent="@team" if session.team else session.agent.name,
                provider=session.provider,
                model=session.model or "",
                ladder=list(session.ladder),
                messages=list(session.history),
                run_id=run_id,
            )
        except sqlite3.Error as exc:  # saving is a convenience; the chat goes on
            err_console.print(f"[yellow]Could not save the session:[/yellow] {escape(str(exc))}")

    def ladder_names(self) -> list[str]:
        """Return the session or agent escalation models."""
        if self.session.team:
            return []
        if self.session.ladder:
            return list(self.session.ladder)
        models = self.session.agent.model
        return [m for m in models[1:] if m != self.session.model] if len(models) > 1 else []

    def run_async[T](self, work: Coroutine[object, object, T]) -> T:
        """Run one piece of async work to completion (commands use this too)."""
        return asyncio.run(work)

    def provider(self) -> AbstractAsyncContextManager[Provider]:
        """Open the session's current provider."""
        name = self.session.provider
        return self.open_provider(name, self.config.provider(name))

    def _pick_first_model(self) -> None:
        """No model configured: use the first one the backend lists, if it is running."""

        async def list_models() -> list[str]:
            async with self.provider() as provider:
                return await provider.list_models()

        try:
            self.model_names = self.run_async(list_models())
        except ProviderError:
            return  # the banner says "none"; kestrel doctor explains
        if self.model_names:
            self.session.model = self.model_names[0]

    def _banner(self) -> None:
        provider = self.config.provider(self.session.provider)
        err_console.print(
            Text.assemble(
                (f"    ▀█▄     ▄▀    Kestrel {__version__}  ·  Project mode\n", "bold #ff985e"),
                (
                    "      ▀██▄█▀      "
                    + (self.session.model or "no model · /model")
                    + "  ·  "
                    + self.session.provider
                    + "\n",
                    "bold green",
                ),
                ("     ▄█▀          " + _home(self.workspace.root) + "\n\n", "dim"),
                ("  Type a message to start. Tools and file changes are real.\n", "bold"),
                (
                    "  /team   explore → code → review    /code   solo    /chat    /team demo\n",
                    "cyan",
                ),
                (
                    "  Esc     stop a task   Ctrl+D or /exit   quit   /resume last   continue\n",
                    "dim",
                ),
            )
        )
        if provider.is_remote:
            err_console.print(
                f"[bold yellow]REMOTE[/bold yellow] {escape(provider.base_url)}: "
                "your messages leave this machine."
            )


def _home(path: Path) -> str:
    """`~/Desktop/kestrel/workspace` instead of the full home path."""
    try:
        return "~/" + path.relative_to(Path.home()).as_posix()
    except ValueError:
        return str(path)
