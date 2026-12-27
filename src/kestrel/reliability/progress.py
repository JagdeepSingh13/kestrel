"""Check coding evidence and recognize unfinished replies."""

import os
from dataclasses import dataclass, field
from pathlib import Path

from kestrel.core.types import ToolCall, ToolResult

_CHECKS = {
    "pytest",
    "pytest -q",
    "python -m pytest",
    "python -m pytest -q",
    "python -m unittest",
    "npm test",
    "cargo test",
    "go test ./...",
}

type Snapshot = dict[str, tuple[int, int, int]]
_SKIP = {".git", ".venv", "node_modules", "__pycache__", ".pytest_cache", ".ruff_cache"}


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
    requires_edit: bool = False
    check_command: str | None = None
    require_check: bool = False
    revision: int = 0
    verified: int | None = None
    failed: int | None = None
    known: bool = True
    reminders: set[tuple[int, str]] = field(default_factory=set[tuple[int, str]])

    def needs_reminder(self, kind: str) -> bool:
        """One retry per gap per revision, at most three per model."""
        key = (self.revision, kind)
        if key in self.reminders or len(self.reminders) >= 3:
            return False
        self.reminders.add(key)
        return True

    def is_check(self, call: ToolCall) -> bool:
        if call.name != "run_shell":
            return call.name == "run_tests"
        command = call.arguments.get("command")
        if not isinstance(command, str):
            return False
        if self.check_command:
            return command == self.check_command
        return command.strip() in _CHECKS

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
            if not self.requires_edit and not self.revision:
                return ""
            if repeated:
                return "The same revision still fails. Fix the cause before retesting."
            return (
                "Check failed. Inspect the source behind the failure and fix it before retesting."
            )
        return ""

    def completion(self) -> tuple[str, str] | None:
        """Only explicit edit tasks require changes before any are observed."""
        if not self.requires_edit and not self.revision:
            return None
        if self.known and self.revision == 0:
            return "no_change", "No workspace edit observed. Apply the requested change."
        if self.failed == self.revision:
            return "failed_check", "The last check still fails. Fix it before reporting success."
        if (
            self.revision
            and self.verified != self.revision
            and (self.require_check or self.check_command)
        ):
            return "verify", "Run the project checks on the latest edit before reporting success."
        return None
