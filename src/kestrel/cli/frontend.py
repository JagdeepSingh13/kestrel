"""CliFrontend: shows a run in the terminal (implements `core.types.Frontend`).

Each tool call is one line `⏺ tool(arg)` with a short result under `⎿`. In the shell
(`box` set) the spinner, the permission menu and questions go through the bottom input
box, and the answer is printed as markdown once complete. Without it (`kestrel run`) the
output is plain: the answer streams as text, questions are typed answers. The answer goes
to stdout, everything else to stderr, so `kestrel run ... > file` captures just the answer.
"""

import json
import time
from collections.abc import Callable, Sequence
from typing import Protocol
from urllib.parse import urlsplit

from rich.console import Console, Group, RenderableType
from rich.markdown import Markdown
from rich.markup import escape
from rich.panel import Panel
from rich.prompt import Prompt
from rich.status import Status
from rich.syntax import Syntax
from rich.table import Table
from rich.text import Text

from kestrel.cli.output import console, err_console
from kestrel.core.types import (
    ConfirmAnswer,
    Event,
    EventType,
    JSONObject,
    JSONValue,
    ToolCall,
    ToolSpec,
)

PREVIEW_LINES = 3
CONFIRM_PREVIEW_LINES = 15
ARG_CHARS = 60


class BottomBox(Protocol):
    """The shell's input box that stays at the bottom while a turn runs (`cli.tui`).
    When there is one, the spinner, menus and questions go through it."""

    def set_partial(self, text: str) -> None:
        """Preview the latest streamed text."""
        ...

    def set_activity(self, label: str | None) -> None:
        """Show `label` with a spinner above the box; None hides it."""
        ...

    def set_cancel(self, cancel: Callable[[], None] | None) -> None:
        """What Esc should call to stop the running turn."""
        ...

    async def secret(self) -> str:
        """Read a credential outside the regular input buffer."""
        ...

    async def choose(self, question: str, options: Sequence[tuple[str, str]]) -> str:
        """Arrow-key menu above the box; returns the picked option's value."""
        ...

    async def ask(self, question: str) -> str:
        """Use the box to get a typed answer."""
        ...


class CliFrontend:
    """Prints events as they happen."""

    def __init__(
        self,
        *,
        show_thinking: bool = False,
        box: BottomBox | None = None,
    ) -> None:
        """`show_thinking` prints the model's reasoning, dimmed. `box`: the shell's bottom
        input box, if it is running."""
        self.show_thinking = show_thinking
        self.box = box
        self._spinner: Status | None = None
        self.label = ""
        """What the spinner says (Working, Thinking, Running TOOL)."""
        self.since = 0.0
        self._printed_text = False
        self._printed_thinking = False
        self._answer = ""
        self._thinking = ""
        self._reply = ""
        """The latest reply's text (empty if it had none)."""
        self._before_nudge: str | None = None
        """The answer that was nudged, until the next one is printed."""

    def on_event(self, event: Event) -> None:
        """Render one event."""
        data = event.data
        match event.type:
            case EventType.model_request:
                self._printed_text = self._printed_thinking = False
                self._answer = self._thinking = ""
                self._spin("Working")
            case EventType.model_delta:
                self._delta(_str(data.get("text")), _str(data.get("reasoning")))
            case EventType.model_response:
                self._reply = self._answer
                self.stop()  # with the box, this prints the finished answer
                if self._printed_text and self.box is None:
                    console.print()
                elif self._printed_thinking:
                    err_console.print()
            case EventType.tool_call:
                self.stop()
                self._before_nudge = None  # it went on to act: a later answer is new
                name, args = _str(data.get("name")), data.get("arguments")
                if name == "run_shell":
                    err_console.print(
                        Text.assemble(
                            (f"{event.step:02}  ", "dim"), ("$ ", "cyan bold"), describe_args(args)
                        )
                    )
                    self._spin("Running Bash")
                    return
                err_console.print(
                    Text.assemble(
                        ("⏺ ", "bright_yellow"),
                        (name, "bold bright_yellow"),
                        f"({describe_args(args)})",
                    ),
                    highlight=False,
                )
                self._spin(f"Running {name}")
            case EventType.tool_result:
                self.stop()
                summary = summarize_result(data.get("content"))
                if data.get("name") == "run_shell":
                    summary = shell_summary(_str(data.get("content")), _int(data.get("ms")))
                if data.get("cached"):
                    summary = "Unchanged · reused previous read"
                style = "bright_red" if data.get("is_error") else "green"
                err_console.print(_under(summary, style), highlight=False)
            case EventType.repair:
                self._stop_spinner()
                err_console.print(Text("  ✎ fixed: " + describe_fix(data), style="dim"))
            case EventType.loop_warning:
                self._stop_spinner()
                err_console.print(Text("  ! warned: " + _str(data.get("detail")), style="yellow"))
            case EventType.nudge:
                self._stop_spinner()
                self._before_nudge = self._reply
                why = {
                    "no_change": "No edit observed",
                    "failed_check": "Checks still failing",
                    "verify": "Latest edit needs verification",
                    "empty": "Empty reply",
                    "after_failure": "Tool failed and the model stopped",
                    "promise": "Action announced without a tool call",
                }.get(_str(data.get("kind")), "Incomplete reply")
                err_console.print(Text(f"  ↻ {why}. Retrying once.", style="dim"))
            case EventType.step_up:
                self._stop_spinner()
                why = _str(data.get("reason")).replace("_", " ")
                err_console.print(
                    Text(
                        f"  ↑ stepped up to {_str(data.get('to'))}: "
                        f"{why} ({_str(data.get('detail'))})",
                        style="cyan",
                    )
                )
            case EventType.step_down:
                self._stop_spinner()
                err_console.print(Text(f"  ↓ back to {_str(data.get('to'))}", style="dim cyan"))
            case EventType.web:
                self._stop_spinner()
                err_console.print(Text("     " + describe_web(data), style="dim"))
            case EventType.stuck:
                self._stop_spinner()
                err_console.print(
                    Text("  stuck: " + _str(data.get("signal")).replace("_", " "), style="yellow")
                )
            case EventType.context_trim:
                err_console.print(
                    f"  [dim]context trimmed to fit: {data.get('dropped_tool_results')} old tool "
                    f"results emptied, {data.get('dropped_messages')} old messages dropped[/dim]"
                )
            case EventType.error:
                self.stop()
                message = _str(data.get("message"))
                err_console.print(f"[red]⏺ Error:[/red] {escape(message)}")
                if "valid model" in message or "model not found" in message.lower():
                    err_console.print(
                        "[dim]  The backend does not know that model: check /provider "
                        "(which backend) and /model (which models it has).[/dim]"
                    )
            case EventType.run_end:
                self.stop()
                if (
                    self.box is None
                    or data.get("tool_calls")
                    or data.get("checks")
                    or data.get("stopped_reason") != "final"
                ):
                    err_console.print(_run_summary(event), highlight=False)
                err_console.print()
            case _:
                pass

    async def confirm(self, call: ToolCall, spec: ToolSpec) -> ConfirmAnswer:
        """Ask before a risky tool runs: yes, yes for the rest of this run, or no."""
        self.stop()
        err_console.print(
            Panel(
                confirm_preview(call, spec),
                title=f"[bold]{escape(call.name)}[/bold] wants to run",
                title_align="left",
                border_style="yellow",
                expand=False,
            )
        )
        options: list[tuple[ConfirmAnswer, str]] = [
            ("yes", "Yes"),
            ("always", f"Yes, and don't ask again for {call.name} this turn"),
            ("no", "No"),
        ]
        if self.box is None:  # `kestrel run`: a typed answer
            answer = Prompt.ask(
                r"Allow? \[y]es / \[n]o / \[a]lways this run",  # \[ : not a style tag
                choices=["y", "n", "a"],
                default="n",
                console=err_console,
                show_choices=False,
            )
            typed: dict[str, ConfirmAnswer] = {"y": "yes", "a": "always"}
            return typed.get(answer, "no")
        answers: dict[str, ConfirmAnswer] = {value: value for value, _ in options}
        picked = answers[await self.box.choose("Allow it?", options)]  # the shell's menu
        err_console.print(
            _under(
                {"yes": "allowed", "always": "allowed for this turn", "no": "refused"}[picked],
                "dim",
            )
        )
        return picked

    async def approve(self, question: str, lines: list[str]) -> ConfirmAnswer:
        """Ask before something leaves the machine (a cloud step): yes, always this run, no."""
        self.stop()
        err_console.print(
            Panel(
                "\n".join(escape(line) for line in lines),
                title=f"[bold]{escape(question)}[/bold]",
                title_align="left",
                border_style="yellow",
                expand=False,
            )
        )
        if self.box is None:
            answer = Prompt.ask(
                r"Send it? \[y]es / \[n]o / \[a]lways this run",
                choices=["y", "n", "a"],
                default="n",
                console=err_console,
                show_choices=False,
            )
            return {"y": "yes", "a": "always"}.get(answer, "no")  # type: ignore[return-value]
        options: list[tuple[ConfirmAnswer, str]] = [
            ("yes", "Yes, send it"),
            ("always", "Yes, and don't ask again this run"),
            ("no", "No, stop here"),
        ]
        answers: dict[str, ConfirmAnswer] = {value: value for value, _ in options}
        return answers[await self.box.choose("Send it?", options)]

    async def ask(self, question: str) -> str:
        """Ask the user something on the agent's behalf (`ask_user`)."""
        self.stop()
        err_console.print(Text.assemble(("⏺ ", "yellow"), question), highlight=False)
        if self.box is None:
            return Prompt.ask("  ", console=err_console)
        answer = await self.box.ask(question)
        err_console.print(_under(answer, ""), highlight=False)
        return answer

    def stop(self) -> None:
        """Stop the spinner; in the shell, print the finished answer."""
        self._stop_spinner()
        if self.box is not None:  # with a bottom box the answer is printed once, when done
            self.box.set_partial("")
            if self._thinking:
                err_console.print(Text("∴ " + self._thinking.strip(), style="dim italic"))
                self._thinking = ""
            if self._answer:
                if _same(self._answer, self._before_nudge):
                    err_console.print(Text("  (the same answer again)", style="dim"))
                else:
                    console.print(_bulleted(Markdown(self._answer)))
                self._answer, self._before_nudge = "", None

    def _stop_spinner(self) -> None:
        if self.box is not None:
            self.box.set_activity(None)
        if self._spinner is not None:
            self._spinner.stop()
            self._spinner = None

    def _spin(self, label: str) -> None:
        self.stop()
        self.label = label
        self.since = time.monotonic()
        if self.box is not None:
            self.box.set_activity(label)
            return
        self._spinner = err_console.status(_Elapsed(self), spinner="dots")
        self._spinner.start()

    def _delta(self, text: str, reasoning: str) -> None:
        if self.box is not None:  # collect; `stop` prints it above the box when done
            self._thinking += reasoning if self.show_thinking else ""
            self._answer += text
            if text:
                self.box.set_partial(self._answer)
            self.box.set_activity("Writing" if self._answer else "Thinking")
            self._printed_text = self._printed_text or bool(text)
            return
        if reasoning:
            if self.show_thinking:
                self._stop_spinner()
                if not self._printed_thinking:
                    err_console.print("∴ ", end="", style="dim")
                _raw(err_console, reasoning, style="dim italic")
                self._printed_thinking = True
            else:
                self.label = "Thinking"
        if text:
            self._stop_spinner()
            if not self._printed_text and self._printed_thinking:
                err_console.print("\n")
            self._printed_text = True
            _raw(console, text)  # plain text as it arrives


def _same(answer: str, before: str | None) -> bool:
    return before is not None and " ".join(answer.split()) == " ".join(before.split())


def _bulleted(body: RenderableType) -> Table:
    """`⏺ ` in front of the answer, with its lines indented under the text."""
    grid = Table.grid(padding=(0, 1))
    grid.add_column(width=1)
    grid.add_column()
    grid.add_row(Text("⏺", style="bold bright_cyan"), body)
    return grid


class _Elapsed:
    """Spinner text that recomputes the elapsed seconds on every refresh."""

    def __init__(self, frontend: CliFrontend) -> None:
        self.frontend = frontend

    def __rich__(self) -> Text:
        seconds = int(time.monotonic() - self.frontend.since)
        return Text(f"{self.frontend.label}… {seconds}s", style="dim")


def describe_fix(data: JSONObject) -> str:
    """`tool name read-file`, `escaped new lines in content`: one repair, in plain words."""
    kind, before = _str(data.get("kind")), data.get("before")
    labels = {
        "call_from_text": "a tool call written as text",
        "json_syntax": "broken JSON",
        "arguments_string": "arguments sent as a string",
        "unwrap_arguments": "arguments wrapped twice",
        "tool_name": f"tool name {before}",
        "coerce": f"argument type {json.dumps(before)}",
        "unknown_argument": f"dropped unknown argument {before}",
        "unescape_text": "escaped new lines",
        "one_call": f"ran only the first of {len(before) if isinstance(before, list) else 2} calls",
    }
    return labels.get(kind, kind)


def describe_args(arguments: JSONValue) -> str:
    """The one thing worth showing about a call: `data/sales.csv`, the command, the code."""
    if not isinstance(arguments, dict) or not arguments:
        return ""
    for key in ("path", "command", "code", "question"):
        value = arguments.get(key)
        if isinstance(value, str):
            first = value.strip().splitlines()[0] if value.strip() else ""
            more = "…" if len(first) > ARG_CHARS or first != value.strip() else ""
            return first[:ARG_CHARS] + more
    text = json.dumps(arguments, ensure_ascii=False)
    return text if len(text) <= ARG_CHARS else text[:ARG_CHARS] + "…"


def shell_summary(content: str, ms: int) -> str:
    """Keep the last diagnostic visible even for long test runs."""
    status, _, output = content.removeprefix("ERROR: ").partition("\n")
    if not status.startswith("exit code "):
        return summarize_result(content)
    lines = output.strip().splitlines()
    detail = lines[-1].strip()[:42] if lines else ""
    if len(lines) > 1:
        detail = f"{len(lines)} lines · {detail}"
    return " · ".join(filter(None, (status, detail, f"{ms}ms")))


def summarize_result(content: JSONValue) -> str:
    """First few lines of a tool result, and how many more there are."""
    text = content if isinstance(content, str) else json.dumps(content)
    lines = text.strip().splitlines() or ["(no output)"]
    shown = "\n".join(line[:120] for line in lines[:PREVIEW_LINES])
    if len(lines) > PREVIEW_LINES:
        shown += f"\n… +{len(lines) - PREVIEW_LINES} lines"
    return shown


def describe_web(data: JSONObject) -> str:
    """One line for a `web` event: a search, a page read or skipped, the summary."""
    kind = data.get("kind")
    if kind == "search":
        if data.get("error"):
            return f"search failed: {data.get('error')}"
        results = data.get("results")
        count = len(results) if isinstance(results, list) else 0
        return f"searched {data.get('backend')}: {count} results"
    if kind == "fetch":
        try:
            host = urlsplit(_str(data.get("final_url") or data.get("url"))).hostname or "?"
        except ValueError:  # a malformed link must never break the screen
            host = "?"
        problem = data.get("blocked") or data.get("error")
        if problem:
            return f"skipped {host}: {problem}"
        return f"read {host} ({_int(data.get('bytes')) // 1024} KB)"
    if kind == "summary":
        return "summarized the pages"
    return str(kind)


def confirm_preview(call: ToolCall, spec: ToolSpec | None = None) -> RenderableType:
    """Exactly what will run: the command, the code, or the file about to be written."""
    args = call.arguments
    question = args.get("question")
    if call.name == "research" and isinstance(question, str):
        return Text.assemble(
            ("search the web (DuckDuckGo) and read the top pages for:\n", "bold"), question
        )
    code, command, path = args.get("code"), args.get("command"), args.get("path")
    if isinstance(code, str):
        return Syntax(_clip(code), "python", theme="ansi_dark", background_color="default")
    if isinstance(command, str):
        return Syntax(command, "bash", theme="ansi_dark", background_color="default")
    old, new = args.get("old_text"), args.get("new_text")
    if isinstance(path, str) and isinstance(old, str) and isinstance(new, str):
        removed = Text("\n".join(f"- {line}" for line in _clip(old).splitlines()), style="red")
        added = Text("\n".join(f"+ {line}" for line in _clip(new).splitlines()), style="green")
        return Group(Text(f"edit {path}", style="bold"), removed, added)
    if isinstance(path, str) and isinstance(args.get("content"), str):
        content = str(args["content"])
        verb = "replace" if args.get("overwrite") else "create"
        head = Text(f"{verb} {path} ({len(content)} characters)", style="bold")
        return Group(head, Text(_clip(content), style="dim"))
    return Text(json.dumps(args, ensure_ascii=False, indent=2))


def _clip(text: str) -> str:
    lines = text.splitlines()
    if len(lines) <= CONFIRM_PREVIEW_LINES:
        return text
    rest = len(lines) - CONFIRM_PREVIEW_LINES
    return "\n".join([*lines[:CONFIRM_PREVIEW_LINES], f"… +{rest} more lines"])


def _under(text: str, style: str) -> Text:
    """`  ⎿  text`, with following lines indented to match."""
    first, *rest = text.splitlines() or [""]
    body = Text.assemble(("  ⎿  ", style), (first, style))
    for line in rest:
        body.append("\n     " + line, style=style)
    return body


def _model_split(value: JSONValue) -> list[str]:
    """`qwen3:8b 6, openrouter:... 1` when more than one model worked on the run."""
    if not isinstance(value, dict) or len(value) < 2:
        return []
    return [
        ", ".join(
            f"{name} {_int(c.get('steps')) if isinstance(c, dict) else 0}"
            for name, c in value.items()
        )
    ]


def _run_summary(event: Event) -> Text:
    data = event.data
    reason = _str(data.get("stopped_reason"))
    tokens = _int(data.get("prompt_tokens")) + _int(data.get("completion_tokens"))
    parts = [
        *([f"tests {data['checks']}"] if data.get("checks") else []),
        f"{data.get('steps')} steps",
        *_model_split(data.get("by_model")),
        f"{data.get('tool_calls')} tools",
        f"{tokens / 1000:.1f}K tokens" if tokens >= 1000 else f"{tokens} tokens",
        f"{round(_float(data.get('wall_seconds')))}s",
        f"run {event.run_id}",
    ]
    if reason == "final":
        return Text("  " + " · ".join(parts), style="dim")
    labels = {
        "max_steps": "Stopped: hit the step limit",
        "budget": "Stopped: hit a budget limit",
        "cancelled": "Stopped",
        "loop": "Stopped: stuck",
        "error": "Stopped by an error",
    }
    return Text.assemble(
        ("  " + labels.get(reason, reason), "yellow"), (" · " + " · ".join(parts), "dim")
    )


def _raw(out: Console, text: str, style: str | None = None) -> None:
    out.print(text, end="", style=style, markup=False, highlight=False, soft_wrap=True)


def _str(value: JSONValue) -> str:
    return value if isinstance(value, str) else ""


def _int(value: JSONValue) -> int:
    return value if isinstance(value, int) else 0


def _float(value: JSONValue) -> float:
    return float(value) if isinstance(value, int | float) else 0.0
