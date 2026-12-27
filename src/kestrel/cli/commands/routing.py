"""Provider settings, model capabilities and one-turn escalation commands."""

from rich.markup import escape

from kestrel.cli import agent_run
from kestrel.cli.commands import credentials, models
from kestrel.cli.shell import RETRY_MARK, Shell
from kestrel.cli.ui.output import describe_profile, err_console
from kestrel.providers.profiles import THINK_STYLES, ProfileCache, backend_kind, cache_path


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
            "No next model configured. Use /model cloud setup or select a model with /model."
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
        models.cloud(shell, "on")
        return shell.session.cloud
    return True


def up(shell: Shell, arg: str) -> bool:
    """Start the next message one rung higher."""
    if arg:
        err_console.print("Use /model up for the next message.")
        return True
    if not _prepare_up(shell):
        return True
    if not shell.ladder_names():
        err_console.print(
            "No next model configured. Use /model cloud setup or select a model with /model."
        )
        return True
    shell.session.up = 1
    err_console.print("Your next message starts one rung up.")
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
        err_console.print(
            "Usage: /model think on|off (let the model think) or /model think show|hide."
        )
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
        err_console.print("Usage: /model info, or /model info probe to ask the backend again.")
        return True
    for line in describe_profile(known, shell.session.agent.context.window):
        err_console.print(line, highlight=False)
    return True
