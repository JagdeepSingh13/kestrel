"""Read reuse and edit risk are separate from passing project tests."""

from pathlib import Path

import pytest

from kestrel.core.types import ToolCall, ToolResult
from kestrel.reliability.edits import FileEvidence, destructive_diff
from kestrel.reliability.progress import snapshot


def test_routing_overwrite_loses_the_lookup_table() -> None:
    old = ['QUEUES = {"sales": "leads"}', "", "def queue_for(tag):", "    return QUEUES[tag]"]
    fixed = [*old[:3], "    return QUEUES[tag.strip().lower()]"]
    assert destructive_diff("teams.py", old, fixed) is None
    risk = destructive_diff("teams.py", old, fixed[2:])
    assert risk and risk.excerpt == '- QUEUES = {"sales": "leads"}'
    assert (risk.added, risk.removed) == (1, 2)


def test_distinguish_signature_change_from_deletion() -> None:
    old = ["def f(a):", "    return a"]
    assert not destructive_diff("x.py", old, ["def f(a, b=False):", "    return a"])
    assert destructive_diff("x.py", old, [])
    assert destructive_diff("doc", ["a", "b", "c", "d", "e"], ["a", "b"])
    assert not destructive_diff("doc", ["a", "b", "c"], ["a", "b"])


def test_read_range_and_file_version_are_part_of_identity(tmp_path: Path) -> None:
    f = tmp_path / "x.py"
    f.write_text("a\nb\n")
    evidence = FileEvidence(tmp_path)
    full = ToolCall(id="a", name="read_file", arguments={"path": "x.py"})
    partial = ToolCall(id="b", name="read_file", arguments={"path": "x.py", "max_lines": 1})
    stamp = snapshot(tmp_path)
    evidence.observe(
        partial,
        ToolResult(call_id="b", content="x.py: 2 lines total, showing 1 to 1\n1| a"),
        stamp,
        stamp,
    )
    assert evidence.reuse(partial) is None
    result = ToolResult(call_id="a", content="x.py: 2 lines total\n1| a\n2| b")
    evidence.observe(full, result, stamp, stamp)
    assert not evidence.reuse(partial)
    cached = evidence.reuse(full.model_copy(update={"id": "new"}))
    assert cached and cached.call_id == "new" and cached.content == result.content
    f.write_text("c\nd\n")
    assert not evidence.reuse(full)
    evidence.observe(full, result, None, None)
    assert not evidence.reads


@pytest.mark.parametrize(
    "cmd", ["cat x; touch y", "cat x > y", "cat x | sort", "cat ../x", "cat $x", "cat x && true"]
)
def test_never_cache_shell_expressions(tmp_path: Path, cmd: str) -> None:
    (tmp_path / "x").write_text("one")
    reader = FileEvidence(tmp_path)
    stamp = snapshot(tmp_path)
    call = ToolCall(id="a", name="run_shell", arguments={"command": cmd})
    reader.observe(call, ToolResult(call_id="a", content="exit code 0\none"), stamp, stamp)
    assert reader.reuse(call) is None


def test_container_path_mapping_and_failed_command_with_side_effects(tmp_path: Path) -> None:
    f = tmp_path / "x.py"
    f.write_text("A = 1\nx = 2\n")
    evidence = FileEvidence(tmp_path, "/work")
    read = ToolCall(id="r", name="run_shell", arguments={"command": "cat /work/x.py"})
    old = snapshot(tmp_path)
    evidence.observe(read, ToolResult(call_id="r", content=f.read_text()), old, old)
    assert evidence.reuse(read)
    f.write_text("x = 2\n")
    edit = ToolCall(id="w", name="run_shell", arguments={"command": "edit; false"})
    risks = evidence.observe(
        edit, ToolResult(call_id="w", content="failed", is_error=True), old, snapshot(tmp_path)
    )
    assert len(risks) == 1 and risks[0].excerpt == "- A = 1"
    assert not evidence.reuse(read)


def test_diff_base_survives_two_writes_without_reusing_stale_source(tmp_path: Path) -> None:
    file = tmp_path / "teams.py"
    file.write_text("QUEUES = {}\ndef queue_for(): pass\n")
    evidence = FileEvidence(tmp_path, "/work")
    read = ToolCall(id="a", name="run_shell", arguments={"command": "cat /work/teams.py"})
    change = ToolCall(id="b", name="run_shell", arguments={"command": "edit"})
    initial = snapshot(tmp_path)
    evidence.observe(read, ToolResult(call_id="a", content=file.read_text()), initial, initial)
    ok = ToolResult(call_id="b", content="Exit 0")
    file.write_text("def queue_for(): return 'private update'\n")
    edited = snapshot(tmp_path)
    [first] = evidence.observe(change, ok, initial, edited)
    assert "QUEUES" in first.excerpt
    assert not evidence.reuse(read)
    file.write_text("QUEUES = {}\n")
    [second] = evidence.observe(change, ok, edited, snapshot(tmp_path))
    assert second.removed == 1 and "private update" not in second.excerpt
    assert not evidence.reuse(read)


def test_unread_file_removal_needs_no_content_access(tmp_path: Path) -> None:
    file = tmp_path / "other.py"
    file.write_text("private")
    evidence = FileEvidence(tmp_path)
    before = snapshot(tmp_path)
    file.write_text("")
    [warning] = evidence.observe(
        ToolCall(id="a", name="run_shell", arguments={}),
        ToolResult(call_id="a", content="ok"),
        before,
        snapshot(tmp_path),
    )
    assert warning.removed is None and "private" not in warning.excerpt


@pytest.mark.parametrize(
    ("cmd", "blocked"),
    [
        ("echo 'def queue_for(tag):\n    return 1' > /work/teams.py", True),
        ("printf 'hello' > './teams.py'", True),
        ("echo 'Editing catalog.py to add include_archived=False argument.'", False),
        ("echo 'Editing catalog.py' >> log.txt", False),
        ("cat teams.py", False),
        ("echo x >> teams.py", False),
        ("echo ok > new.py", False),
        ("echo 'bad quote > teams.py", False),
    ],
)
def test_shell_guard(tmp_path: Path, cmd: str, blocked: bool) -> None:
    (tmp_path / "teams.py").write_text("QUEUES = {}")
    call = ToolCall(id="1", name="run_shell", arguments={"command": cmd})
    assert bool(FileEvidence(tmp_path, "/work").shell_guard(call, snapshot(tmp_path))) == blocked


def test_preview_requires_current_read_and_preserved_bindings(tmp_path: Path) -> None:
    source = "LIMIT = 1\n\ndef value():\n    return LIMIT\n"
    path = tmp_path / "sample.py"
    path.write_text(source)
    evidence = FileEvidence(tmp_path, "/work")
    stamp = snapshot(tmp_path)
    read = ToolCall(id="r", name="run_shell", arguments={"command": "cat /work/sample.py"})

    def replace(text: str) -> ToolCall:
        return ToolCall(
            id="w", name="run_shell", arguments={"command": f"echo '{text}' > sample.py"}
        )

    good = replace(source.replace("LIMIT = 1", "LIMIT = 2"))
    assert evidence.shell_guard(good, stamp)
    evidence.observe(read, ToolResult(call_id="r", content=source), stamp, stamp)
    assert not evidence.shell_guard(good, stamp)
    assert evidence.shell_guard(replace("def value():\n    return LIMIT"), stamp)
    path.write_text(source + "EXTRA = 1\n")
    assert evidence.shell_guard(good, snapshot(tmp_path))
