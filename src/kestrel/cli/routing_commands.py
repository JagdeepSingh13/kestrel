"""Provider settings, model capabilities and one-turn escalation commands."""

from rich.markup import escape

from kestrel.cli import agent_run, credentials, model_commands
from kestrel.cli.output import describe_profile, err_console
from kestrel.cli.shell import RETRY_MARK, Shell
from kestrel.core.config import ConfigError
from kestrel.ladder import ladder_home, looks_remote, parse_rung
from kestrel.providers.profiles import THINK_STYLES, ProfileCache, backend_kind, cache_path


def ladder(shell: Shell, arg: str) -> bool:
    """Show or change the sequence of models for escalation."""
    session = shell.session
    if arg == "off":
        session.ladder = []
        err_console.print("Ladder off: only the current model.")
        return True
    if arg:
        first, *rest = arg.split()
        try:
            home = ladder_home(shell.config, session.agent.provider)
            for name in [first, *rest]:
                parse_rung(name, shell.config, home)
        except (ConfigError, ValueError) as exc:
            err_console.print(f"[red]{escape(str(exc))}[/red]")
            return True
        for name in [first, *rest]:
            if (meant := looks_remote(name, shell.config)) is not None:
                err_console.print(
                    f"[red]{escape(name)} has no provider prefix, so it would run on "
                    f"{escape(home)}.[/red] For the cloud write {escape(meant)}"
                )
                return True
        session.model = first
        session.ladder = rest
    uppers = shell.ladder_names()
    home = ladder_home(shell.config, session.agent.provider)
    shown = (
        [_where(n, shell, home) for n in [session.model or "(no model)", *uppers]]
        if uppers
        else [session.model or "(no model)"]
    )
    err_console.print(f"Ladder: {escape(' then '.join(shown))}")
    if not uppers:
        err_console.print("[dim]Only one rung. Set more with /ladder MODEL MODEL ...[/dim]")
    else:
        err_console.print(
            "[dim]A stuck step goes one rung up, then back down after one good step "
            "(at most 2 step-ups per run). Cloud rungs need cloud on (/cloud on) and "
            "your yes for each step.[/dim]"
        )
    return True


def _where(name: str, shell: Shell, home: str) -> str:
    """`qwen3:8b (ollama)`: each rung with the backend it runs on."""
    try:
        spec = parse_rung(name, shell.config, home)
    except ValueError:
        return name
    return spec.label if spec.remote else f"{spec.model} ({spec.provider})"


def retry(shell: Shell, arg: str) -> bool:
    """Send your last message again, on the same model or (`up`) the next one up."""
    up = arg.strip() == "up"
    if arg.strip() not in ("", "up"):
        err_console.print("Use /retry (same model) or /retry up (the next model up).")
        return True
    if up and not _prepare_up(shell):
        return True
    if up and not shell.ladder_names():
        err_console.print(
            "No model above the current one. Add one with /cloud setup (OpenRouter) "
            "or /ladder MODEL MODEL."
        )
        return True
    history = shell.session.conversation.history
    before, seen_before = list(history), dict(shell.session.seen_files)
    turn = shell.take_back_last_turn()
    if turn is None:
        err_console.print("Nothing to retry yet.")
        return True
    task, answer = turn
    cut = len(history)
    said = " ".join(answer.split())[:600] or "(no answer)"
    text = (
        f"{task}{RETRY_MARK} because the user judged the previous answer wrong or not good "
        f'enough. That answer was: "{said}". Do not repeat it; check facts with tools.)'
    )
    shell.session.up = 1 if up else 0
    where = shell.ladder_names()[0] if up else (shell.session.model or "the same model")
    err_console.print(f"[dim]Retrying on {escape(where)}: {escape(task[:80])}[/dim]")
    shell.send(text)
    shell.session.up = 0
    if len(history) <= cut:  # the retry did not run or was not kept: keep the old turn
        history[:] = before
        shell.session.seen_files.clear()
        shell.session.seen_files.update(seen_before)
        err_console.print("[dim]The retry did not finish; your earlier turn is kept.[/dim]")
        shell.save_session()
    return True


def _prepare_up(shell: Shell) -> bool:
    """Use the saved model on explicit requests, never on an ordinary local turn."""
    names = shell.ladder_names()
    if (
        (not names or names[0].startswith("openrouter:"))
        and not shell.session.cloud
        and credentials.preferred(shell.env)
    ):
        model_commands.cloud(shell, "on")
        return shell.session.cloud
    return True


def up(shell: Shell, arg: str) -> bool:
    """Start the next message one rung higher."""
    if not _prepare_up(shell):
        return True
    if not shell.ladder_names():
        err_console.print("No rung above the current model. Set one with /ladder.")
        return True
    shell.session.up = 1
    err_console.print("Your next message starts one rung up.")
    return True


def provider(shell: Shell, arg: str) -> bool:
    """List backends or change the active backend."""
    if not arg:
        for name, config in shell.config.providers.items():
            marker = "*" if name == shell.session.provider else " "
            err_console.print(f" {marker} {escape(name):<10} {escape(config.base_url)}")
        return True
    try:
        config = shell.config.provider(arg)
    except ConfigError as exc:
        err_console.print(f"[red]{escape(str(exc))}[/red]")
        return True
    shell.session.provider = arg
    shell.model_names = []
    err_console.print(f"Provider: {escape(arg)} ({escape(config.base_url)})")
    if config.is_remote:
        err_console.print("[bold yellow]REMOTE[/bold yellow]: your messages leave this machine.")
    err_console.print("[dim]Model names differ between backends; /model lists this one's.[/dim]")
    return True


def think(shell: Shell, arg: str) -> bool:
    """Control reasoning and its display."""
    session = shell.session
    word = arg.lower()
    if word in ("on", "off"):
        session.think = word == "on"
    elif word in ("show", "hide"):
        session.show_thinking = word == "show"
    elif word:
        err_console.print("Usage: /think on|off (let the model think) or /think show|hide.")
        return True
    thinking = "on" if session.think else "off (faster)"
    shown = "shown" if session.show_thinking else "hidden"
    err_console.print(f"Thinking: {thinking}; display: {shown}")
    config = shell.config.provider(session.provider)
    if not session.think and THINK_STYLES[backend_kind(session.provider, config.base_url)] == (
        "none"
    ):
        err_console.print(
            "[dim]This backend has no known way to switch thinking off; "
            "the model may still think.[/dim]"
        )
    return True


def profile(shell: Shell, arg: str) -> bool:
    """Inspect or refresh the capabilities of the current model."""
    model = shell.session.model
    if model is None:
        err_console.print("No model chosen. /model NAME picks one.")
        return True
    name = shell.session.provider
    config = shell.config.provider(name)
    if config.is_remote:
        err_console.print(
            f"{escape(name)} is a remote backend: Kestrel does not ask it about models."
        )
        return True
    cache = ProfileCache(cache_path(shell.env))
    known = cache.get(config.base_url, model)
    if arg == "probe" or known is None:
        known = shell.run_async(agent_run.probe_profile(name, config.base_url, model, known))
        cache.save(known)
    elif arg:
        err_console.print("Usage: /profile, or /profile probe to ask the backend again.")
        return True
    for line in describe_profile(known, shell.session.agent.context.window):
        err_console.print(line, highlight=False)
    return True
