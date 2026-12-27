"""File tools, called the way the model calls them: through the registry."""

import asyncio
import os
from pathlib import Path

import pytest

from kestrel.core.types import JSONObject, ToolCall, ToolResult
from kestrel.safety.paths import Workspace
from kestrel.tools.files import (
    append_file,
    edit_file,
    list_dir,
    read_file,
    search_files,
    write_file,
)
from kestrel.tools.registry import ToolContext, ToolRegistry


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    root = tmp_path / "ws"
    (root / "src" / "pkg").mkdir(parents=True)
    (root / "src" / "app.py").write_bytes(b"a = 1\nb = 2\nc = 3\n")
    (root / "src" / "pkg" / "deep.py").write_bytes(b"x\n")
    (root / ".git").mkdir()
    (root / ".git" / "config").write_text("[core]\n", encoding="utf-8")
    (root / "image.png").write_bytes(b"\x89PNG\x00\x00binary")
    (tmp_path / "outside.txt").write_text("secret\n", encoding="utf-8")
    return root


async def call(ws: Path, name: str, arguments: JSONObject) -> str:
    return (await result_of(ws, name, arguments)).content


async def result_of(ws: Path, name: str, arguments: JSONObject) -> ToolResult:
    registry = ToolRegistry(
        [read_file, list_dir, write_file, append_file, edit_file, search_files],
        ToolContext(workspace=Workspace(ws), env={}),
    )
    return await registry.execute(ToolCall(id="c1", name=name, arguments=arguments))


async def test_read_file_numbers_lines_and_gives_the_total(ws: Path) -> None:
    assert await call(ws, "read_file", {"path": "src/app.py"}) == (
        "src/app.py: 3 lines total\n1| a = 1\n2| b = 2\n3| c = 3"
    )
    assert await call(ws, "read_file", {"path": "src/app.py", "start_line": 2, "max_lines": 1}) == (
        "src/app.py: 3 lines total, showing 2 to 2\n2| b = 2"
    )


async def test_read_file_refuses_what_it_should(ws: Path) -> None:
    assert "binary" in await call(ws, "read_file", {"path": "image.png"})
    assert "not a file" in await call(ws, "read_file", {"path": "missing.txt"})
    assert "outside the workspace" in await call(ws, "read_file", {"path": "../outside.txt"})


async def test_list_dir_shows_a_tree_and_skips_noise(ws: Path) -> None:
    assert await call(ws, "list_dir", {"depth": 3}) == (
        "./\n"
        ".git/  (not opened)\n"
        "src/\n"
        "  pkg/\n"
        "    deep.py  (2 bytes)\n"
        "  app.py  (18 bytes)\n"
        "image.png  (12 bytes)"
    )
    assert await call(ws, "list_dir", {}) == "./\n.git/  (not opened)\nsrc/\nimage.png  (12 bytes)"


async def test_write_file_creates_but_never_silently_overwrites(ws: Path) -> None:
    assert await call(ws, "write_file", {"path": "out/report.md", "content": "hi"}) == (
        "created out/report.md (1 lines)"
    )
    assert (ws / "out" / "report.md").read_text(encoding="utf-8") == "hi"
    refused = await call(ws, "write_file", {"path": "out/report.md", "content": "bye"})
    assert refused.startswith("ERROR: out/report.md already exists")
    assert (
        await call(ws, "write_file", {"path": "out/report.md", "content": "bye", "overwrite": True})
        == "replaced out/report.md: was 1 lines, now 1 lines"
    )
    assert "outside the workspace" in await call(
        ws, "write_file", {"path": "../evil.txt", "content": "x"}
    )
    assert not (ws.parent / "evil.txt").exists()


async def test_append_file_adds_on_a_new_line_and_shows_the_end(ws: Path) -> None:
    (ws / "sales.csv").write_text("12 nov, iphone, 5, 1200", encoding="utf-8")  # no newline
    result = await call(ws, "append_file", {"path": "sales.csv", "text": "13 nov, mac, 10, 1300"})
    assert (ws / "sales.csv").read_text(encoding="utf-8") == (
        "12 nov, iphone, 5, 1200\n13 nov, mac, 10, 1300\n"
    )
    assert result == (
        "appended 1 line(s) to sales.csv, now 2 lines. End of file:\n"
        "1| 12 nov, iphone, 5, 1200\n2| 13 nov, mac, 10, 1300"
    )
    await call(ws, "append_file", {"path": "new/log.txt", "text": "first"})
    assert (ws / "new" / "log.txt").read_text(encoding="utf-8") == "first\n"


async def test_edit_file_replaces_one_exact_match_only(ws: Path) -> None:
    result = await call(
        ws, "edit_file", {"path": "src/app.py", "old_text": "b = 2", "new_text": "b = 20"}
    )
    assert (ws / "src" / "app.py").read_text(encoding="utf-8") == "a = 1\nb = 20\nc = 3\n"
    assert result.startswith("edited src/app.py: 1 line(s) at line 2 became 1 line(s)")
    assert result.endswith("1| a = 1\n2| b = 20\n3| c = 3")
    missing = await call(
        ws, "edit_file", {"path": "src/app.py", "old_text": "zzz", "new_text": "y"}
    )
    assert missing.startswith("ERROR: old_text was not found")
    numbered: JSONObject = {"path": "src/app.py", "old_text": "3| c = 3  ", "new_text": "c = 30"}
    assert (await call(ws, "edit_file", numbered)).startswith("edited")  # copied from read_file
    twice = await call(ws, "edit_file", {"path": "src/app.py", "old_text": " = ", "new_text": "="})
    assert twice.startswith("ERROR: old_text matches 3 places")
    assert (ws / "src" / "app.py").read_text(encoding="utf-8") == "a = 1\nb = 20\nc = 30\n"


async def test_search_files_finds_lines_and_stays_inside(ws: Path) -> None:
    assert await call(ws, "search_files", {"text": "B = 2"}) == (
        "1 match(es) for 'B = 2':\nsrc/app.py:2: b = 2"
    )
    assert "no lines contain" in await call(ws, "search_files", {"text": "secret"})
    assert "outside the workspace" in await call(ws, "search_files", {"text": "x", "path": ".."})


async def test_a_refused_write_is_a_failed_call(ws: Path) -> None:
    refused = await result_of(ws, "write_file", {"path": "src/app.py", "content": "x"})
    assert refused.is_error  # the watchdog counts it; it is not outside data


async def test_edit_file_keeps_line_endings_and_refuses_what_it_would_damage(ws: Path) -> None:
    (ws / "win.txt").write_bytes(b"a\r\nb\r\nc\r\n")
    edit: JSONObject = {"path": "win.txt", "old_text": "2| b", "new_text": "2| B\n3| B2"}
    assert (await call(ws, "edit_file", edit)).startswith("edited")
    assert (ws / "win.txt").read_bytes() == b"a\r\nB\r\nB2\r\nc\r\n"
    (ws / "latin.txt").write_bytes(b"caf\xe9\nb\n")
    latin: JSONObject = {"path": "latin.txt", "old_text": "b", "new_text": "c"}
    assert "not UTF-8" in await call(ws, "edit_file", latin)
    assert (ws / "latin.txt").read_bytes() == b"caf\xe9\nb\n"


async def test_edit_file_deletes_whole_lines_without_leaving_a_gap(ws: Path) -> None:
    gone: JSONObject = {"path": "src/app.py", "old_text": "b = 2\n", "new_text": ""}
    await call(ws, "edit_file", gone)
    assert (ws / "src" / "app.py").read_text(encoding="utf-8") == "a = 1\nc = 3\n"


def test_changing_a_file_needs_a_fresh_read_first(ws: Path) -> None:
    registry = ToolRegistry([read_file, write_file, edit_file], ToolContext(Workspace(ws), {}))
    edit = ToolCall(
        id="e", name="edit_file", arguments={"path": "src/app.py", "old_text": "a", "new_text": "b"}
    )
    overwrite = ToolCall(
        id="w",
        name="write_file",
        arguments={"path": "src/app.py", "content": "x", "overwrite": True},
    )
    new_file = ToolCall(id="n", name="write_file", arguments={"path": "new.txt", "content": "x"})
    first = registry.precheck(edit)
    assert (
        first is not None
        and first.is_error
        and "read src/app.py with read_file first" in first.content
    )
    assert registry.precheck(overwrite) is not None
    assert registry.precheck(new_file) is None  # nothing to read yet

    asyncio.run(
        registry.execute(ToolCall(id="r", name="read_file", arguments={"path": "src/app.py"}))
    )
    assert registry.precheck(edit) is None

    app = ws / "src" / "app.py"
    stat = app.stat()
    app.write_text("changed elsewhere\n", encoding="utf-8")
    os.utime(app, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000))
    stale = registry.precheck(edit)
    assert stale is not None and "changed since you last read it" in stale.content


async def test_edit_file_matches_code_whose_indentation_drifted(ws: Path) -> None:
    (ws / "f.py").write_text("def f():\n\tif x:\n\t\treturn 1\n", encoding="utf-8")
    drift: JSONObject = {
        "path": "f.py",
        "old_text": "    if x:\n        return 1",  # spaces where the file has tabs
        "new_text": "    if x:\n        return 2",
    }
    assert (await call(ws, "edit_file", drift)).startswith("edited")
    assert (ws / "f.py").read_text(encoding="utf-8") == "def f():\n\tif x:\n\t\treturn 2\n"


async def test_reindent_keeps_shallower_lines_shallow_and_never_mixes(ws: Path) -> None:
    (ws / "c.py").write_text(
        "class A:\n\tdef f(self):\n\t\treturn 1\n\tdef g(self):\n\t\tpass\n", encoding="utf-8"
    )
    dedent: JSONObject = {
        "path": "c.py",
        "old_text": "        return 1\n    def g(self):",
        "new_text": "        return 2\n    def g(self):",
    }
    await call(ws, "edit_file", dedent)
    assert (ws / "c.py").read_text(encoding="utf-8").splitlines()[2:4] == [
        "\t\treturn 2",
        "\tdef g(self):",  # still a method of A, not nested in f
    ]
    (ws / "d.py").write_text("def h():\n\treturn x\n", encoding="utf-8")
    deeper: JSONObject = {
        "path": "d.py",
        "old_text": "    return x",
        "new_text": "    if y:\n        return x",
    }
    await call(ws, "edit_file", deeper)
    assert (ws / "d.py").read_text(encoding="utf-8") == "def h():\n\tif y:\n\t\treturn x\n"


async def test_files_inside_git_cannot_be_written(ws: Path) -> None:
    hook: JSONObject = {"path": ".git/hooks/pre-commit", "content": "#!/bin/sh\n"}
    result = await result_of(ws, "write_file", hook)
    assert result.is_error and "inside .git/" in result.content
    assert not (ws / ".git" / "hooks" / "pre-commit").exists()
    result = await result_of(ws, "append_file", {"path": ".git/config", "content": "x"})
    assert result.is_error and (ws / ".git" / "config").read_text() == "[core]\n"


async def test_git_folder_in_another_case_is_still_refused(ws: Path) -> None:
    result = await result_of(ws, "append_file", {"path": ".GIT/config", "content": "x"})
    assert result.is_error and (ws / ".git" / "config").read_text() == "[core]\n"


async def test_a_wrong_folder_gets_a_suggestion(ws: Path) -> None:
    result = await result_of(ws, "read_file", {"path": "lib/pkg/deep.py"})
    assert result.is_error and "Did you mean src/pkg/deep.py?" in result.content
    result = await result_of(ws, "read_file", {"path": "src/pkg"})
    assert "it is a folder" in result.content


@pytest.mark.parametrize(
    "before,after",
    [
        ("a = 1", "a = 1"),
        ("1| a = 1", "1| a = 1"),
        ("a = 1\nb = 2", "a = 1\nb = 2"),
        ("    a = 1", "    a = 1"),
    ],
)
async def test_unchanged_normalized_edit(ws: Path, before: str, after: str) -> None:
    file = ws / "src/app.py"
    original = b"a = 1\r\nb = 2\r\n"
    file.write_bytes(original)
    os.utime(file, (12345, 12345))
    ctx = ToolContext(Workspace(ws), {})
    registry = ToolRegistry([read_file, edit_file], ctx)
    await registry.execute(ToolCall(id="r", name="read_file", arguments={"path": "src/app.py"}))
    stamp = ctx.seen.copy()
    edit = ToolCall(
        id="e",
        name="edit_file",
        arguments={"path": "src/app.py", "old_text": before, "new_text": after},
    )
    result = await registry.execute(edit)
    assert result.is_error and result.unchanged
    assert file.read_bytes() == original and file.stat().st_mtime == 12345 and ctx.seen == stamp
    edit.arguments.update(old_text="a = 1", new_text="a = 3")
    assert registry.precheck(edit) is None
    assert not (await registry.execute(edit)).is_error
    assert file.read_bytes() == original.replace(b"1", b"3")


async def test_failed_match_unblocks_after_the_file_changes(ws: Path) -> None:
    registry = ToolRegistry(
        [read_file, edit_file, write_file],
        ToolContext(workspace=Workspace(ws), env={}),
    )
    read = ToolCall(id="r", name="read_file", arguments={"path": "src/app.py"})
    edit = ToolCall(
        id="e",
        name="edit_file",
        arguments={
            "path": "src/app.py",
            "old_text": "d = 4",
            "new_text": "d = 5",
        },
    )
    await registry.execute(read)
    assert (await registry.execute(edit)).is_error
    assert registry.precheck(edit) is not None
    (ws / "src/app.py").write_text("d = 4\n")
    assert "changed" in str(registry.precheck(edit))
    await registry.execute(read)
    assert registry.precheck(edit) is None
    assert not (await registry.execute(edit)).is_error


async def test_rewriting_identical_file_has_no_effect(ws: Path) -> None:
    result = await result_of(
        ws,
        "write_file",
        {
            "path": "src/app.py",
            "content": "a = 1\nb = 2\nc = 3\n",
            "overwrite": True,
        },
    )
    assert result.is_error and result.unchanged
