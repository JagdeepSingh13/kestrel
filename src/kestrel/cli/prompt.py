"""Shared terminal input pieces (prompt_toolkit), in the Claude Code style.

- `SlashCompleter`: the `/commands` (with their help) and model names offered as you type.
- `input_history`: lines typed in the shell, saved between sessions.
"""

from collections.abc import Callable, Iterable, Mapping, Sequence

from prompt_toolkit.completion import CompleteEvent, Completer, Completion
from prompt_toolkit.document import Document
from prompt_toolkit.history import FileHistory, History
from prompt_toolkit.styles import Style

from kestrel.agents.loader import list_agents
from kestrel.cli.commands import COMMANDS, command_names
from kestrel.cli.shell import Shell
from kestrel.core.config import default_data_dir
from kestrel.safety.paths import PathNotAllowedError

HISTORY_FILE = "shell_history"
MAX_SUGGESTIONS = 6
POINTER = "\u276f"
"""The heavy angle that marks the chosen menu line."""

STYLE = Style.from_dict(
    {
        "border": "#5085b5",
        "status": "#99aabc",
        "local": "bold ansibrightcyan",
        "cloud": "bold ansibrightmagenta",
        "user": "bold ansibrightblue",
        "action": "bold ansibrightyellow",
        "suggestion": "#99aabc",
        "suggestion.selected": "bold reverse ansibrightcyan",
        "menu.selected": "bold reverse ansibrightcyan",
        "spinner": "#d78700",
    }
)


class SlashCompleter(Completer):
    """Completes `/command` names (with their help text), and model names after `/model `."""

    def __init__(self, model_names: Callable[[], Sequence[str]]) -> None:
        """`model_names` returns the models last listed by `/model`."""
        self._model_names = model_names

    def in_cloud(self) -> bool:
        return False

    def get_completions(
        self, document: Document, complete_event: CompleteEvent
    ) -> Iterable[Completion]:
        """Suggestions for the text before the cursor."""
        text = document.text_before_cursor
        if not text.startswith("/"):
            return
        if text.startswith("/model "):
            typed = text[len("/model ") :]
            for name in self._model_names():
                if name.startswith(typed):
                    yield Completion(name, start_position=-len(typed))
            return
        if " " not in text:
            for name in command_names(self.in_cloud()):
                command = COMMANDS[name]
                if name.startswith(text[1:]):
                    yield Completion(
                        f"/{name}", start_position=-len(text), display_meta=command.help
                    )


type InputHistory = History
"""Lines typed in the shell, saved between sessions."""


def input_history(env: Mapping[str, str]) -> InputHistory:
    """The shell's input history file in the data dir."""
    data_dir = default_data_dir(env)
    data_dir.mkdir(parents=True, exist_ok=True)
    return FileHistory(str(data_dir / HISTORY_FILE))


class Suggestions(SlashCompleter):
    """Complete project paths, agent names and built-in slash commands."""

    def __init__(self, shell: Shell) -> None:
        self.shell = shell
        super().__init__(lambda: shell.model_names)

    def in_cloud(self) -> bool:
        return self.shell.chat_model is not None

    def get_completions(
        self, document: Document, complete_event: CompleteEvent
    ) -> Iterable[Completion]:
        text = document.text_before_cursor
        cmd, space, word = text.partition(" ")
        if cmd in ("/code", "/workspace") and space:
            workspace = self.shell.top
            folders = True
        elif "@" in text and not text.startswith("/") and " " not in text.rsplit("@", 1)[1]:
            word = text.rsplit("@", 1)[1]
            workspace = self.shell.workspace
            folders = False
        else:
            if cmd == "/agent" and space:
                for name in list_agents(self.shell.env):
                    if name.startswith(word):
                        yield Completion(name, start_position=-len(word))
            yield from super().get_completions(document, complete_event)
            return
        parent, _, prefix = word.rpartition("/")
        try:
            folder = workspace.resolve(parent) if parent else workspace.root
            for p in sorted(folder.iterdir(), key=lambda p: p.name.lower()):
                if (
                    p.name.startswith(".")
                    or not p.name.lower().startswith(prefix.lower())
                    or p.is_symlink()
                ):
                    continue
                directory = p.is_dir()
                if folders and not directory:
                    continue
                yield Completion(
                    p.name + ("/" if directory and not folders else ""),
                    start_position=-len(prefix),
                    display_meta="folder" if directory else "file",
                )
        except (OSError, PathNotAllowedError):
            return
