"""Check coding evidence and recognize unfinished replies."""

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from kestrel.core.types import Message, Role, ToolCall, ToolResult

_CHECKS = {
    "pytest",
    "pytest -q",
    "python -m pytest",
    "python -m pytest -q",
    "python -m unittest",
    "python3 -m unittest",
    "python -m unittest discover -s tests",
    "python3 -m unittest discover -s tests",
    "python3 -m pytest",
    "python3 -m pytest -q",
    "uv run pytest",
    "uv run pytest -q",
    "npm test",
    "cargo test",
    "go test ./...",
}

_REPAIR = re.compile(
    r"^(?:please )?(?:(?:can|could|would|will) you )?(?:please )?"
    r"(?:fix|repair|patch|implement|correct|resolve|refactor)\s+\S",
    re.I,
)
_READ_ONLY = re.compile(
    r"\b(?:read[- ]only|dry[- ]run|(?:plan|explanation|review) only|"
    r"(?:do not|don't|don\u2019t|never|without|no) (?:make |making |any |actually )*"
    r"(?:changes?|edits?|modifications?|writing|write|editing|changing|modify|modifying|touching|patching)\b"
    r"(?! (?:the )?(?:tests?|public API|test suite)\b)|"
    r"(?:show|tell|explain) me how|(?:just|only) (?:explain|show|review|suggest|plan))\b",
    re.I,
)


def repair_request(task: str) -> bool:
    """Only direct requests trigger a reminder. This grants no tool permissions."""
    text = " ".join(task.split())
    return bool(_REPAIR.match(text) and not _READ_ONLY.search(text))


def assertion_values(output: str) -> str:
    """Label pytest operands only when the assertion shows which side is the call."""
    expected = ""
    for line in output.splitlines():
        if match := re.fullmatch(r">\s*assert (.+\)) == (.{1,180})", line.strip()):
            expected = match[2]
        elif expected and line.lstrip().startswith("E "):
            actual = re.fullmatch(r"E\s+assert (.{1,180}) == (.{1,180})", line.strip())
            if actual and actual[2] == expected:
                return f"Expected {expected}, got {actual[1]}"
            expected = ""
    return ""


def failure_context(output: str) -> str:
    """Extract bounded observed diagnostics. Never read paths from untrusted output."""
    lines = output.splitlines()
    focus = [
        line.strip()[:220]
        for line in lines
        if re.search(
            r'File ".+", line \d+|\.py:\d+|^\s*(?:>\s+)?assert |'
            r"AssertionError|^E\s+|^\s*(?:Expected|Actual|Received)\b",
            line,
            re.I,
        )
    ]
    return "\n".join(focus[-6:])[:1000]


def failure_source(output: str, history: list[Message]) -> str:
    """Quote only source already shown in this turn. Never open a traceback path."""
    symbols = set(re.findall(r"\b([A-Za-z_]\w*)\s*\(", output))
    symbols.update(re.findall(r"AssertionError: \w+\.(\w+):", output))
    if not symbols:
        return ""
    for message in reversed(history):
        if message.role == Role.user:
            break
        if message.role != Role.tool or message.name not in ("read_file", "edit_file"):
            continue
        lines = (message.content or "").splitlines()
        for i, line in enumerate(lines):
            match = re.match(r"\s*\d+\|\s*(?:async )?def (\w+)\(", line)
            if match and match[1] in symbols:
                excerpt = [part[:150] for part in lines[i : i + 6] if re.match(r"\s*\d+\|", part)]
                return "\n".join(excerpt)
    return ""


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
    inferred: bool = False
    edited: bool = False
    revision: int = 0
    verified: int | None = None
    failed: int | None = None
    known: bool = True
    reminders: set[tuple[int, str]] = field(default_factory=set[tuple[int, str]])

    @classmethod
    def for_task(cls, task: str, command: str | None = None) -> "Progress":
        """Allow clarification on inferred repair tasks and preserve explicit API overrides."""
        repair = repair_request(task)
        return cls(requires_edit=repair, check_command=command, inferred=repair)

    @property
    def checks(self) -> str:
        """A recognized command is evidence only for its observed revision."""
        if not self.known:
            return "unknown"
        if self.failed == self.revision:
            return "failed"
        if self.verified == self.revision:
            return "passed"
        return "unchecked"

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
            if not self.is_check(call):
                self.edited = True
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
            if not self.requires_edit and not self.edited:
                return ""
            if repeated:
                return "The same revision still fails. Fix the cause before retesting."
            return (
                "Check failed. Inspect the source behind the failure and fix it before retesting."
            )
        return ""

    def completion(self, reply: str = "") -> tuple[str, str] | None:
        """Only explicit edit tasks require changes before any are observed."""
        if not self.requires_edit and not self.edited:
            return None
        if (
            self.inferred
            and not self.edited
            and (
                reply.rstrip().endswith("?")
                or reply.lower().lstrip().startswith(("blocked:", "cannot proceed"))
            )
        ):
            return None
        if self.known and self.requires_edit and not self.edited:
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
