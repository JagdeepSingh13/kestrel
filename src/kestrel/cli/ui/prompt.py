"""Shared terminal input and history controls."""

from collections.abc import Callable, Iterable, Mapping, Sequence

from prompt_toolkit.completion import CompleteEvent, Completer, Completion
from prompt_toolkit.document import Document
from prompt_toolkit.history import FileHistory, History
from prompt_toolkit.styles import Style

from kestrel.cli.commands.registry import COMMANDS, SUBCOMMANDS, command_names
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
        if " " in text:
            path, _, typed = text[1:].rpartition(" ")
            name, _, sub = path.partition(" ")
            cloud = self.in_cloud()
            if name not in command_names(cloud):
                return
            children = SUBCOMMANDS.get(name, {})
            command = children.get(sub) if sub else COMMANDS[name]
            if command is None or (cloud and command.local_only):
                return
            if not sub:
                for key, item in children.items():
                    if key.startswith(typed) and not (cloud and item.local_only):
                        yield Completion(key, start_position=-len(typed), display_meta=item.help)
            for option in command.options:
                if option.startswith(typed):
                    yield Completion(option, start_position=-len(typed))
            if path == "model":
                for model in self._model_names():
                    if model.startswith(typed):
                        yield Completion(model, start_position=-len(typed))
            return
        for name in command_names(self.in_cloud()):
            command = COMMANDS[name]
            if name.startswith(text[1:]):
                yield Completion(f"/{name}", start_position=-len(text), display_meta=command.help)


type InputHistory = History
"""Lines typed in the shell, saved between sessions."""


def input_history(env: Mapping[str, str]) -> InputHistory:
    """The shell's input history file in the data dir."""
    data_dir = default_data_dir(env)
    data_dir.mkdir(parents=True, exist_ok=True)
    return FileHistory(str(data_dir / HISTORY_FILE))


class Suggestions(SlashCompleter):
    """Complete project paths and slash commands."""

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
        if cmd in ("/code", "/workspace") and space and not self.in_cloud():
            workspace = self.shell.top
            folders = True
        elif "@" in text and not text.startswith("/") and " " not in text.rsplit("@", 1)[1]:
            word = text.rsplit("@", 1)[1]
            workspace = self.shell.workspace
            folders = False
        else:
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
