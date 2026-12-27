"""Regression cases from local coding trajectories."""

from pathlib import Path

from kestrel.core.types import ToolCall, ToolResult
from kestrel.reliability.progress import Progress, snapshot
from kestrel.reliability.watchdog import Watchdog

EDIT = ToolCall(id="e", name="edit_file", arguments={})
CHECK = ToolCall(id="t", name="run_tests", arguments={})
OK = ToolResult(call_id="t", content="passed")
FAIL = ToolResult(call_id="t", content="AssertionError", is_error=True)


def test_only_latest_revision_can_pass() -> None:
    state = Progress(True, require_check=True)
    assert state.completion()
    state.observe(EDIT, OK, True)
    assert state.completion() == (
        "verify",
        "Run the project checks on the latest edit before reporting success.",
    )
    state.observe(CHECK, OK, False)
    assert state.completion() is None
    assert state.verified == 1
    state.observe(EDIT, OK, True)
    assert state.verified is None
    assert state.completion()
    state.observe(CHECK, FAIL, False)
    assert state.completion() == (
        "failed_check",
        "The last check still fails. Fix it before reporting success.",
    )


def test_check_repetition_still_trips_watchdog() -> None:
    state = Progress(True, require_check=True)
    watch = Watchdog()
    for _ in range(3):
        signal = watch.after_tool(CHECK, FAIL, check=state.is_check(CHECK))
        assert signal is None or signal.level == "warn"
    signal = watch.after_tool(CHECK, FAIL, check=True)
    assert signal and signal.level == "stuck" and signal.signal == "repeat"
    assert "Inspect" in state.observe(CHECK, FAIL, False)
    assert "same revision" in state.observe(CHECK, FAIL, False)


def test_read_only_check_failure_does_not_demand_a_fix() -> None:
    state = Progress(check_command="pytest")
    assert not state.observe(CHECK, FAIL, False)
    assert state.completion() is None
    state.observe(EDIT, OK, True)
    state.observe(CHECK, FAIL, False)
    assert state.completion() == (
        "failed_check",
        "The last check still fails. Fix it before reporting success.",
    )


def test_unknown_metadata_cannot_prove_no_change_or_verification() -> None:
    state = Progress(True, "pytest")
    assert state.completion()
    state.observe(EDIT, OK, None)
    assert state.completion() is None
    state.observe(CHECK, OK, False)
    assert state.verified is None


def test_shell_check_requires_exact_command() -> None:
    state = Progress(check_command="pytest -q")
    for command, expected in [
        ("pytest -q", True),
        ("echo pytest -q", False),
        ("pytest -q || true", False),
        ("pytest", False),
    ]:
        call = ToolCall(id="s", name="run_shell", arguments={"command": command})
        assert state.is_check(call) is expected


def test_retry_limits() -> None:
    state = Progress(True, require_check=True)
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
    state = Progress(check_command="make test")
    state.observe(EDIT, OK, True)
    assert state.completion()
    check = ToolCall(id="c", name="run_shell", arguments={"command": "make test"})
    state.observe(check, OK, False)
    assert state.completion() is None
    state.observe(EDIT, OK, True)
    assert state.completion()


def test_repair_request_keeps_explanations_and_dry_runs_read_only() -> None:
    for text in (
        "Explain how to fix routing",
        "Why does this test fail?",
        "Can you review my fix for cache?",
        "Fix the parser, but don't edit files",
        "Fix routing (dry run)",
        "Fix routing, explanation only",
    ):
        assert Progress.for_task(text).completion("Here is the plan.") is None
    for text in (
        "Fix routing",
        "Please repair the failing test",
        "Could you please patch the parser?",
        "Implement this change",
        "Fix mean without changing the tests",
    ):
        state = Progress.for_task(text)
        assert state.completion("I'll do that.") == (
            "no_change",
            "No workspace edit observed. Apply the requested change.",
        )
        assert state.completion("Which parser?") is None


def test_check_outputs_never_satisfy_a_repair_or_verify_a_changed_revision() -> None:
    state = Progress.for_task("Fix parsing")
    state.observe(CHECK, OK, True)
    assert state.completion() and state.checks == "unchecked"
    state.observe(EDIT, OK, True)
    state.observe(CHECK, OK, False)
    assert state.checks == "passed"
    state.observe(EDIT, OK, True)
    assert state.checks == "unchecked"
    state.observe(CHECK, FAIL, False)
    assert state.checks == "failed"
    state.observe(CHECK, OK, None)
    assert state.checks == "unknown"


def test_failure_diagnostics_use_observed_data_only() -> None:
    from kestrel.core.types import Message, Role
    from kestrel.reliability.progress import failure_context, failure_source

    output = 'File "/work/test.py", line 9\nAssertionError: pages.page: expected [1], got []'
    source = Message(
        role=Role.tool,
        tool_call_id="1",
        name="read_file",
        content="1| def page(items):\n2|     return []",
    )
    assert "expected [1], got []" in failure_context(output)
    assert "return []" in failure_source(output, [source])
    assert not failure_source(output, [source, Message(role=Role.user, content="Next task")])
    assert not failure_source(output.replace("pages.page", "x.y"), [source])


def test_expected_actual_labels_need_an_observed_call_and_matching_value() -> None:
    from kestrel.reliability.progress import assertion_values

    assert assertion_values("> assert mean([1, 3]) == 2\nE  assert 4 == 2") == "Expected 2, got 4"
    assert not assertion_values("AssertionError: 4 != 2")
    assert not assertion_values("> assert mean([1, 3]) == 2\nE  assert 4 == 5")
