"""Provider-neutral types shared by every layer.

Providers convert backend wire formats into these types; nothing above
`kestrel.providers` ever sees raw backend JSON (CLAUDE.md rules 5 and 6).
"""

from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Literal, Protocol, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

# Any value that can appear in JSON. Used instead of `Any` for tool arguments and
# JSON Schemas, so pyright still checks what we do with them (spec gap 9).
type JSONValue = str | int | float | bool | list[JSONValue] | dict[str, JSONValue] | None
type JSONObject = dict[str, JSONValue]

# OpenAI's limit for function names; also fits MCP's `server__tool` names.
TOOL_NAME_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"


class _Model(BaseModel):
    """Base for all core types: immutable, and unknown fields are an error."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class Role(StrEnum):
    """Who wrote a message."""

    system = "system"
    user = "user"
    assistant = "assistant"
    tool = "tool"


class ToolCall(_Model):
    """A request from the model to run one tool.

    `name` is not validated against a pattern: models misspell tool names, and the
    reliability layer (M4) needs to see the misspelling to repair it.
    """

    id: str
    name: str
    arguments: JSONObject = Field(default_factory=dict[str, JSONValue])
    arguments_text: str | None = None
    """The arguments exactly as the backend sent them (a JSON string), kept so a broken
    call can be repaired, logged verbatim and turned into a test case."""
    arguments_error: str | None = None
    """Why `arguments_text` could not be read as a JSON object; `arguments` is then empty."""


class Message(_Model):
    """One message in a conversation."""

    role: Role
    content: str | None = None
    tool_calls: list[ToolCall] = Field(default_factory=list[ToolCall])
    tool_call_id: str | None = None
    """For `role=tool`: which `ToolCall.id` this message answers."""
    name: str | None = None
    """For `role=tool`: the tool's name."""
    reasoning: str | None = None
    """Thinking text from reasoning models, kept apart from `content`."""

    @model_validator(mode="after")
    def _check_role_fields(self) -> Self:
        if self.role is Role.tool and not self.tool_call_id:
            raise ValueError("a tool message needs tool_call_id (the call it answers)")
        if self.tool_calls and self.role is not Role.assistant:
            raise ValueError("only assistant messages can contain tool_calls")
        return self


class ToolSpec(_Model):
    """A tool the model may call, described as a JSON Schema."""

    name: str = Field(pattern=TOOL_NAME_PATTERN)
    description: str
    parameters: JSONObject
    """JSON Schema for the arguments object."""
    permission: Literal["allow", "confirm", "deny"] = "allow"
    side_effects: bool = False
    confirm_if_true: str | None = None
    """Name of a boolean argument that, when true, makes an allowed call need confirmation
    (e.g. `write_file`'s `overwrite`, spec gap 5)."""
    text_args: list[str] = Field(default_factory=list[str])
    """String arguments that hold free text (a file's content, code). Only these may have
    double-escaped new lines repaired (M4)."""


class Usage(_Model):
    """Token counts reported by the backend. Either may be missing."""

    prompt_tokens: int | None = None
    completion_tokens: int | None = None


class ModelResponse(_Model):
    """One complete model reply, normalized."""

    message: Message
    raw_text: str
    """Exactly the text the backend returned, before any cleanup."""
    finish_reason: str | None = None
    usage: Usage | None = None


class StreamChunk(_Model):
    """One piece of a streamed reply.

    Pieces carry `text` and/or `reasoning`. The final chunk carries the assembled
    reply in `done`, so callers never stitch pieces themselves (spec gap 3).
    """

    text: str = ""
    reasoning: str = ""
    done: ModelResponse | None = None


class Provider(Protocol):
    """What the rest of Kestrel needs from a model backend."""

    name: str

    async def chat(
        self,
        messages: Sequence[Message],
        tools: Sequence[ToolSpec] | None = None,
        *,
        model: str,
        temperature: float = 0.2,
        max_tokens: int | None = None,
        json_schema: JSONObject | None = None,
        think: bool | None = None,
    ) -> ModelResponse:
        """Send messages and wait for the whole reply. `think=False` asks the model not
        to think first (backends that cannot be told simply think); None leaves it be."""
        ...

    def stream(
        self,
        messages: Sequence[Message],
        tools: Sequence[ToolSpec] | None = None,
        *,
        model: str,
        temperature: float = 0.2,
        max_tokens: int | None = None,
        json_schema: JSONObject | None = None,
        think: bool | None = None,
    ) -> AsyncIterator[StreamChunk]:
        """Send messages and yield the reply piece by piece; the last chunk has `done`."""
        ...

    async def list_models(self) -> list[str]:
        """Names of the models the backend can serve."""
        ...


class EventType(StrEnum):
    """Kinds of things that happen during a run (spec section 11)."""

    run_start = "run_start"
    profile = "profile"
    """What Kestrel knew about the model when the run started (M4)."""
    model_request = "model_request"
    model_delta = "model_delta"
    """A streamed piece of the reply. Live only: shown on screen, never written to the log."""
    model_response = "model_response"
    repair = "repair"
    tool_call = "tool_call"
    permission = "permission"
    tool_result = "tool_result"
    context_trim = "context_trim"
    loop_warning = "loop_warning"
    web = "web"
    """A web search, fetch (or block), or research summary from inside a tool (M4.1)."""
    test_run = "test_run"
    """A `run_tests` call (M5.5): command, exit code, seconds and the full output (the
    model got a short version)."""
    mcp_start = "mcp_start"
    """An MCP server was started for this run's agent (M5): server, command, tools."""
    step_up = "step_up"
    """A stuck step went to a bigger model (M4.5): from, to, reason, detail."""
    step_down = "step_down"
    """After a good step, back to the smaller model (M4.5)."""
    nudge = "nudge"
    """A reply announced an action but called no tool; the model was asked again (M4.2)."""
    stuck = "stuck"
    """The run cannot make progress (signal: repairs_exhausted, repeat, stall, ...).
    M4 stops; M4.5 steps up to a bigger model."""
    error = "error"
    final = "final"
    run_end = "run_end"


LIVE_ONLY_EVENTS = frozenset({EventType.model_delta})


class Event(_Model):
    """One thing that happened in a run. One JSONL line in the run log."""

    ts: datetime
    run_id: str
    step: int
    """0 before the first model call; then the loop's step number."""
    type: EventType
    data: JSONObject = Field(default_factory=dict[str, JSONValue])


class StopReason(StrEnum):
    """Why a run ended."""

    final = "final"
    max_steps = "max_steps"
    budget = "budget"
    loop = "loop"
    cancelled = "cancelled"
    error = "error"


class ToolResult(_Model):
    """What a tool gave back. Failures are results too (`is_error`), never exceptions."""

    call_id: str
    content: str
    is_error: bool = False
    unchanged: bool = False
    outside: bool = False
    """An error whose text came from outside Kestrel (an MCP server): still wrapped as
    untrusted data, unlike Kestrel's own error messages (M5)."""


class Checks(StrEnum):
    """Observed test outcome for this turn, invalidated by subsequent mutations."""

    unchecked = "unchecked"
    failed = "failed"
    passed = "passed"


class RunResult(_Model):
    """Summary of a finished run."""

    run_id: str
    stopped_reason: StopReason
    checks: Checks | None = None
    answer: str | None
    steps: int
    prompt_tokens: int
    completion_tokens: int
    wall_seconds: float


@dataclass(frozen=True)
class Rung:
    """One step of the model ladder (M4.5): which model answers, and how."""

    provider: "Provider"
    model: str
    label: str = ""
    """How it is shown and logged: `qwen3:8b`, `openrouter:google/gemma-4-26b-a4b-it:free`."""
    window: int | None = None
    """Its context window; None keeps the run's window."""
    think: bool | None = None
    """None: the run's thinking setting."""

    @property
    def name(self) -> str:
        """`label`, else the model name."""
        return self.label or self.model


class Ladder(Protocol):
    """The models a run may use, smallest first (M4.5). The loop asks it which rung to
    use each step, and tells it when the run is stuck and how each step went."""

    def current(self) -> Rung:
        """The rung for the next step."""
        ...

    async def step_up(self, reason: str, detail: str) -> Rung | None:
        """The run is stuck (`reason` is the watchdog signal). The next rung up, or None
        to stop (no rung left, or a cloud step you declined)."""
        ...

    def after_step(self, ok: bool) -> Rung | None:
        """A step finished (`ok`: its tool worked). The rung stepped back down to, if
        any."""
        ...


class Toolbox(Protocol):
    """The tools an agent may use. The loop only sees this interface (CLAUDE.md rule 5)."""

    def specs(self) -> list[ToolSpec]:
        """Descriptions of every available tool, sent to the model."""
        ...

    def precheck(self, call: ToolCall) -> ToolResult | None:
        """An error result when the call cannot work, known without running it (an edit
        to a file not read yet); None to go on. Checked before the user is asked."""
        ...

    async def execute(self, call: ToolCall) -> ToolResult:
        """Run one call. Unknown tools, bad arguments and crashes return `is_error=True`."""
        ...


type ConfirmAnswer = Literal["yes", "no", "always"]


class PermissionDecision(_Model):
    """Whether one tool call may run, and why (logged as a `permission` event)."""

    allowed: bool
    reason: str


class PermissionGate(Protocol):
    """Decides, before each tool call, whether it may run (CLAUDE.md security rules)."""

    async def check(self, call: ToolCall, spec: ToolSpec) -> PermissionDecision:
        """Allow, deny, or ask the user."""
        ...


class Frontend(Protocol):
    """Whoever is watching a run: the CLI now, web or Telegram later (spec gap 12)."""

    def on_event(self, event: Event) -> None:
        """Called for every event, including live-only ones."""
        ...

    async def confirm(self, call: ToolCall, spec: ToolSpec) -> "ConfirmAnswer":
        """Ask the user whether a risky call may run: yes, no, or always (this run)."""
        ...

    async def ask(self, question: str) -> str:
        """Ask the user a question on the agent's behalf (used from M3)."""
        ...


# Errors. All subclass ProviderError so callers can catch one type.

BODY_PREVIEW_CHARS = 500


class ProviderError(Exception):
    """Base for every error raised by a provider."""


class BackendUnreachableError(ProviderError):
    """Nothing answered at the backend's address (after retries)."""

    def __init__(self, base_url: str) -> None:
        self.base_url = base_url
        super().__init__(f"Nothing is listening at {base_url}. Is the backend running?")


class BackendTimeoutError(ProviderError):
    """The backend did not respond in time."""

    def __init__(self, base_url: str, phase: str) -> None:
        self.base_url = base_url
        self.phase = phase
        super().__init__(f"{base_url} timed out while {phase}.")


class BackendHTTPError(ProviderError):
    """The backend answered with an HTTP error status."""

    def __init__(self, status: int, body: str) -> None:
        self.status = status
        self.body = body
        preview = body[:BODY_PREVIEW_CHARS]
        if len(body) > BODY_PREVIEW_CHARS:
            preview += "..."
        super().__init__(f"Backend returned HTTP {status}: {preview}")


class BadBackendResponseError(ProviderError):
    """The backend's reply was not in the expected format."""

    def __init__(self, detail: str) -> None:
        self.detail = detail
        super().__init__(f"Unexpected response from backend: {detail}")
