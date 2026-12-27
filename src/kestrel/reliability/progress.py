"""Per-turn coding evidence. The model cannot declare a revision verified."""

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from kestrel.core.types import ToolCall, ToolResult

type Snapshot = dict[str, tuple[int, int, int]]
_SKIP = {".git", ".venv", "node_modules", "__pycache__", ".pytest_cache", ".ruff_cache"}
_CHANGE = re.compile(
    r"^(?:please\s+)?(?:fix|implement|add|update|change|refactor|edit|create|remove)\b", re.I
)
_BLOCKED = re.compile(
    r"\b(?:blocked|cannot|can't|unable to|no changes (?:needed|required)|"
    r"already (?:fixed|implemented))\b",
    re.I,
)


def snapshot(root: Path) -> Snapshot | None:
    """Bound metadata work and never read file contents. Unknown is not unchanged."""
    stamps: Snapshot = {}

    def fail(error: OSError) -> None:
        raise error

    try:
        entries = 0
        for folder, dirs, names in os.walk(root, onerror=fail):
            dirs[:] = [d for d in dirs if d not in _SKIP]
            entries += 1 + len(names) + len(dirs)
            if entries > 5000:
                return None
            for name in names:
                path = Path(folder) / name
                stat = path.lstat()
                stamps[str(path.relative_to(root))] = (stat.st_ino, stat.st_size, stat.st_mtime_ns)
    except OSError:
        return None
    return stamps


@dataclass
class Progress:
    requires_edit: bool
    check_command: str | None = None
    structured: bool = False
    revision: int = 0
    verified: int | None = None
    failed: int | None = None
    known: bool = True
    reminders: set[tuple[int, str]] = field(default_factory=set[tuple[int, str]])

    @classmethod
    def coder(cls, task: str, command: str | None) -> "Progress":
        return cls(
            bool(_CHANGE.match(task.strip()))
            and "?" not in task
            and not re.search(r"\b(?:do not|don't|without|read.only|explain only)\b", task, re.I),
            command,
        )

    def needs_reminder(self, kind: str) -> bool:
        """One retry per gap per revision, at most three per model."""
        key = (self.revision, kind)
        if key in self.reminders or len(self.reminders) >= 3:
            return False
        self.reminders.add(key)
        return True

    def is_check(self, call: ToolCall) -> bool:
        return call.name == "run_tests" or (
            call.name == "run_shell"
            and isinstance(command := call.arguments.get("command"), str)
            and (
                command == self.check_command
                or (
                    not self.check_command
                    and command.strip()
                    in {
                        "pytest",
                        "pytest -q",
                        "python -m pytest",
                        "python -m pytest -q",
                        "python -m unittest",
                        "npm test",
                        "cargo test",
                        "go test ./...",
                    }
                )
            )
        )

    def observe(self, call: ToolCall, result: ToolResult, changed: bool | None) -> str:
        """Return a trusted recovery hint, separate from untrusted command output."""
        if changed is None:
            self.known = False
            self.verified = None
        if changed:
            self.revision += 1
            self.verified = None
        if self.is_check(call):
            if not result.is_error:
                self.failed = None
                if self.known and not changed:
                    self.verified = self.revision
                return ""
            repeated = self.failed == self.revision
            self.failed = self.revision
            self.verified = None
            if not self.requires_edit:
                return ""
            if repeated:
                return (
                    "The same revision still fails. Do not rerun the check before editing. "
                    + self.next_action()
                )
            return (
                "Check failed. Inspect the source behind the failure and fix it before retesting. "
                + self.next_action()
            )
        if (
            call.name == "edit_file"
            and result.is_error
            and "old_text was not found" in result.content
        ):
            return (
                "The edit targets stale text. Use the current file. "
                "Correct the remaining error with a different replacement."
            )
        return ""

    def budget_hint(self, remaining: int) -> str:
        """Reserve room for one edit, one check and a final response."""
        if remaining != 3 or not self.requires_edit or not self.known or self.revision:
            return ""
        action = "edit_file" if self.structured else "run_shell with a targeted Python replacement"
        return (
            "Three turns remain and no workspace change was observed. "
            f"If ready, use {action} to apply the fix now, then check it and report. "
            "Preserve unrelated code. If blocked, explain why."
        )

    def next_action(self) -> str:
        if self.structured:
            return "Use read_file if needed, then call edit_file with the exact current text."
        return (
            "Call run_shell now to inspect the relevant source (ls or cat), "
            "then edit it with a Python heredoc."
        )

    def completion(self, answer: str) -> tuple[str, str] | None:
        if not self.requires_edit or "?" in answer[-120:] or _BLOCKED.search(answer):
            return None
        if self.known and self.revision == 0:
            return "no_change", "No workspace edit observed. " + self.next_action()
        if self.failed == self.revision:
            return "failed_check", "The last check still fails. " + self.next_action()
        if (
            self.revision
            and self.verified != self.revision
            and (self.structured or self.check_command)
        ):
            return "verify", "Run the project checks on the latest edit before reporting success."
        return None
