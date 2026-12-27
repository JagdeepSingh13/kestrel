"""Model selection, credentials and moving a conversation between providers."""

import os
from collections.abc import Sequence
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from kestrel.agents.schema import AgentConfig
from kestrel.cli.commands import credentials, models
from kestrel.core.config import ProviderConfig
from kestrel.providers.openrouter import RemoteModel
from tests.providers.fake import FakeProvider

from .shell_support import make_shell, sent

pytestmark = pytest.mark.usefixtures("shell_data_dir")


def test_saved_router_and_isolated_cloud_chat(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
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
    monkeypatch.setattr(models, "openrouter_models", listing)
    box = Mock(secret=AsyncMock(return_value=key), choose=AsyncMock(return_value="test/model"))
    shell, _ = make_shell([], FakeProvider())
    shell.box = box
    shell.handle("/model cloud setup")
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
    later.handle("/model up")
    assert later.session.up == 1 and later.session.ladder == ["openrouter:test/model"]
    later.handle("/model cloud forget")
    assert not vault and not credentials.preferred(later.env)


def test_cloud_chat_cancel_keeps_local(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    shell, opened = make_shell(
        [], FakeProvider(), env={"OPENROUTER_API_KEY": "fake", "KESTREL_DATA_DIR": str(tmp_path)}
    )
    shell.box = Mock(choose=AsyncMock(return_value=""))
    monkeypatch.setattr(
        models,
        "openrouter_models",
        AsyncMock(return_value=[RemoteModel("a/b", 8192, True, True)]),
    )
    shell.handle("/model openrouter:a/b")
    assert not opened and shell.local_session is None and shell.session.provider == "ollama"


def test_rejected_router_key_is_not_saved(monkeypatch: pytest.MonkeyPatch) -> None:
    storage = Mock()
    monkeypatch.setattr(credentials, "vault", storage)
    monkeypatch.setattr(credentials, "verify", AsyncMock(side_effect=RuntimeError("Rejected")))
    shell, opened = make_shell([], FakeProvider())
    shell.box = Mock(secret=AsyncMock(return_value="sk-or-fake"))
    shell.handle("/model cloud key")
    storage.assert_not_called()
    assert not opened and not shell.session.cloud


def test_refuse_plaintext_keyring(monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import Mock

    import keyring

    backend = Mock()
    monkeypatch.setattr(keyring, "get_keyring", lambda: backend)
    with pytest.raises(RuntimeError, match="keyring unavailable"):
        credentials.vault("save", "sk-or-fake")
    backend.set_password.assert_not_called()


@pytest.mark.parametrize("answer", ["yes", "no"])
def test_cloud_tools_require_consent(
    answer: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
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
        models,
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
    from kestrel.agents.loader import load_agent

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
        models,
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
        models,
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
    assert {t.name for t in fake.calls[2].tools or []} == {
        "read_file",
        "edit_file",
        "write_file",
        "search_files",
        "run_shell",
    }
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
    monkeypatch.setattr(models, "openrouter_models", listing)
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


def test_cloud_setup_picks_a_free_model_and_turns_cloud_on(monkeypatch: pytest.MonkeyPatch) -> None:
    async def list_remote_models(base_url: str) -> list[RemoteModel]:
        return [
            RemoteModel("a/small:free", 32_000, True, True),
            RemoteModel("b/big:free", 128_000, True, True),
            RemoteModel("c/paid", 200_000, True, False),
        ]

    monkeypatch.setattr(models, "openrouter_models", list_remote_models)
    env = {"KESTREL_DATA_DIR": os.environ["KESTREL_DATA_DIR"], "OPENROUTER_API_KEY": "k" * 20}
    shell, _ = make_shell(["/model cloud setup"], FakeProvider(), model="qwen3:8b", env=env)
    shell.run()
    assert shell.session.ladder == ["openrouter:b/big:free"] and shell.session.cloud
    assert shell.prompt().startswith("qwen3:8b ↑ big:free (cloud on)")
    shell.session.cloud = False
    assert "(cloud off)" in shell.prompt()


def test_cloud_on_does_not_let_the_whole_chat_run_on_a_cloud_backend(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = FakeProvider([FakeProvider.text("x")])
    shell, _ = make_shell(["/model cloud on", "hi"], fake)
    shell.config.providers["remote"] = ProviderConfig(base_url="https://cloud.example/v1")
    shell.session.provider = "remote"
    shell.run()
    assert "may not use a remote backend" in capsys.readouterr().err
    assert fake.calls == []


def test_escape_in_the_cloud_model_menu_cancels(monkeypatch: pytest.MonkeyPatch) -> None:
    async def list_remote_models(base_url: str) -> list[RemoteModel]:
        return [RemoteModel("a/m:free", 32_000, True, True)]

    class EscapeBox:
        async def choose(self, question: str, options: Sequence[tuple[str, str]]) -> str:
            return options[-1][0]  # what Esc picks

    monkeypatch.setattr(models, "openrouter_models", list_remote_models)
    env = {"KESTREL_DATA_DIR": os.environ["KESTREL_DATA_DIR"], "OPENROUTER_API_KEY": "k" * 20}
    shell, _ = make_shell(["/model cloud setup"], FakeProvider(), env=env)
    shell.box = EscapeBox()  # type: ignore[assignment]
    shell.run()
    assert shell.session.ladder == [] and not shell.session.cloud
    assert "openrouter" not in shell.config.providers


def test_model_pages_allow_back_and_cancel_without_changing_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    catalog = [RemoteModel(f"demo/{n}", 8192, True, True) for n in range(15)]
    listing = AsyncMock(return_value=catalog)
    monkeypatch.setattr(models, "openrouter_models", listing)
    choose = AsyncMock(side_effect=[">", "<", ""])
    shell, _ = make_shell([], FakeProvider(models=["m"]))
    shell.box = Mock(choose=choose)
    shell.handle("/model")
    pages = [call.args[1] for call in choose.await_args_list]
    assert pages[0] == pages[2]
    assert pages[1][-3:] == [(">", "Next page"), ("<", "Previous page"), ("", "Cancel")]
    assert all(len(page) <= 9 for page in pages)
    assert shell.session.model == "m" and shell.chat_model is None
    listing.assert_awaited_once()
