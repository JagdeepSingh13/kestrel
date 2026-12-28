"""Seam: the interactive shell, driven by scripted input lines and a FakeProvider."""

import json
from collections.abc import AsyncIterator, Sequence
from pathlib import Path

import pytest

from kestrel.agents.schema import AgentConfig
from kestrel.cli.ui.prompt import SlashCompleter
from kestrel.core.types import (
    BackendUnreachableError,
    JSONObject,
    Message,
    ModelResponse,
    Role,
    StreamChunk,
    ToolCall,
    ToolSpec,
)
from kestrel.safety.paths import PathNotAllowedError
from tests.providers.fake import FakeProvider

from .shell_support import Line, history_text, make_shell, sent

pytestmark = pytest.mark.usefixtures("shell_data_dir")


def test_conversation_is_remembered_across_turns() -> None:
    fake = FakeProvider([FakeProvider.text("Hi Jag"), FakeProvider.text("Jag")])
    shell, _ = make_shell(["my name is Jag", "what is my name?"], fake)
    shell.run()
    assert history_text(shell) == ["my name is Jag", "Hi Jag", "what is my name?", "Jag"]
    assert sent(fake, 1) == history_text(shell)[:3]


def test_reasoning_is_not_kept_in_history(capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeProvider([FakeProvider.text("Hi", reasoning="greeting")])
    shell, _ = make_shell(["/model think show", "hello"], fake)
    shell.run()
    assert "greeting" in capsys.readouterr().err  # shown with /model think show
    assert shell.session.history[-1].reasoning is None


def test_clear_forgets_the_conversation() -> None:
    fake = FakeProvider([FakeProvider.text("a"), FakeProvider.text("b")])
    shell, _ = make_shell(["one", "/clear", "two"], fake)
    shell.run()
    assert history_text(shell) == ["two", "b"]


def test_model_switch_keeps_history_and_listing_shows_models(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = FakeProvider([FakeProvider.text("a"), FakeProvider.text("b")], models=["m", "big"])
    shell, _ = make_shell(["one", "/model", "/model big", "two"], fake)
    shell.run()
    assert [c.model for c in fake.calls] == ["m", "big"]
    assert len(shell.session.history) == 4
    assert shell.model_names == ["m", "big"]
    assert "* m" in capsys.readouterr().err


def test_retired_commands_are_inactive(capsys: pytest.CaptureFixture[str]) -> None:
    shell, opened = make_shell([], FakeProvider())
    for name in [
        "provider",
        "agent",
        "ladder",
        "color",
        "cloud",
        "mcp",
        "profile",
        "up",
        "think",
        "report-failure",
        "context",
        "doctor",
    ]:
        assert shell.handle(f"/{name} nope")
        assert f"Unknown command /{name}" in capsys.readouterr().err
    assert shell.session.provider == "ollama" and not opened


def test_backend_error_drops_the_turn_and_shell_continues() -> None:
    fake = FakeProvider([BackendUnreachableError("http://x"), FakeProvider.text("ok")])
    shell, _ = make_shell(["first", "second"], fake)
    shell.run()
    assert history_text(shell) == ["second", "ok"]


class InterruptedProvider(FakeProvider):
    """Starts a reply, then the user presses Ctrl-C."""

    async def stream(
        self,
        messages: Sequence[Message],
        tools: Sequence[ToolSpec] | None = None,
        *,
        model: str,
        temperature: float = 0.2,
        max_tokens: int | None = None,
        json_schema: JSONObject | None = None,
        think: bool | None = None,
    ) -> AsyncIterator[StreamChunk]:
        yield StreamChunk(text="Hel")
        raise KeyboardInterrupt


def test_ctrl_c_during_reply_drops_the_turn_and_shell_continues() -> None:
    shell, _ = make_shell(["hello", "/exit"], InterruptedProvider())
    shell.run()
    assert shell.session.history == []


def test_ctrl_c_at_prompt_is_ignored_and_ctrl_d_exits(capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeProvider([FakeProvider.text("a")])
    shell, _ = make_shell([KeyboardInterrupt, "hi", EOFError, "never read"], fake)
    shell.run()
    assert history_text(shell) == ["hi", "a"]
    assert "Bye" in capsys.readouterr().err


def test_exit_stops_reading() -> None:
    lines: list[Line] = ["/exit", "never sent"]
    shell, _ = make_shell(lines, FakeProvider())
    shell.run()
    assert lines == ["never sent"]


def test_no_model_uses_the_first_one_the_backend_lists() -> None:
    fake = FakeProvider([FakeProvider.text("hi")], models=["qwen3:8b", "other"])
    shell, _ = make_shell(["hello"], fake, model=None)
    shell.run()
    assert [c.model for c in fake.calls] == ["qwen3:8b"]


def test_no_model_anywhere_asks_to_pick_one(capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeProvider(models=[])
    shell, _ = make_shell(["hi"], fake, model=None)
    shell.run()
    assert "No model chosen" in capsys.readouterr().err
    assert fake.calls == []


def test_long_conversation_is_trimmed_to_fit(capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeProvider([FakeProvider.text("x" * 2000) for _ in range(4)])
    shell, _ = make_shell(["one", "two", "three", "four"], fake)
    agent = shell.session.agent
    shell.session.agent = agent.model_copy(
        update={"context": agent.context.model_copy(update={"window": 2600})}
    )
    shell.run()
    assert len(shell.session.history) == 8  # the shell still remembers everything
    last_sent = sent(fake, -1)
    assert last_sent[-1] == "four"
    assert "one" not in last_sent  # but older turns were left out of the prompt
    assert "context trimmed" in capsys.readouterr().err


def test_completer_suggests_commands_and_models() -> None:
    from prompt_toolkit.completion import CompleteEvent
    from prompt_toolkit.document import Document

    completer = SlashCompleter(lambda: ["qwen3:8b", "gemma3:4b"])

    def complete(text: str) -> list[str]:
        return [c.text for c in completer.get_completions(Document(text), CompleteEvent())]

    assert complete("/mo") == ["/model"]
    assert complete("/model q") == ["qwen3:8b"]
    assert complete("/model th") == ["think"]
    assert complete("/model cloud k") == ["key"]
    assert complete("/tools mcp r") == ["restart"]
    assert complete("/trace ex") == ["export"]
    assert complete("hello") == []


def test_the_agent_decides_to_use_tools_and_trace_shows_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "notes.txt").write_text("hi")
    fake = FakeProvider([FakeProvider.tool_call("list_dir", {}), FakeProvider.text("One file.")])
    shell, _ = make_shell(["What is here?", "/trace", "/trace list"], fake)
    shell.run()
    out = capsys.readouterr()
    assert "One file." in out.out  # the agent's answer
    assert "list_dir" in out.err  # tool calls shown live
    for text in ["run_start", "tool_call", "final", "run_end"]:
        assert text in out.out  # /trace timeline
    assert "What is here?" in out.out  # /trace list
    assert len(list((tmp_path / "runs").glob("*.jsonl"))) == 1
    roles = [m.role for m in shell.session.history]
    assert roles == [Role.user, Role.assistant, Role.tool, Role.assistant]


def test_tool_results_carry_over_to_the_next_message(tmp_path: Path) -> None:
    (tmp_path / "notes.txt").write_text("secret plan")
    fake = FakeProvider(
        [
            FakeProvider.tool_call("read_file", {"path": "notes.txt"}),
            FakeProvider.text("It says secret plan."),
            FakeProvider.text("Two words."),
        ]
    )
    shell, _ = make_shell(["read notes.txt", "how many words is it?"], fake)
    shell.run()
    later = " ".join(t or "" for t in sent(fake, 2))
    assert "secret plan" in later  # the file read in turn 1 is still there in turn 2
    assert len(list((tmp_path / "runs").glob("*.jsonl"))) == 2  # one run per message


def test_run_command_is_gone_and_trace_needs_a_run(capsys: pytest.CaptureFixture[str]) -> None:
    shell, _ = make_shell(["/run x", "/trace"], FakeProvider())
    shell.run()
    err = capsys.readouterr().err
    assert "Unknown command /run" in err
    assert "No runs yet" in err


def test_nested_tools_and_workspace(capsys: pytest.CaptureFixture[str]) -> None:
    shell, _ = make_shell([], FakeProvider())
    for line in ["/code", "/tools", "/tools context", "/tools mcp", "/workspace elsewhere"]:
        assert shell.handle(line)
    err = capsys.readouterr().err
    assert "run_shell" in err and "confirm" in err
    assert "Estimated context" in err and "No MCP servers configured" in err
    assert "elsewhere is not a folder in the workspace" in err


def test_nested_commands_respect_remote_session_limits(capsys: pytest.CaptureFixture[str]) -> None:
    from kestrel.providers.openrouter import RemoteModel

    shell, opened = make_shell([], FakeProvider())
    shell.chat_model = RemoteModel("a/b", 8192, True, True)
    for line in ["/tools mcp", "/model cloud setup", "/model up", "/trace export", "/retry"]:
        assert shell.handle(line)
        assert "Choose a local model" in capsys.readouterr().err
    shell.handle("/tools context")
    assert "Estimated context" in capsys.readouterr().err
    assert not opened


def test_status_line_shows_model_agent_and_context_use() -> None:
    fake = FakeProvider([FakeProvider.text("x" * 3500)])
    shell, _ = make_shell(["hi"], fake)
    assert "context 0%" in shell.prompt()
    shell.run()
    assert "context 7% of 16K" in shell.prompt()  # system prompt, tools and the reply


def test_report_failure_saves_the_broken_step_and_trace_shows_its_prompt(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    broken = ToolCall(
        id="c1",
        name="list_dir",
        arguments_text="{'path': '.',}",
        arguments_error="not valid JSON",
    )
    fake = FakeProvider(
        [
            ModelResponse(message=Message(role=Role.assistant, tool_calls=[broken]), raw_text=""),
            FakeProvider.text("Gave up."),
        ]
    )
    shell, _ = make_shell(
        ["look around", "/trace export", "/trace last --prompt 1", "/trace last --prompt 9"],
        fake,
    )
    shell.session.agent = AgentConfig(name="t", tools=["list_dir"])
    shell.run()
    out = capsys.readouterr()
    [report] = list((tmp_path / "reports").glob("*.json"))
    case = json.loads(report.read_text(encoding="utf-8"))
    assert case["source"]["step"] == 1  # the step with the broken call
    assert case["response"]["tool_calls"] == [
        {"name": "list_dir", "arguments_text": "{'path': '.',}"}
    ]
    assert [t["name"] for t in case["tools"]] == ["list_dir"]
    assert case["expect"]["kind"].startswith("TODO")
    assert "look around" in out.out  # the prompt of step 1, as sent
    assert "Step 9 has no logged prompt" in out.err


def test_thinking_is_off_unless_turned_on(capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeProvider([FakeProvider.text("a"), FakeProvider.text("b")])
    shell, _ = make_shell(["one", "/model think on", "two", "/model think"], fake)
    shell.run()
    assert [c.think for c in fake.calls] == [False, None]  # off, then left to the model
    assert "Thinking: on" in capsys.readouterr().err


def test_status_line_shows_the_window_the_backend_really_loaded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kestrel.cli import agent_run
    from kestrel.providers.profiles import Profile

    async def small(name: str, base_url: str, model: str, known: Profile | None) -> Profile:
        return Profile(backend=base_url, model=model, kind="ollama", window=4096, probed_at="t")

    monkeypatch.setattr(agent_run, "probe_profile", small)
    shell, _ = make_shell(["hi"], FakeProvider([FakeProvider.text("hello")]))
    shell.run()
    assert "of 4K (backend loaded it small" in shell.prompt()


def test_only_links_the_user_typed_count_as_theirs() -> None:
    from kestrel.core.context import NOTE_PREFIX, ContextManager
    from kestrel.core.types import Message, Role
    from kestrel.runtime import _user_urls  # pyright: ignore[reportPrivateUsage]

    talk = ContextManager(None)
    talk.add(Message(role=Role.user, content="see https://mine.example/a."))
    talk.add(Message(role=Role.assistant, content="try https://model.example/b"))
    talk.add(Message(role=Role.tool, content="https://page.example/c", tool_call_id="t"))
    talk.add(Message(role=Role.user, content=NOTE_PREFIX + " https://note.example/d"))
    assert _user_urls("and https://now.example/e", talk) == {
        "https://mine.example/a",
        "https://now.example/e",
    }


def test_retry_sends_the_last_message_again_with_the_rejected_answer() -> None:
    fake = FakeProvider([FakeProvider.text("the total is 120000"), FakeProvider.text("151600")])
    shell, _ = make_shell(["total revenue?", "/retry"], fake)
    shell.run()
    resent = fake.calls[1].messages[-1].content or ""
    assert resent.startswith("total revenue?") and "the total is 120000" in resent
    texts = history_text(shell)
    assert "the total is 120000" not in texts  # the rejected turn is gone
    assert texts[-1] == "151600"


def test_retry_up_needs_a_model_above(capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeProvider([FakeProvider.text("x")])
    shell, _ = make_shell(["hi", "/retry up"], fake)
    shell.run()
    assert "No next model configured" in capsys.readouterr().err
    assert len(fake.calls) == 1


def test_a_retry_that_fails_keeps_the_earlier_turn() -> None:
    from kestrel.core.types import BackendUnreachableError

    fake = FakeProvider(
        [FakeProvider.text("first answer"), BackendUnreachableError("http://localhost:11434")]
    )
    shell, _ = make_shell(["q1", "/retry"], fake)
    shell.run()
    assert history_text(shell)[-2:] == ["q1", "first answer"]


def test_a_conversation_is_saved_and_can_be_resumed() -> None:
    fake = FakeProvider([FakeProvider.text("hi there"), FakeProvider.text("still here")])
    shell, _ = make_shell(["hello", "/clear"], fake)
    shell.run()
    assert shell.session.session_id is None and shell.session.history == []
    later, _ = make_shell(["/resume last", "and now?"], fake)
    later.run()
    assert history_text(later)[:2] == ["hello", "hi there"]
    assert history_text(later)[-1] == "still here"
    saved = later.sessions.load(later.session.session_id or "")
    assert saved is not None and saved[0].messages == 4  # the resumed session grew


def test_a_turn_that_was_not_kept_is_not_saved() -> None:
    from kestrel.core.types import BackendUnreachableError

    fake = FakeProvider([BackendUnreachableError("http://localhost:11434")])
    shell, _ = make_shell(["hello"], fake)
    shell.run()
    assert shell.sessions.recent() == []


def test_workspace_name_narrows_the_agents_folder_and_resume_restores_it(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = FakeProvider([FakeProvider.text("ok"), FakeProvider.text("again")])
    shell, _ = make_shell(["/workspace calc", "hello", "/workspace ../..", "/clear"], fake)
    top = shell.top.root
    (top / "calc").mkdir(exist_ok=True)
    (top / "outside-link").symlink_to(top.parent)
    shell.run()
    assert shell.workspace.root == top / "calc"  # "../.." was refused
    assert "outside the workspace" in capsys.readouterr().err
    assert "in calc" in shell.prompt()
    with pytest.raises(PathNotAllowedError):
        shell.narrow("outside-link")
    shell.narrow("")
    assert shell.workspace is shell.top and " in " not in shell.prompt()

    later, _ = make_shell(["/resume last", "/workspace"], fake)
    later.run()
    assert later.workspace.root == later.top.root  # /workspace alone: all of it again
    later_again, _ = make_shell(["/resume last"], fake)
    later_again.run()
    assert later_again.workspace.root == top / "calc"  # the saved folder came back


def test_simplified_command_menu(capsys: pytest.CaptureFixture[str]) -> None:
    from kestrel.cli.commands.registry import command_names

    names = command_names(False)
    assert names == [
        "model",
        "chat",
        "code",
        "team",
        "tools",
        "workspace",
        "clear",
        "resume",
        "retry",
        "trace",
        "help",
        "exit",
    ]
    assert not set(names).intersection({"local", "agents", "home", "sessions", "quit"})
    shell, opened = make_shell([], FakeProvider())
    shell.handle("/help")
    basic = capsys.readouterr().err
    assert [line.split()[0] for line in basic.splitlines()] == ["/" + name for name in names]
    assert "/help all" not in basic and "/ladder" not in basic
    assert shell.chat_model is None and not opened
    shell.handle("/resume list")
    assert "No saved sessions" in capsys.readouterr().err


def test_trace_compare_is_offline(capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeProvider([FakeProvider.text("done")])
    shell, _ = make_shell(["hello", "/trace --compare last", "/trace --compare"], fake)
    shell.run()
    out = capsys.readouterr()
    assert "No difference in compared events" in out.out
    assert "Usage: /trace" in out.err
    assert len(fake.calls) == 1


def test_damaged_trace_keeps_shell_open(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    runs = tmp_path / "runs"
    runs.mkdir(exist_ok=True)
    (runs / "broken.jsonl").write_text("invalid json")
    shell, _ = make_shell([], FakeProvider(), env={"KESTREL_DATA_DIR": str(tmp_path)})
    assert shell.handle("/trace broken")
    assert "Could not read the run log" in capsys.readouterr().err
    assert shell.handle("/help")


def test_interactive_team_keeps_review_and_three_traces(shell_data_dir: Path) -> None:
    (shell_data_dir / "file.py").write_text("value = 42")
    fake = FakeProvider(
        [
            FakeProvider.text("Target: file.py | value | Explorer hints"),
            FakeProvider.tool_call("read_file", {"path": "file.py"}),
            FakeProvider.text("Coder opinion"),
            FakeProvider.tool_call("read_file", {"path": "file.py"}),
            FakeProvider.text("NO_FINDING"),
        ]
    )
    shell, _ = make_shell(["/team", "Explain the value"], fake)
    shell.run()
    assert " · team" in shell.prompt()
    assert "Explorer hints" in str(sent(fake, 1))
    assert "Explorer hints" not in str(history_text(shell))
    assert "Explorer hints" not in str(sent(fake, 3))
    assert "Coder opinion" not in str(sent(fake, 3))
    assert "file.py" in str(sent(fake, 3))
    assert {t.name for t in fake.calls[3].tools or []} == {"read_file", "list_dir", "search_files"}
    assert "No counterexample reported" in str(history_text(shell))
    assert shell.session.session_id
    assert len(shell.sessions.runs(shell.session.session_id)) == 3
    shell.handle("/code")
    assert not shell.session.team
    shell.handle("/resume last")
    assert shell.session.team
    shell.handle("/chat")
    assert not shell.session.team


def test_team_feedback_reaches_coder_only_on_followup(shell_data_dir: Path) -> None:
    (shell_data_dir / "calc.py").write_text("def mean(values):\n    return 0")
    claim = json.dumps(
        dict(file="calc.py", line=2, source="return 0", input="mean([5])", expected=5, actual=0)
    )
    fake = FakeProvider(
        [
            FakeProvider.text("Target: calc.py | mean | compute mean"),
            FakeProvider.text("Inspected"),
            FakeProvider.tool_call("read_file", {"path": "calc.py"}),
            FakeProvider.text(claim),
            FakeProvider.text("Target: calc.py | mean | compute mean"),
            FakeProvider.text("Follow-up"),
            FakeProvider.tool_call("read_file", {"path": "calc.py"}),
            FakeProvider.text("NO_FINDING"),
        ]
    )
    shell, _ = make_shell([], fake)
    shell.handle("/team Review mean")
    assert len(fake.calls) == 4
    shell.handle("Explain the previous finding")
    assert 'source="reviewer"' in str(sent(fake, 5))
    assert "mean([5])" in str(sent(fake, 5))
    assert all("mean([5])" not in str(sent(fake, i)) for i in (4, 6))


def test_team_demo_is_separate(shell_data_dir: Path) -> None:
    fake = FakeProvider(
        [
            FakeProvider.text("Project chat"),
            FakeProvider.text("Target: file.py | value | Explorer hints"),
            FakeProvider.tool_call("read_file", {"path": "stats.py"}),
            FakeProvider.text("Coder opinion"),
            FakeProvider.tool_call("read_file", {"path": "stats.py"}),
            FakeProvider.text("NO_FINDING"),
        ]
    )
    shell, _ = make_shell(["hello", "/team demo review"], fake)
    shell.run()
    assert history_text(shell) == ["hello", "Project chat"]
    assert not shell.session.team
    assert "Project chat" not in str(sent(fake, 1))
    assert "len(values) == 1" in str(sent(fake, 3))
    assert not (shell_data_dir / "stats.py").exists()
    assert len(shell.sessions.recent()) == 1
