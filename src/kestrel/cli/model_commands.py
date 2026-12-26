"""Local and OpenRouter model selection, conversation switching and cloud setup."""

import httpx
from pydantic import SecretStr
from rich.markup import escape

from kestrel.agents.schema import AgentConfig
from kestrel.cli import credentials
from kestrel.cli.output import err_console
from kestrel.cli.shell import Session, Shell
from kestrel.core.config import ProviderConfig
from kestrel.core.types import ProviderError
from kestrel.providers.openrouter import (
    OPENROUTER_URL,
    RemoteModel,
    is_openrouter,
    openrouter_models,
)


def _return_local(shell: Shell) -> None:
    if shell.local_session is None:
        return
    shell.session = shell.local_session
    shell.local_session = None
    shell.chat_model = None
    shell.session.cloud = False
    shell.session.up = 0


def model(shell: Shell, arg: str) -> bool:
    """Pick a model without changing the conversation or the active mode."""
    home = shell.local_session or shell.session
    config = shell.config.provider(home.provider)
    if config.is_remote:
        if not arg and is_openrouter(config.base_url):
            return _openrouter_models(shell, config.base_url)
        if arg:
            shell.session.model = arg
            err_console.print(f"Model: {escape(arg)}")
            return True
    catalog: list[RemoteModel] | None = None
    if not arg or arg.startswith("search "):
        query = arg.removeprefix("search ").strip().casefold()
        arg, catalog = _model_menu(shell, home, query)
        if arg == "restore":
            _return_local(shell)
            err_console.print("Previous conversation restored.")
            return True
        if not arg:
            return True

    if arg == "openrouter:":
        err_console.print("Choose an OpenRouter model with /model.")
        return True
    if arg.startswith("openrouter:"):
        try:
            _configure(shell, "switch", arg.removeprefix("openrouter:"), catalog)
        except (RuntimeError, OSError, httpx.HTTPError, ValueError) as exc:
            err_console.print(
                escape(str(exc))
                if isinstance(exc, RuntimeError)
                else "Could not switch OpenRouter models.",
                style="red",
            )
        return True
    name = arg.removeprefix("local:")
    if not name:
        err_console.print("Choose a model with /model.")
        return True
    if shell.local_session:
        if not shell.shared_chat:
            # Continue this separate thread locally without merging into the parked chat.
            home.conversation = shell.session.conversation
            home.seen_files = shell.session.seen_files
            home.session_id = shell.session.session_id
            if shell.session.agent.name != "cloud-chat":
                home.agent = shell.session.agent
        _return_local(shell)
    home.model = name
    err_console.print(f"Local · {escape(name)}", style="bold cyan")
    home.up = 0
    shell.save_session()
    if shell.model_names and name not in shell.model_names:
        err_console.print(f"[yellow]{escape(name)} is not in the list from the backend.[/yellow]")
    return True


def _matches(model: RemoteModel, query: str) -> bool:
    if query == "free":
        return model.free
    if query == "paid":
        return not model.free
    return query in model.id.casefold()


def _model_menu(shell: Shell, home: Session, query: str) -> tuple[str, list[RemoteModel]]:
    """Return a selection and its catalog so switching needs no second lookup."""
    config = shell.config.provider(home.provider)

    async def local_names() -> list[str]:
        async with shell.open_provider(home.provider, config) as provider:
            return await provider.list_models()

    try:
        names = shell.run_async(local_names())
    except (ProviderError, httpx.HTTPError, OSError) as exc:
        err_console.print(f"[yellow]Model list unavailable: {escape(str(exc))}[/yellow]")
        names = []
    shell.model_names = list(names)
    if not shell.box or config.is_remote:
        for name in names:
            marker = "*" if name == home.model else " "
            err_console.print(f" {marker} {escape(name)}")
        if not names:
            err_console.print("The backend lists no models.")
        return "", []

    saved = credentials.preferred(shell.env)
    # Public catalogue only. Never open the keyring or send history to list models.
    try:
        catalog = shell.run_async(openrouter_models(OPENROUTER_URL))
    except (httpx.HTTPError, ValueError, OSError):
        catalog = []
        err_console.print("OpenRouter list unavailable. Local models are still selectable.")
    if home.model and home.model not in names:
        names.insert(0, home.model)
    names.sort(key=lambda n: n != home.model)
    catalog.sort(key=lambda m: (m.id != shell.session.model, m.id != saved, not m.free, m.id))
    shell.model_names = names + ["openrouter:" + m.id for m in catalog]
    local = [("local:" + n, f"Local · {n}") for n in names if query in n.casefold()]
    remote = [
        ("openrouter:" + m.id, f"Cloud · {m.id} · {m.estimate()}")
        for m in catalog
        if _matches(m, query)
    ]
    options = local[:3] + remote[:3] + local[3:] + remote[3:]
    if shell.local_session and not shell.shared_chat and not query:
        options.insert(0, ("restore", f"Return to previous chat · {home.model}"))
    if not options:
        err_console.print("No matches. Use /model to see all models.")
        return "", []
    active = ("openrouter:" if shell.chat_model else "local:") + (shell.session.model or "")
    arg = _choose_page(
        shell, "Switch model · same conversation · /model search NAME", options, active
    )
    return ("" if arg == active else arg), catalog


def _openrouter_models(shell: Shell, base_url: str) -> bool:
    """OpenRouter has hundreds of models: show the free ones that take tools."""
    try:
        models = shell.run_async(openrouter_models(base_url))
    except (httpx.HTTPError, ValueError) as exc:
        err_console.print(f"[red]Error:[/red] could not list OpenRouter models: {escape(str(exc))}")
        return True
    shell.model_names = [m.id for m in models]
    free = [m for m in models if m.free]
    err_console.print(
        f"{len(models)} OpenRouter models take tools; the {len(free)} free ones "
        "(20 requests a minute, 50 a day):"
    )
    for m in free:
        marker = "*" if m.id == shell.session.model else " "
        window = f"{m.window // 1024}K" if m.window else "?"
        err_console.print(f" {marker} {escape(m.id):<50} {window}")
    err_console.print("[dim]Any other id from openrouter.ai/models works too (paid).[/dim]")
    return True


def cloud(shell: Shell, arg: str) -> bool:
    """Manage OpenRouter credentials, preferences and escalation."""
    word, _, rest = arg.strip().partition(" ")
    try:
        if word == "off":
            shell.session.cloud = False
            err_console.print("Cloud escalation off.")
        elif word == "forget":
            if (
                shell.box
                and shell.run_async(
                    shell.box.choose(
                        "Remove the saved OpenRouter key and model?",
                        [("yes", "Remove"), ("", "Cancel")],
                    )
                )
                == "yes"
            ):
                credentials.vault("delete")
                credentials.preference(shell.env).unlink(missing_ok=True)
                shell.session.cloud = False
                shell.session.ladder = [
                    n for n in shell.session.ladder if not n.startswith("openrouter:")
                ]
                shell.config.providers["openrouter"] = ProviderConfig(
                    base_url=OPENROUTER_URL, api_key_env=credentials.KEY_ENV
                )
                err_console.print(
                    "Saved key and model removed. Environment variables are unchanged."
                )
        elif word == "key":
            _credential(shell, replace=True)
        elif word in ("setup", "on"):
            if word == "on" and _cloud_rung(shell) and not _cloud_rung_is_router(shell):
                shell.session.cloud = True
            else:
                _configure(shell, word, rest.strip())
        else:
            current = _cloud_rung(shell) or credentials.preferred(shell.env) or "none"
            state = "on" if shell.session.cloud or shell.session.agent.allow_cloud else "off"
            err_console.print(f"Cloud {state} · {escape(current)}")
            err_console.print(
                "/model to switch · /cloud setup · /cloud on|off · /cloud key · /cloud forget"
            )
    except (RuntimeError, OSError, httpx.HTTPError, ValueError) as exc:
        err_console.print(
            escape(str(exc))
            if isinstance(exc, RuntimeError)
            else "OpenRouter setup failed. Check connectivity and config permissions.",
            style="red",
        )
    return True


def _cloud_rung(shell: Shell) -> str | None:
    for name in shell.ladder_names():
        head = name.partition(":")[0]
        if head in shell.config.providers and shell.config.providers[head].is_remote:
            return name
    return None


def _cloud_rung_is_router(shell: Shell) -> bool:
    return (_cloud_rung(shell) or "").startswith("openrouter:")


def _credential(shell: Shell, *, replace: bool = False) -> str:
    if not replace:
        current = shell.config.providers.get("openrouter")
        key = current.api_key(shell.env) if current and current.base_url == OPENROUTER_URL else None
        key = key or shell.env.get(credentials.KEY_ENV) or credentials.vault("get")
        if key:
            return key
    if shell.box is None:
        raise RuntimeError("Run /cloud setup in an interactive terminal.")
    key = shell.run_async(shell.box.secret())
    if not key:
        raise RuntimeError("Cancelled. No credential saved.")
    shell.run_async(credentials.verify(key))
    credentials.vault("save", key)
    shell.config.providers["openrouter"] = _router(key)
    err_console.print("OpenRouter key verified and saved in the OS keyring.")
    return key


def _router(key: str) -> credentials.RouterConfig:
    return credentials.RouterConfig(base_url=OPENROUTER_URL, credential=SecretStr(key))


def _choose_page(
    shell: Shell, title: str, options: list[tuple[str, str]], active: str | None = None
) -> str:
    """Six models leave room for navigation and cancel on the nine numbered keys."""
    if not shell.box:
        return options[0][0]
    size = 6
    offset = 0
    while True:
        choices = options[offset : offset + size]
        if active is not None:
            choices = [(key, ("* " if key == active else "  ") + label) for key, label in choices]
        if offset + size < len(options):
            choices.append((">", "Next page"))
        if offset:
            choices.append(("<", "Previous page"))
        choices.append(("", "Cancel"))
        picked = shell.run_async(shell.box.choose(title, choices))
        if picked not in (">", "<"):
            return picked
        offset += size if picked == ">" else -size


def _select_remote(shell: Shell, models: list[RemoteModel], wanted: str) -> RemoteModel | None:
    """Resolve an exact model ID or offer the setup menu when none was specified."""
    available = {m.id: m for m in models if m.tools}
    if wanted:
        if wanted not in available:
            raise RuntimeError("Model unavailable. Choose another with /model.")
        return available[wanted]
    if not available:
        raise RuntimeError("No matching tool-capable models. Try /model.")
    ordered = sorted(available.values(), key=lambda m: (not m.free, -(m.window or 0), m.id))
    options = [(m.id, f"{m.id} · {m.estimate()}") for m in ordered]
    title = f"OpenRouter · {len(options)} matches · /model search NAME to filter"
    return available.get(_choose_page(shell, title, options))


def _configure(
    shell: Shell, mode: str, query: str, catalog: list[RemoteModel] | None = None
) -> None:
    saved = credentials.preferred(shell.env)
    existing = shell.config.providers.get("openrouter")
    if existing and existing.base_url != OPENROUTER_URL:
        raise RuntimeError(
            "The openrouter provider has a custom URL. Use a separate name for that provider."
        )
    key = _credential(shell)
    models = catalog if catalog is not None else shell.run_async(openrouter_models(OPENROUTER_URL))
    wanted = query or (saved if mode == "on" else "")
    chosen = _select_remote(shell, models, wanted)
    if chosen is None:
        err_console.print("Cancelled.")
        return
    consent = _confirm_chat(shell, chosen) if mode == "switch" else None
    if mode == "switch" and consent is None:
        return
    if mode == "setup" or not saved:
        credentials.remember(shell.env, chosen.id)
    shell.config.providers["openrouter"] = _router(key)
    if mode == "switch" and shell.chat_model:
        shell.chat_model = chosen
        shell.session.model = chosen.id
        err_console.print(f"CLOUD · {escape(chosen.id)} · conversation kept", style="bold magenta")
        return
    if consent is not None:
        agent, shared = consent
        shell.local_session = shell.session
        shell.chat_model = chosen
        shell.session = Session(
            provider="openrouter",
            model=chosen.id,
            agent=agent,
        )
        if shared:
            shell.session.conversation = shell.local_session.conversation
            shell.session.seen_files = shell.local_session.seen_files
            shell.session.session_id = shell.local_session.session_id
        scope = "same conversation" if shared else "separate chat"
        access_label = f"{agent.name} tools" if agent.tools or agent.mcp else "chat only"
        err_console.print(
            f"CLOUD · {scope} · {access_label} · /code · /chat · /model",
            style="bold magenta",
        )
    else:
        shell.session.ladder = [
            *(n for n in shell.session.ladder if not n.startswith("openrouter:")),
            f"openrouter:{chosen.id}",
        ]
        shell.session.cloud = True
        err_console.print(
            f"OpenRouter · {escape(chosen.id)} · {chosen.estimate()} · /up once · /model to switch"
        )


def _confirm_chat(shell: Shell, chosen: RemoteModel) -> tuple[AgentConfig, bool] | None:
    """Return the permitted agent and whether to share history, or None on cancel."""
    agent = shell.session.agent
    if not shell.box:
        raise RuntimeError("Use an interactive terminal to confirm cloud chat.")
    warning = (
        f"{chosen.id} · {chosen.estimate()}. Continue sends prior messages and tool "
        "results to OpenRouter. With tools, agent instructions and new results "
        "including files may be shared automatically. Local logs are kept."
    )
    options = [
        ("continue", f"Continue here · {agent.name} tools and permissions"),
        ("continue_plain", "Continue here · no tools"),
        ("tools", f"Separate chat · {agent.name} tools and permissions"),
        ("yes", "Separate chat · no tools"),
        ("", "Cancel"),
    ]
    if shell.chat_model:
        options = [
            ("continue", "Switch model · keep conversation and current tools"),
            ("", "Cancel"),
        ]
    access = shell.run_async(shell.box.choose(warning, options))
    if shell.chat_model and access != "continue":
        return None
    shared = access in ("continue", "continue_plain")
    if access in ("continue", "tools"):
        # Preserve the agent's permissions, including its remote MCP policy.
        # Only routing changes. Never inherit a local provider or model ladder.
        agent = agent.model_copy(deep=True, update={"provider": None, "model": []})
    elif access in ("yes", "continue_plain"):
        agent = AgentConfig(
            name="cloud-chat",
            system="You are a helpful chat assistant. You have no file or tool access.",
        )
    else:
        return None
    return agent, shared
