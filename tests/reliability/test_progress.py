"""Regression cases from local coding trajectories."""

from pathlib import Path

import pytest

from kestrel.core.types import ToolCall, ToolResult
from kestrel.reliability.progress import Progress, snapshot
from kestrel.reliability.watchdog import Watchdog

EDIT = ToolCall(id="e", name="edit_file", arguments={})
CHECK = ToolCall(id="t", name="run_tests", arguments={})
OK = ToolResult(call_id="t", content="passed")
FAIL = ToolResult(call_id="t", content="AssertionError", is_error=True)


def test_only_latest_revision_can_pass() -> None:
    state = Progress(True, require_check=True)
    assert state.completion("Let's make the necessary changes.")
    state.observe(EDIT, OK, True)
    assert state.completion("Done") == (
        "verify",
        "Run the project checks on the latest edit before reporting success.",
    )
    state.observe(CHECK, OK, False)
    assert state.completion("Done") is None
    assert state.verified == 1
    state.observe(EDIT, OK, True)
    assert state.verified is None
    assert state.completion("Done")
    state.observe(CHECK, FAIL, False)
    assert state.completion("Done") == (
        "failed_check",
        "The last check still fails. Fix it before reporting success.",
    )


def test_check_repetition_still_trips_watchdog() -> None:
    state = Progress(True, require_check=True)
    watch = Watchdog()
    for _ in range(3):
        signals = watch.after_tool(CHECK, FAIL, check=state.is_check(CHECK))
        assert not any(s.level == "stuck" for s in signals)
    assert watch.after_tool(CHECK, FAIL, check=True)[0].signal == "repeat"
    assert "Inspect" in state.observe(CHECK, FAIL, False)
    assert "same revision" in state.observe(CHECK, FAIL, False)


@pytest.mark.parametrize(
    "task", ["write a plan", "Explain the bug", "Fix it?", "Fix nothing, do not edit"]
)
def test_non_edit_turns_do_not_demand_edits(task: str) -> None:
    policy = Progress.coder(task, "pytest")
    assert policy.completion("Here is the plan.") is None
    assert not policy.observe(CHECK, FAIL, False)


def test_unknown_metadata_and_explicit_blockers() -> None:
    state = Progress.coder("Fix a bug", "pytest")
    assert state.completion("Which module?") is None
    assert state.completion("Blocked by missing dependencies.") is None
    assert state.completion("All fixed.")
    state.observe(EDIT, OK, None)
    assert state.completion("Done.") is None
    state.observe(CHECK, OK, False)
    assert state.verified is None


def test_shell_check_requires_exact_command() -> None:
    state = Progress.coder("Fix the cache", "pytest -q")
    for command, expected in [
        ("pytest -q", True),
        ("echo pytest -q", False),
        ("pytest -q || true", False),
        ("pytest", False),
    ]:
        call = ToolCall(id="s", name="run_shell", arguments={"command": command})
        assert state.is_check(call) is expected


def test_stale_edit_and_retry_limits() -> None:
    state = Progress(True, require_check=True)
    stale = ToolResult(call_id="e", is_error=True, content="ERROR: old_text was not found")
    assert "stale" in state.observe(EDIT, stale, False)
    for _ in range(3):
        assert state.needs_reminder("verify")
        assert not state.needs_reminder("verify")
        state.observe(EDIT, OK, True)
    assert not state.needs_reminder("verify")


def test_snapshot_ignores_caches_and_detects_creation_and_removal(tmp_path: Path) -> None:
    before = snapshot(tmp_path)
    cache = tmp_path / "__pycache__"
    cache.mkdir()
    (cache / "x.pyc").write_text("cached")
    assert snapshot(tmp_path) == before
    source = tmp_path / "x.py"
    source.write_text("x = 1")
    assert snapshot(tmp_path) != before
    source.unlink()
    assert snapshot(tmp_path) == before


def test_coder_requires_configured_check_after_an_edit() -> None:
    state = Progress.coder("Fix totals", "make test")
    state.observe(EDIT, OK, True)
    assert state.completion("Done")
    check = ToolCall(id="c", name="run_shell", arguments={"command": "make test"})
    state.observe(check, OK, False)
    assert state.completion("Done") is None
    state.observe(EDIT, OK, True)
    assert state.completion("Done")
