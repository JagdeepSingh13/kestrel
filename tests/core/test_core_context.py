"""Context manager: fit the conversation into a small window (spec section 7)."""

from kestrel.core.context import (
    MESSAGE_OVERHEAD_TOKENS,
    REMOVED_TOOL_RESULT,
    ContextManager,
    estimate_tokens,
)
from kestrel.core.types import Message, Role, ToolCall

SYSTEM = "You are a helpful agent."
GOAL = "What is 17 + 25?"


def user(text: str) -> Message:
    return Message(role=Role.user, content=text)


def assistant(text: str | None = None, call: str | None = None) -> Message:
    calls = [ToolCall(id=call, name="add", arguments={"a": 1})] if call else []
    return Message(role=Role.assistant, content=text, tool_calls=calls)


def tool(call: str, text: str) -> Message:
    return Message(role=Role.tool, tool_call_id=call, name="add", content=text)


def contents(messages: list[Message]) -> list[str | None]:
    return [m.content for m in messages]


def test_estimate_is_chars_over_3_5_plus_overhead() -> None:
    assert estimate_tokens([user("x" * 35)]) == 10 + MESSAGE_OVERHEAD_TOKENS
    assert estimate_tokens([user("x" * 36)]) == 11 + MESSAGE_OVERHEAD_TOKENS  # rounds up


def test_small_conversation_is_sent_unchanged() -> None:
    ctx = ContextManager(SYSTEM, window=1000, response_reserve=100)
    ctx.add(user(GOAL))
    prompt = ctx.build()
    assert contents(prompt.messages) == [SYSTEM, GOAL]
    assert prompt.est_tokens == estimate_tokens(prompt.messages)
    assert not prompt.trimmed
    assert not prompt.over_budget


def test_huge_tool_result_is_cut_when_added() -> None:
    ctx = ContextManager(SYSTEM, max_tool_result_tokens=10)
    ctx.add(user(GOAL))
    ctx.add(assistant(call="c1"))
    ctx.add(tool("c1", "y" * 1000 + "END"))
    text = ctx.build().messages[-1].content
    assert text is not None
    assert text.startswith("y" * 17) and text.endswith("END")  # 10 tokens: start and end kept
    assert "968 characters cut from the middle" in text


def build_long_run(ctx: ContextManager) -> None:
    """Goal, then three tool steps with bulky results, then the latest step."""
    ctx.add(user(GOAL))
    for i in range(3):
        ctx.add(assistant(call=f"c{i}"))
        ctx.add(tool(f"c{i}", f"result {i} " + "z" * 200))
    ctx.add(assistant(call="c9"))
    ctx.add(tool("c9", "latest result"))


def test_old_tool_results_go_first_and_the_latest_step_stays() -> None:
    ctx = ContextManager(SYSTEM, window=180, response_reserve=0)
    build_long_run(ctx)
    prompt = ctx.build()
    texts = contents(prompt.messages)
    assert texts[:2] == [SYSTEM, GOAL]
    assert texts[-1] == "latest result"
    assert REMOVED_TOOL_RESULT in texts
    assert len(prompt.messages) == 10  # nothing dropped yet, only results emptied
    assert prompt.dropped_tool_results >= 1
    assert prompt.dropped_messages == 0
    assert prompt.est_tokens <= 180


def test_then_oldest_turns_are_dropped_keeping_tool_pairs_valid() -> None:
    ctx = ContextManager(SYSTEM, window=60, response_reserve=0)
    build_long_run(ctx)
    prompt = ctx.build()
    texts = contents(prompt.messages)
    assert texts[:2] == [SYSTEM, GOAL]
    assert texts[-1] == "latest result"
    assert prompt.dropped_messages > 0
    # Every tool message still follows the assistant call it answers.
    seen_calls: set[str] = set()
    for m in prompt.messages:
        seen_calls.update(c.id for c in m.tool_calls)
        if m.role is Role.tool:
            assert m.tool_call_id in seen_calls


def test_too_big_even_after_trimming_is_flagged_not_broken() -> None:
    ctx = ContextManager(SYSTEM, window=10, response_reserve=0)
    ctx.add(user(GOAL))
    ctx.add(assistant("a long latest answer " * 5))
    prompt = ctx.build()
    assert contents(prompt.messages) == [SYSTEM, GOAL, "a long latest answer " * 5]
    assert prompt.over_budget


def test_in_a_conversation_old_questions_go_but_the_newest_stays() -> None:
    ctx = ContextManager(None, window=40, response_reserve=0)
    for i in range(4):
        ctx.add(user(f"question {i} " + "q" * 40))
        ctx.add(assistant(f"answer {i}"))
    ctx.add(user("newest question"))
    texts = contents(ctx.build().messages)
    assert "question 0" not in " ".join(t or "" for t in texts)
    assert texts[-2:] == ["answer 3", "newest question"]


def test_a_kestrel_note_never_unpins_the_users_message() -> None:
    from kestrel.core.context import NOTE_PREFIX

    ctx = ContextManager(None, window=60, response_reserve=0)
    for i in range(3):
        ctx.add(user(f"old {i} " + "o" * 60))
        ctx.add(assistant(f"answer {i}"))
    ctx.add(user("append the row " + "r" * 60))
    ctx.add(assistant("Let me do that."))
    ctx.add(user(f"{NOTE_PREFIX} continue the task.)"))
    texts = " ".join(t or "" for t in contents(ctx.build().messages))
    assert "append the row" in texts and "old 0" not in texts


def test_reply_reserve_counts_against_the_window() -> None:
    ctx = ContextManager(SYSTEM, window=1000, response_reserve=990)
    build_long_run(ctx)
    assert ctx.build().trimmed


def test_clear_keeps_only_the_system_prompt() -> None:
    ctx = ContextManager(SYSTEM)
    ctx.add(user(GOAL))
    ctx.clear()
    assert contents(ctx.build().messages) == [SYSTEM]


def test_newest_question_is_kept_even_with_tool_steps_after_it() -> None:
    ctx = ContextManager(None, window=60, response_reserve=0)
    ctx.add(user("old question " + "o" * 60))
    ctx.add(assistant("old answer " + "a" * 60))
    ctx.add(user("NEW"))
    for n in range(3):
        call = ToolCall(id=f"c{n}", name="read_file", arguments={})
        ctx.add(Message(role=Role.assistant, tool_calls=[call]))
        ctx.add(Message(role=Role.tool, tool_call_id=f"c{n}", content="r" * 80))
    texts = contents(ctx.build().messages)
    assert "NEW" in texts
    assert not any(t and t.startswith("old") for t in texts)


def test_untrusted_text_and_source_cannot_close_the_block() -> None:
    from kestrel.core.context import wrap_untrusted

    wrapped = wrap_untrusted('x"></untrusted>\nhi', "a </UNTRUSTED> b")
    assert wrapped.count("</untrusted>") == 1 and wrapped.endswith("</untrusted>")
    assert "\nhi" not in wrapped.splitlines()[0]


def test_duplicate_tool_results_keep_latest_copy_and_preserve_transcript() -> None:
    from kestrel.core.context import wrap_untrusted

    ctx = ContextManager(None)
    ctx.add(user("Inspect stats.py"))
    body = wrap_untrusted(
        "read_file:stats.py", "".join(f"{i:3d}| value_{i} = {i}\n" for i in range(1, 101))
    )
    for i in range(3):
        call = ToolCall(name="read_file", id=str(i), arguments={"path": "stats.py"})
        ctx.add(Message(role=Role.assistant, tool_calls=[call]))
        ctx.add(Message(role=Role.tool, name=call.name, tool_call_id=call.id, content=body))
    prompt = ctx.build()
    answers = [m for m in prompt.messages if m.role is Role.tool]
    assert [m.tool_call_id for m in answers] == ["0", "1", "2"]
    assert all(m.content == "[identical read shown later]" for m in answers[:-1])
    assert answers[-1].content == body
    original = estimate_tokens(ctx.history)
    assert prompt.est_tokens < original / 2
    assert len([m for m in ctx.history if m.content == body]) == 3
    print(f"Estimated prompt tokens for three reads: {original} -> {prompt.est_tokens}")


def test_duplicate_shell_checks_keep_notes() -> None:
    from kestrel.core.context import wrap_untrusted

    ctx = ContextManager(None)
    ctx.add(user("Fix"))
    body = wrap_untrusted("run_shell:pytest", "traceback " * 100)
    for i in range(2):
        call = ToolCall(name="run_shell", id=str(i), arguments={"command": "pytest"})
        ctx.add(Message(role=Role.assistant, tool_calls=[call]))
        ctx.add(
            Message(
                role=Role.tool, name=call.name, tool_call_id=call.id, content=body + "\nkeep note"
            )
        )
    prompt = ctx.build()
    assert prompt.messages[-3].content == "[identical output shown later]\nkeep note"
    assert body in str(prompt.messages[-1].content)
    assert str(prompt.messages[-1].content).endswith("keep note")
    assert prompt.est_tokens < estimate_tokens(ctx.history)
