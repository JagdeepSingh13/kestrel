"""Seam: the interactive shell, driven by scripted input lines and a FakeProvider."""

import json
from collections.abc import AsyncGenerator, AsyncIterator, Sequence
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from kestrel.agents.schema import AgentConfig
from kestrel.cli.prompt import SlashCompleter
from kestrel.cli.shell import Session, Shell
from kestrel.core.config import KestrelConfig, ProviderConfig
from kestrel.core.types import (
    BackendUnreachableError,
    JSONObject,
    Message,
    ModelResponse,
    Provider,
    Role,
    StreamChunk,
    ToolCall,
    ToolSpec,
)
from kestrel.providers.fake import FakeProvider
from kestrel.safety.paths import PathNotAllowedError, Workspace

type Line = str | type[BaseException]


@pytest.fixture(autouse=True)
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Run logs and the workspace go to a temp folder, never the real home."""
    monkeypatch.setenv("KESTREL_DATA_DIR", str(tmp_path))
    return tmp_path


def make_shell(
    lines: list[Line],
    provider: Provider,
    model: str | None = "m",
    env: dict[str, str] | None = None,
) -> tuple[Shell, list[str]]:
    """A shell whose input is `lines` (an exception class is raised instead of read)."""
    import os

    env = env or {"KESTREL_DATA_DIR": os.environ["KESTREL_DATA_DIR"]}
    opened: list[str] = []

    @asynccontextmanager
    async def open_provider(name: str, config: ProviderConfig) -> AsyncGenerator[Provider]:
        opened.append(name)
        yield provider

    def read_line(prompt: str) -> str:
        if not lines:
            raise EOFError
        item = lines.pop(0)
        if isinstance(item, str):
            return item
        raise item

    shell = Shell(
        KestrelConfig(),
        Session(provider="ollama", model=model),
        open_provider=open_provider,
        env=env,
        workspace=Workspace(Path(env["KESTREL_DATA_DIR"])),
        read_line=read_line,
    )
    return shell, opened


def history_text(shell: Shell) -> list[str | None]:
    return [m.content for m in shell.session.history]


def sent(fake: FakeProvider, call: int) -> list[str | None]:
    """What the model got on one call, without the system prompt."""
    return [m.content for m in fake.calls[call].messages if m.role is not Role.system]


def test_conversation_is_remembered_across_turns() -> None:
    fake = FakeProvider([FakeProvider.text("Hi Jag"), FakeProvider.text("Jag")])
    shell, _ = make_shell(["my name is Jag", "what is my name?"], fake)
    shell.run()
    assert history_text(shell) == ["my name is Jag", "Hi Jag", "what is my name?", "Jag"]
    assert sent(fake, 1) == history_text(shell)[:3]


def test_reasoning_is_not_kept_in_history(capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeProvider([FakeProvider.text("Hi", reasoning="greeting")])
    shell, _ = make_shell(["/think show", "hello"], fake)
    shell.run()
    assert "greeting" in capsys.readouterr().err  # shown with /think show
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


def test_provider_switch_uses_the_new_backend() -> None:
    fake = FakeProvider([FakeProvider.text("a")])
    shell, opened = make_shell(["/provider lmstudio", "hi"], fake)
    shell.run()
    assert opened == ["lmstudio"]


def test_unknown_command_and_provider_are_explained(capsys: pytest.CaptureFixture[str]) -> None:
    shell, _ = make_shell(["/nope", "/provider nope"], FakeProvider())
    shell.run()
    err = capsys.readouterr().err
    assert "Unknown command /nope" in err
    assert "Known providers" in err
    assert shell.session.provider == "ollama"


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


def test_agent_commands(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    env = {"KESTREL_DATA_DIR": str(tmp_path), "KESTREL_CONFIG": str(tmp_path / "c.toml")}
    lines: list[Line] = [
        "/agent",
        "/agent counter",
        "/tools",
        "/workspace elsewhere",
        "/agent nope",
    ]
    shell, _ = make_shell(lines, FakeProvider(), env=env)
    shell.run()
    err = capsys.readouterr().err
    assert "default" in err and "counter" in err  # /agent
    assert shell.session.agent.name == "counter"
    assert "write_file" in err and "overwrite: confirm" in err  # /tools
    assert "elsewhere is not a folder in the workspace" in err  # /workspace NAME must exist
    assert "No agent named 'nope'" in err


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
        ["look around", "/report-failure", "/trace last --prompt 1", "/trace last --prompt 9"],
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
    shell, _ = make_shell(["one", "/think on", "two", "/think"], fake)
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
    from kestrel.cli.agent_run import _user_urls  # pyright: ignore[reportPrivateUsage]
    from kestrel.core.context import ContextManager
    from kestrel.core.types import Message, Role
    from kestrel.reliability.nudge import NOTE

    talk = ContextManager(None)
    talk.add(Message(role=Role.user, content="see https://mine.example/a."))
    talk.add(Message(role=Role.assistant, content="try https://model.example/b"))
    talk.add(Message(role=Role.tool, content="https://page.example/c", tool_call_id="t"))
    talk.add(Message(role=Role.user, content=NOTE + " https://note.example/d"))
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
    assert "No model above the current one" in capsys.readouterr().err
    assert len(fake.calls) == 1


def test_cloud_setup_picks_a_free_model_and_turns_cloud_on(monkeypatch: pytest.MonkeyPatch) -> None:
    import os

    from kestrel.cli import commands
    from kestrel.providers.openrouter import RemoteModel

    async def models(base_url: str) -> list[RemoteModel]:
        return [
            RemoteModel("a/small:free", 32_000, True, True),
            RemoteModel("b/big:free", 128_000, True, True),
            RemoteModel("c/paid", 200_000, True, False),
        ]

    monkeypatch.setattr(commands, "openrouter_models", models)
    env = {"KESTREL_DATA_DIR": os.environ["KESTREL_DATA_DIR"], "OPENROUTER_API_KEY": "k" * 20}
    shell, _ = make_shell(["/cloud setup"], FakeProvider(), model="qwen3:8b", env=env)
    shell.run()
    assert shell.session.ladder == ["openrouter:b/big:free"] and shell.session.cloud
    assert shell.prompt().startswith("qwen3:8b ↑ big:free (cloud on)")
    shell.session.cloud = False
    assert "(cloud off)" in shell.prompt()


def test_a_retry_that_fails_keeps_the_earlier_turn() -> None:
    from kestrel.core.types import BackendUnreachableError

    fake = FakeProvider(
        [FakeProvider.text("first answer"), BackendUnreachableError("http://localhost:11434")]
    )
    shell, _ = make_shell(["q1", "/retry"], fake)
    shell.run()
    assert history_text(shell)[-2:] == ["q1", "first answer"]


def test_cloud_on_does_not_let_the_whole_chat_run_on_a_cloud_backend(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = FakeProvider([FakeProvider.text("x")])
    shell, _ = make_shell(["/cloud on", "hi"], fake)
    shell.config.providers["remote"] = ProviderConfig(base_url="https://cloud.example/v1")
    shell.session.provider = "remote"
    shell.run()
    assert "may not use a remote backend" in capsys.readouterr().err
    assert fake.calls == []


def test_escape_in_the_cloud_model_menu_cancels(monkeypatch: pytest.MonkeyPatch) -> None:
    import os
    from collections.abc import Sequence

    from kestrel.cli import commands
    from kestrel.providers.openrouter import RemoteModel

    async def models(base_url: str) -> list[RemoteModel]:
        return [RemoteModel("a/m:free", 32_000, True, True)]

    class EscapeBox:
        async def choose(self, question: str, options: Sequence[tuple[str, str]]) -> str:
            return options[-1][0]  # what Esc picks

    monkeypatch.setattr(commands, "openrouter_models", models)
    env = {"KESTREL_DATA_DIR": os.environ["KESTREL_DATA_DIR"], "OPENROUTER_API_KEY": "k" * 20}
    shell, _ = make_shell(["/cloud setup"], FakeProvider(), env=env)
    shell.box = EscapeBox()  # type: ignore[assignment]
    shell.run()
    assert shell.session.ladder == [] and not shell.session.cloud
    assert "openrouter" not in shell.config.providers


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


def test_saved_router_and_isolated_cloud_chat(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from unittest.mock import AsyncMock, Mock

    from kestrel.cli import commands, credentials
    from kestrel.providers.openrouter import RemoteModel

    key = "sk-or-test-secret-not-real"
    vault: dict[str, str] = {}

    def storage(action: str, secret: str = "") -> str | None:
        if action == "save":
            vault["key"] = secret
        if action == "delete":
            vault.clear()
        return vault.get("key")

    monkeypatch.setattr(credentials, "vault", storage)
    check = AsyncMock()
    monkeypatch.setattr(credentials, "verify", check)
    listing = AsyncMock(
        return_value=[RemoteModel("test/model", 32000, True, False, 0.000001, 0.000002)]
    )
    monkeypatch.setattr(commands, "openrouter_models", listing)
    box = Mock(secret=AsyncMock(return_value=key), choose=AsyncMock(return_value="test/model"))
    shell, _ = make_shell([], FakeProvider())
    shell.box = box
    shell.handle("/cloud setup")
    assert vault == {"key": key}
    check.assert_awaited_once_with(key)
    assert credentials.preferred(shell.env) == "test/model"
    assert key not in shell.config.model_dump_json()
    assert key not in repr(shell.config)
    assert key not in str(shell.env)
    assert all(key.encode() not in f.read_bytes() for f in tmp_path.rglob("*") if f.is_file())
    fake = FakeProvider(
        [
            FakeProvider.text("private reply"),
            FakeProvider.text("cloud reply"),
            FakeProvider.text("second reply"),
            FakeProvider.text("local again"),
        ]
    )
    later, opened = make_shell([], fake)
    later.handle("local secret")
    later.box = Mock(choose=AsyncMock(return_value="yes"))
    later.handle("/model openrouter:test/model")
    assert "CLOUD" in later.prompt()
    assert later.config.provider("openrouter").api_key({}) == key
    later.handle("first cloud turn")
    later.handle("/code")
    later.handle("follow up")
    assert "first cloud turn" in sent(fake, 2) and "cloud reply" in sent(fake, 2)
    assert "local secret" not in sent(fake, 2) and not fake.calls[2].tools
    later.box.choose.return_value = "restore"
    later.handle("/model")
    later.box.choose.return_value = "yes"
    later.handle("back home")
    assert "local secret" in sent(fake, 3) and "cloud reply" not in sent(fake, 3)
    assert opened == ["ollama", "openrouter", "openrouter", "ollama", "ollama"]
    assert len(later.sessions.recent(10)) == 1
    later.handle("/up")
    assert later.session.up == 1 and later.session.ladder == ["openrouter:test/model"]
    later.handle("/cloud forget")
    assert not vault and not credentials.preferred(later.env)


def test_cloud_chat_cancel_keeps_local(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from unittest.mock import AsyncMock, Mock

    from kestrel.cli import commands
    from kestrel.providers.openrouter import RemoteModel

    shell, opened = make_shell(
        [], FakeProvider(), env={"OPENROUTER_API_KEY": "fake", "KESTREL_DATA_DIR": str(tmp_path)}
    )
    shell.box = Mock(choose=AsyncMock(return_value=""))
    monkeypatch.setattr(
        commands,
        "openrouter_models",
        AsyncMock(return_value=[RemoteModel("a/b", 8192, True, True)]),
    )
    shell.handle("/model openrouter:a/b")
    assert not opened and shell.local_session is None and shell.session.provider == "ollama"


def test_rejected_router_key_is_not_saved(monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import AsyncMock, Mock

    from kestrel.cli import credentials

    storage = Mock()
    monkeypatch.setattr(credentials, "vault", storage)
    monkeypatch.setattr(credentials, "verify", AsyncMock(side_effect=RuntimeError("Rejected")))
    shell, opened = make_shell([], FakeProvider())
    shell.box = Mock(secret=AsyncMock(return_value="sk-or-fake"))
    shell.handle("/cloud key")
    storage.assert_not_called()
    assert not opened and not shell.session.cloud


def test_refuse_plaintext_keyring(monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import Mock

    import keyring

    from kestrel.cli import credentials

    backend = Mock()
    monkeypatch.setattr(keyring, "get_keyring", lambda: backend)
    with pytest.raises(RuntimeError, match="keyring unavailable"):
        credentials.vault("save", "sk-or-fake")
    backend.set_password.assert_not_called()


@pytest.mark.parametrize("answer", ["yes", "no"])
def test_cloud_tools_require_consent(
    answer: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from unittest.mock import AsyncMock, Mock

    from kestrel.cli import commands
    from kestrel.providers.openrouter import RemoteModel

    (tmp_path / "notes.txt").write_text("cobalt indicator")
    fake = FakeProvider(
        [
            FakeProvider.tool_call("read_file", {"path": "notes.txt"}),
            FakeProvider.text("Done"),
            FakeProvider.text("Follow-up"),
        ]
    )
    shell, _ = make_shell(
        [], fake, env={"OPENROUTER_API_KEY": "fake", "KESTREL_DATA_DIR": str(tmp_path)}
    )
    shell.session.agent = AgentConfig(
        name="custom",
        tools=["read_file"],
        permissions={"read_file": "confirm"},
        provider="ollama",
        model=["small", "large"],
    )
    choose = AsyncMock(side_effect=["tools", answer, "restore"])
    shell.box = Mock(choose=choose)
    monkeypatch.setattr(
        commands,
        "openrouter_models",
        AsyncMock(return_value=[RemoteModel("a/b", 8192, True, True)]),
    )
    shell.handle("/model openrouter:a/b")
    assert "CLOUD TOOLS" in shell.prompt()
    shell.handle("read notes")
    shell.handle("what did you see?")
    assert choose.await_count == 2
    assert fake.calls[0].tools
    for i in (1, 2):
        assert ("cobalt indicator" in str(sent(fake, i))) == (answer == "yes")
    shell.handle("/model")
    assert not shell.session.history and not shell.session.seen_files


def test_cloud_inherits_local_tools_and_permissions(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from unittest.mock import AsyncMock, Mock

    from kestrel.agents.loader import load_agent
    from kestrel.cli import commands
    from kestrel.providers.openrouter import RemoteModel

    (tmp_path / "notes.txt").write_text("blue jay")
    fake = FakeProvider(
        [
            FakeProvider.tool_call("read_file", {"path": "notes.txt"}),
            FakeProvider.tool_call("run_shell", {"command": "echo hello"}),
            FakeProvider.tool_call("python_exec", {"code": "print(123)"}),
            FakeProvider.text("Finished"),
        ]
    )
    shell, opened = make_shell(
        [], fake, env={"OPENROUTER_API_KEY": "fake", "KESTREL_DATA_DIR": str(tmp_path)}
    )
    original = load_agent("default", shell.env)
    shell.session.agent = original
    choose = AsyncMock(side_effect=["tools", "no", "no", "restore", "tools", "restore"])
    shell.box = Mock(choose=choose)
    monkeypatch.setattr(
        commands,
        "openrouter_models",
        AsyncMock(return_value=[RemoteModel("a/b", 8192, True, True)]),
    )
    shell.handle("/model openrouter:a/b")
    shell.handle("read and check")
    assert opened == ["openrouter"]
    assert "blue jay" in str(sent(fake, 1))
    assert choose.await_count == 3
    assert {t.name for t in fake.calls[0].tools or []} == set(original.tools)
    shell.handle("/model")
    assert shell.session.agent is original
    custom = AgentConfig(
        name="custom",
        mcp={"files": ["read_text"]},
        permissions={},
        provider="ollama",
        model=["a", "b"],
    )
    shell.session.agent = custom
    shell.handle("/model openrouter:a/b")
    assert shell.session.agent.mcp == custom.mcp
    assert not shell.session.agent.allow_cloud
    assert "CLOUD TOOLS" in shell.prompt()
    assert shell.session.agent.provider is None and not shell.ladder_names()
    shell.handle("/model")
    assert shell.session.agent is custom


def test_shared_cloud_round_trip_and_modes(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from unittest.mock import AsyncMock, Mock

    from kestrel.cli import commands
    from kestrel.providers.openrouter import RemoteModel

    (tmp_path / "notes.txt").write_text("project cobalt private_token_value")
    fake = FakeProvider(
        [
            FakeProvider.tool_call("read_file", {"path": "notes.txt"}),
            FakeProvider.text("Local answer"),
            FakeProvider.text("Cloud code answer"),
            FakeProvider.text("Cloud chat answer"),
            FakeProvider.text("Local followup"),
            FakeProvider.text("Cloud again"),
        ]
    )
    shell, opened = make_shell(
        [],
        fake,
        env={
            "OPENROUTER_API_KEY": "dummy",
            "KESTREL_DATA_DIR": str(tmp_path),
            "EXAMPLE_TOKEN": "private_token_value",
        },
    )
    monkeypatch.setattr(
        commands,
        "openrouter_models",
        AsyncMock(return_value=[RemoteModel("a/b", 8192, True, True)]),
    )
    shell.handle("/chat")
    shell.handle("read notes")
    original_id = shell.session.session_id
    assert original_id
    choose = AsyncMock(side_effect=["continue", "continue_plain", "", "enable"])
    shell.box = Mock(choose=choose)
    shell.handle("/model openrouter:a/b")
    shell.handle("/code")
    assert shell.session.model == "a/b" and shell.shared_chat
    shell.handle("write a plan")
    assert "project cobalt" in str(sent(fake, 2))
    assert "private_token_value" not in str(sent(fake, 2))
    assert "run_tests" in {t.name for t in fake.calls[2].tools or []}
    saved = shell.sessions.load(original_id)
    assert saved and saved[0].provider == "ollama" and saved[0].agent == "coder"
    assert saved[1][-1].content == "Cloud code answer"
    shell.handle("/chat")
    shell.handle("explain")
    assert "Cloud code answer" in sent(fake, 3)
    assert "run_shell" in {t.name for t in fake.calls[3].tools or []}
    shell.handle("/model local:m")
    shell.handle("continue locally")
    assert "private_token_value" in str(sent(fake, 4))
    assert "Cloud chat answer" in sent(fake, 4)
    shell.handle("/model openrouter:a/b")
    shell.handle("/code")
    assert not shell.session.agent.tools
    shell.handle("/code")
    shell.handle("continue coding")
    assert "Local followup" in sent(fake, 5)
    shell.handle("/model local:m")
    assert shell.session.agent.name == "coder"
    assert shell.session.session_id == original_id and len(shell.sessions.recent()) == 1
    assert opened == ["ollama", "openrouter", "openrouter", "ollama", "openrouter"]


def test_unified_model_picker(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from unittest.mock import AsyncMock, Mock

    from kestrel.cli import commands
    from kestrel.providers.openrouter import RemoteModel

    fake = FakeProvider(
        [FakeProvider.text(t) for t in ("first", "second", "third", "last")], models=["m", "big"]
    )
    shell, _ = make_shell(
        [], fake, env={"OPENROUTER_API_KEY": "placeholder", "KESTREL_DATA_DIR": str(tmp_path)}
    )
    listing = AsyncMock(
        return_value=[
            RemoteModel("vendor/free", 8192, True, True),
            RemoteModel("vendor/paid", 8192, True, False),
        ]
    )
    monkeypatch.setattr(commands, "openrouter_models", listing)
    choose = AsyncMock(
        side_effect=[
            "openrouter:vendor/free",
            "",
            "openrouter:vendor/free",
            "continue",
            "openrouter:vendor/paid",
            "continue",
            "local:big",
        ]
    )
    shell.handle("/code")
    shell.handle("start")
    shell.box = Mock(choose=choose)
    shell.handle("/model")
    assert not shell.chat_model and shell.session.model == "m"
    assert {v for v, _ in choose.await_args_list[0].args[1]} == {
        "local:m",
        "local:big",
        "openrouter:vendor/free",
        "openrouter:vendor/paid",
        "",
    }
    shell.handle("/model")
    shell.handle("next")
    shell.handle("/model search paid")
    shell.handle("again")
    listing.side_effect = OSError("offline")
    shell.handle("/model")
    shell.handle("finish")
    assert [c.model for c in fake.calls] == ["m", "vendor/free", "vendor/paid", "big"]
    assert shell.session.agent.name == "coder" and shell.session.provider == "ollama"
    assert shell.local_session is None
    assert all(t in sent(fake, 3) for t in ("first", "second", "third"))
    assert len(shell.sessions.recent()) == 1
    assert listing.await_count == 4


def test_simplified_command_menu(capsys: pytest.CaptureFixture[str]) -> None:
    from kestrel.cli.commands import command_names

    names = command_names(False)
    assert names[:3] == ["model", "chat", "code"]
    assert not set(names).intersection({"local", "agents", "home", "sessions", "quit"})
    shell, opened = make_shell([], FakeProvider())
    shell.handle("/help")
    basic = capsys.readouterr().err
    assert "/model" in basic and "/help all" in basic and "/ladder" not in basic
    shell.handle("/help all")
    assert "/ladder" in capsys.readouterr().err
    shell.handle("/cloud chat")
    assert shell.chat_model is None and not opened
    shell.handle("/resume list")
    assert "No saved sessions" in capsys.readouterr().err
