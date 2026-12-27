"""Turn-local file observations. Only complete, approved reads become diff bases."""

import json
import re
import shlex
import stat
from dataclasses import dataclass, replace
from difflib import SequenceMatcher
from pathlib import Path

from kestrel.core.types import ToolCall, ToolResult
from kestrel.reliability.progress import Snapshot

_LIMIT = 32_768
_CAT = re.compile(r"cat +([a-zA-Z0-9_./-]+)")
_DECL = re.compile(r"^(?:(?:async )?(?:def|class) |(?:from|import) |[A-Z_][A-Z_0-9]*\s*=)")


@dataclass(frozen=True)
class Read:
    key: str | None
    """None after a write. The diff base remains, but the read cannot be reused."""
    stamp: tuple[int, int, int]
    ctime: int
    output: str
    lines: list[str]


@dataclass(frozen=True)
class Risk:
    path: str
    added: int
    removed: int | None
    excerpt: str


def destructive_diff(path: str, old: list[str], new: list[str]) -> Risk | None:
    """Flag lost declarations or substantial net deletion, not ordinary replacements."""
    removed: list[str] = []
    added = 0
    for tag, i, j, a, b in SequenceMatcher(None, old, new).get_opcodes():
        if tag != "equal":
            removed.extend(line for line in old[i:j] if line.strip())
            added += sum(bool(line.strip()) for line in new[a:b])
    if not removed:
        return None
    # A changed signature or moved definition still has the same binding.
    bindings = {_binding(line) for line in new if _DECL.match(line)}
    lost = [line for line in removed if _DECL.match(line) and _binding(line) not in bindings]
    size = sum(bool(line.strip()) for line in old)
    if (
        not lost
        and any(line.strip() for line in new)
        and (len(removed) - added < 3 or (len(removed) - added) * 3 < size)
    ):
        return None
    excerpt = "\n".join("- " + line[:180] for line in (lost or removed)[:4])
    return Risk(path, added, len(removed), excerpt)


def _binding(line: str) -> str:
    return re.split(r"[(=:]", line, maxsplit=1)[0].strip()


class FileEvidence:
    """Keep at most 24 small reads. Never interpret compound commands as reads."""

    def __init__(self, root: Path, shell_root: str | None = None) -> None:
        self.root = root
        self.shell_root = shell_root
        self.reads: dict[str, Read] = {}
        self.hits = 0

    def _path(self, call: ToolCall) -> str | None:
        if call.name == "read_file":
            value = call.arguments.get("path")
            if not isinstance(value, str):
                return None
        elif call.name == "run_shell":
            match = _CAT.fullmatch(str(call.arguments.get("command", "")))
            if not match or match[1].startswith("-"):
                return None
            value = match[1]
            if self.shell_root and value.startswith(self.shell_root + "/"):
                value = value[len(self.shell_root) + 1 :]
        else:
            return None
        path = Path(value)
        if path.is_absolute():
            if not path.is_relative_to(self.root):
                return None
            path = path.relative_to(self.root)
        if ".." in path.parts or path.anchor:
            return None
        return str(path)

    def _stat(self, name: str) -> tuple[tuple[int, int, int], int] | None:
        path = self.root / name
        try:
            if path.resolve() != path:
                return None
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_size > _LIMIT:
                return None
            return (info.st_ino, info.st_size, info.st_mtime_ns), info.st_ctime_ns
        except (OSError, RuntimeError, ValueError):
            return None

    def shell_guard(self, call: ToolCall, before: Snapshot | None) -> str:
        """Catch simple literal mistakes. This is not a shell sandbox."""
        cmd = call.arguments.get("command")
        if call.name != "run_shell" or not isinstance(cmd, str):
            return ""
        if ">" not in cmd or not before:
            return ""
        lexer = shlex.shlex(cmd, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        try:
            parts = list(lexer)
        except ValueError:
            return ""
        if len(parts) < 3 or parts[0] not in {"echo", "printf", "cat"} or parts[-2] != ">":
            return ""
        path = parts[-1]
        if self.shell_root and path.startswith(self.shell_root + "/"):
            path = path[len(self.shell_root) + 1 :]
        target = Path(path)
        if target.is_relative_to(self.root):
            target = target.relative_to(self.root)
        stamp = before.get(str(target))
        if (
            stamp
            and stamp[1]
            and target.suffix in {".py", ".js", ".ts", ".go", ".rs", ".java", ".cpp", ".c", ".sh"}
        ):
            # Preview a literal replacement against a previously approved complete read.
            read = self.reads.get(str(target))
            if (
                read
                and read.key
                and read.stamp == stamp
                and target.suffix == ".py"
                and len(parts) == 4
                and parts[0] == "echo"
                and re.fullmatch(r"echo +'[^']*' *> *[\w./-]+", cmd.strip(), re.S)
                and len(parts[1]) <= _LIMIT
                and parts[1].count("\n") < 1000
                and any(_DECL.match(line) for line in read.lines)
                and not destructive_diff(str(target), read.lines, parts[1].splitlines())
            ):
                return ""
            return "This would overwrite an existing source file."
        return ""

    def reuse(self, call: ToolCall) -> ToolResult | None:
        name = self._path(call)
        if not name or not (read := self.reads.get(name)):
            return None
        if read.key != json.dumps(call.arguments, sort_keys=True):
            return None
        if self._stat(name) != (read.stamp, read.ctime):
            return None
        self.hits += 1
        return ToolResult(call_id=call.id, content=read.output)

    def observe(
        self, call: ToolCall, result: ToolResult, before: Snapshot | None, after: Snapshot | None
    ) -> list[Risk]:
        if before is None or after is None:
            self.reads.clear()
            return []
        risks: list[Risk] = []
        # Even without prior text, the metadata diff can detect removal/truncation.
        for path, stamp in before.items():
            if path in self.reads or not stamp[1]:
                continue
            if path not in after or not after[path][1]:
                risks.append(Risk(path, 0, None, "File removed or emptied."))

        for name, read in list(self.reads.items()):
            if before.get(name) != read.stamp:
                del self.reads[name]
                continue
            if after.get(name) == read.stamp:
                continue
            del self.reads[name]
            lines: list[str] = []
            if name in after:
                current = self._stat(name)
                if not current or current[0] != after[name]:
                    continue
                try:
                    with (self.root / name).open("rb") as stream:
                        data = stream.read(_LIMIT + 1)
                    if len(data) > _LIMIT or self._stat(name) != current:
                        continue
                    lines = data.decode().splitlines()
                    if len(lines) > 1000 or b"\x00" in data:
                        continue
                    # Keep a private diff base for consecutive writes.
                    self.reads[name] = Read(None, *current, "", lines)
                except (OSError, UnicodeError):
                    continue
            if risk := destructive_diff(name, read.lines, lines):
                if read.key is None:
                    risk = replace(
                        risk, excerpt="Review the latest file against the previous edit."
                    )
                risks.append(risk)
        name = self._path(call)
        if not name or result.is_error or before.get(name) != after.get(name):
            return risks
        stamp = self._stat(name)
        if not stamp or stamp[0] != after.get(name) or len(result.content) > _LIMIT:
            return risks
        if call.name == "read_file":
            header, _, body = result.content.partition("\n")
            lines = [line.partition("| ")[2] for line in body.splitlines()]
            if not header.endswith(f": {len(lines)} lines total"):
                return risks
        else:
            body = (
                result.content if self.shell_root else result.content.removeprefix("exit code 0\n")
            )
            if self.shell_root and len(body) >= 6000:
                return risks
            if not body or not 0 <= stamp[0][1] - len(body.encode()) <= 2:
                return risks
            lines = body.splitlines()
        if len(lines) <= 1000:
            if len(self.reads) >= 24 and name not in self.reads:
                del self.reads[next(iter(self.reads))]
            self.reads[name] = Read(
                json.dumps(call.arguments, sort_keys=True), *stamp, result.content, lines
            )
        return risks
