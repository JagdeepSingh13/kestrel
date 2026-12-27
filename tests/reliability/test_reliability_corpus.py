"""Seam: `repair()` against the failure corpus, one real or typical broken reply per file.

Each case in tests/fixtures/bad_outputs/ holds the tools, the model's reply as received,
and what a correct reading is: the calls to run (and which repairs got there), a final
answer, or a rejection with a note for the model. New cases come from /trace export.
"""

import json
from pathlib import Path

import pytest

from kestrel.core.types import JSONObject, Message, Role, ToolSpec
from kestrel.providers.wire import tool_call_from_text
from kestrel.reliability.repair import repair

CASES = sorted((Path(__file__).parents[1] / "fixtures" / "bad_outputs").glob("*.json"))


def load(path: Path) -> JSONObject:
    data: JSONObject = json.loads(path.read_text(encoding="utf-8"))
    return data


def test_corpus_covers_all_outcomes() -> None:
    assert len(CASES) >= 30
    outcomes = {json.loads(path.read_text(encoding="utf-8"))["expect"]["kind"] for path in CASES}
    assert outcomes == {"calls", "final", "reject"}


@pytest.mark.parametrize("path", CASES, ids=[p.stem for p in CASES])
def test_case(path: Path) -> None:
    case = load(path)
    specs = [ToolSpec.model_validate(t) for t in case["tools"]]  # type: ignore[union-attr]
    response = case["response"]
    assert isinstance(response, dict)
    raw_calls = response.get("tool_calls") or []
    assert isinstance(raw_calls, list)
    message = Message(
        role=Role.assistant,
        content=response.get("content"),  # type: ignore[arg-type]
        tool_calls=[
            tool_call_from_text(f"c{i}", str(c["name"]), str(c["arguments_text"]))  # type: ignore[index]
            for i, c in enumerate(raw_calls)
        ],
    )
    result = repair(message, specs, truncated=response.get("finish_reason") == "length")
    expect = case["expect"]
    assert isinstance(expect, dict)
    kinds = [f.kind for f in result.fixes]
    match expect["kind"]:
        case "calls":
            assert result.problem is None, result.problem
            got = [{"name": c.name, "arguments": c.arguments} for c in result.calls]
            assert got == expect["calls"]
            assert kinds == expect["repairs"]
        case "final":
            assert result.calls == [] and result.problem is None
        case "reject":
            assert result.calls == []
            assert result.problem is not None
            assert str(expect["error_contains"]) in result.problem
        case other:
            pytest.fail(f"unknown expect kind {other!r}")


@pytest.mark.parametrize(
    ("name", "raw"),
    [
        ("run_shelx", '{"command":"pwd"}'),
        ("run_shell", '{"command":"pwd","dry_run":true}'),
        ("run_shell", '{"command":"echo one\necho two"}'),
        ("run_shell", '{"command":"pwd"'),
        ("write_file", '{"path":"a.txt","content":"hello",}'),
        ("edit_file", '{"path":"a","old_text":"x","new_text":"y","preview":true}'),
    ],
)
def test_ambiguous_mutation_requires_retry(name: str, raw: str) -> None:
    from kestrel.tools.builtin import BUILTIN_TOOLS

    specs = [BUILTIN_TOOLS[n].spec for n in ("run_shell", "write_file", "edit_file")]
    call = tool_call_from_text("c1", name, raw)
    result = repair(Message(role=Role.assistant, tool_calls=[call]), specs)
    assert result.problem and result.broken == call
    assert not result.calls


def test_example_in_prose_cannot_become_a_shell_command() -> None:
    from kestrel.tools.process import run_shell

    text = 'For example: <tool_call>{"name":"run_shell","arguments":{"command":"pwd"}}</tool_call>'
    result = repair(Message(role=Role.assistant, content=text), [run_shell.spec])
    assert not result.calls and not result.fixes


def test_truncated_reply_never_executes_even_if_first_call_parses() -> None:
    from kestrel.tools.process import run_shell

    call = tool_call_from_text("c1", "run_shell", '{"command":"pwd"}')
    result = repair(
        Message(role=Role.assistant, tool_calls=[call]), [run_shell.spec], truncated=True
    )
    assert result.problem and "cut off" in result.problem
    assert not result.calls


def test_unescape_preserves_quoted_code_and_original_message() -> None:
    from kestrel.tools.files import write_file

    content = r'first\nprint("a\nb")\nlast'
    call = tool_call_from_text("c1", "write_file", json.dumps({"path": "a.py", "content": content}))
    result = repair(Message(role=Role.assistant, tool_calls=[call]), [write_file.spec])
    assert result.calls[0].arguments["content"] == 'first\nprint("a\\nb")\nlast'
    assert call.arguments["content"] == content


def test_schema_can_declare_a_real_arguments_field() -> None:
    spec = ToolSpec(
        name="example", description="", parameters={"properties": {"arguments": {"type": "object"}}}
    )
    call = tool_call_from_text("c1", "example", '{"arguments":{"mode":"fast"}}')
    result = repair(Message(role=Role.assistant, tool_calls=[call]), [spec])
    assert result.calls[0].arguments == call.arguments
    assert not result.fixes
