"""Shared shell driver for scripted input and fake providers."""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path

from kestrel.cli.shell import Session, Shell
from kestrel.core.config import KestrelConfig, ProviderConfig
from kestrel.core.types import (
    Provider,
    Role,
)
from kestrel.providers.fake import FakeProvider
from kestrel.safety.paths import Workspace

type Line = str | type[BaseException]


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
