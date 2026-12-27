"""Exact text replacements for the apply_patch Bash function. Standard library only."""

import os
import stat
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile

LIMIT = 2_000_000


def replace_once(text: str, old: str, new: str) -> str:
    newline = "\r\n" if "\r\n" in text else "\n"
    if newline == "\r\n" and "\n" in text.replace(newline, ""):
        raise ValueError("Mixed line endings.")
    old = old.replace("\r\n", "\n").replace("\n", newline)
    new = new.replace("\r\n", "\n").replace("\n", newline)
    if not old or old == new:
        raise ValueError("Supply nonempty old text and a different replacement.")
    start = text.find(old)
    if start < 0:
        raise ValueError("No exact match. Copy the current text.")
    if text.find(old, start + 1) >= 0:
        raise ValueError("Multiple matches. Include more surrounding text.")
    result = text.replace(old, new, 1)
    if not result.strip():
        raise ValueError("Refusing to empty the file.")
    return result


def apply(path: Path, old: str, new: str) -> None:
    root = Path.cwd()
    if not path.is_absolute():
        path = root / path
    if not path.is_relative_to(root) or path.resolve() != path or not path.is_file():
        raise ValueError("Choose a regular file inside the current folder without symlinks.")
    before = path.stat()
    if before.st_size > LIMIT or before.st_nlink != 1:
        raise ValueError("File too large or hard-linked.")
    source = path.read_bytes()
    if b"\x00" in source:
        raise ValueError("Expected UTF-8 text.")
    result = replace_once(source.decode(), old, new)
    if path.suffix == ".py":
        compile(result, str(path), "exec")
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write(result.encode())
            stream.close()
            temp.chmod(stat.S_IMODE(before.st_mode) & 0o777)
            if (
                path.is_symlink()
                or path.stat().st_ctime_ns != before.st_ctime_ns
                or path.read_bytes() != source
            ):
                raise ValueError("File changed during the edit. Read it again.")
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)


if __name__ == "__main__":
    if len(sys.argv) != 4:
        sys.exit("Usage: apply_patch FILE 'old text' 'new text'")
    try:
        apply(Path(sys.argv[1]), sys.argv[2], sys.argv[3])
    except (ValueError, OSError, SyntaxError, RuntimeError) as error:
        sys.exit(f"Patch rejected: {error}")
    print(f"Patched {sys.argv[1]}")
