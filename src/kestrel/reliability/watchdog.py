"""Detect repeated actions, tool failures and context overflow. Reset after a model switch."""

import hashlib
import json
from dataclasses import dataclass, field
from typing import Literal

from kestrel.core.types import ToolCall, ToolResult

CONTEXT_STUCK_SHARE = 0.95


@dataclass(frozen=True)
class WatchLimits:
    max_repeats: int = 4
    max_stall_steps: int = 5
    max_tool_errors: int = 3


@dataclass(frozen=True)
class Signal:
    level: Literal["warn", "stuck"]
    signal: str
    detail: str
    note: str | None = None


@dataclass
class Watchdog:
    limits: WatchLimits = field(default_factory=WatchLimits)
    _seen: set[bytes] = field(default_factory=set[bytes])
    _last: bytes | None = None
    _repeats: int = 0
    _stall: int = 0
    _errors: int = 0

    def after_tool(
        self, call: ToolCall, result: ToolResult, *, check: bool = False
    ) -> Signal | None:
        """Return one decision. A stop takes priority over a warning."""
        key = json.dumps([call.name, call.arguments, result.is_error], sort_keys=True)
        digest = hashlib.sha256(key.encode())
        digest.update(result.content.encode())
        observation = digest.digest()
        self._repeats = self._repeats + 1 if observation == self._last else 1
        self._stall = self._stall + 1 if observation in self._seen else 0
        self._errors = self._errors + 1 if result.is_error and not check else 0
        self._last = observation
        self._seen.add(observation)

        limits = self.limits
        repeat = f"{call.name} called {self._repeats} times"
        stall = f"{self._stall} steps without a new result"
        if self._repeats >= limits.max_repeats:
            return Signal("stuck", "repeat", repeat)
        if self._errors >= limits.max_tool_errors:
            return Signal("stuck", "tool_errors", f"{self._errors} failed tool calls in a row")
        if self._stall >= limits.max_stall_steps:
            return Signal("stuck", "stall", stall)

        if self._repeats == max(2, limits.max_repeats - 1):
            return Signal(
                "warn",
                "repeat",
                repeat,
                f"(Kestrel: you called {call.name} with the same arguments {self._repeats} times "
                "in a row. The result has not changed. Try a different approach or give "
                "your final answer.)",
            )
        if self._stall == max(2, limits.max_stall_steps - 2):
            return Signal(
                "warn",
                "stall",
                stall,
                f"(Kestrel: the last {self._stall} steps produced nothing new. Try something "
                "different or give your final answer.)",
            )
        return None

    def after_prompt(
        self, *, over_budget: bool, prompt_tokens: int | None, window: int
    ) -> Signal | None:
        """Stuck when trimming could not make the prompt fit and the backend confirms it
        (or does not say). A prompt that trimming handled is fine, however full."""
        if not over_budget:
            return None
        if prompt_tokens is not None and prompt_tokens < CONTEXT_STUCK_SHARE * window:
            return None
        used = "unknown" if prompt_tokens is None else str(prompt_tokens)
        return Signal("stuck", "context_overflow", f"prompt used {used} of {window} tokens")
