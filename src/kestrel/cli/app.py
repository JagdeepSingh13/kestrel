"""Typer application: the `kestrel` command."""

import asyncio
import os
import shutil
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Annotated, Literal

import httpx
import typer
from rich.markup import escape
from typer._click import Context
from typer.core import TyperGroup

from kestrel.__about__ import __app_name__, __version__
from kestrel.agents.loader import AgentError, load_agent
from kestrel.cli import agent_run
from kestrel.cli.agent_run import start_run
from kestrel.cli.ui.frontend import CliFrontend
from kestrel.cli.ui.output import console, describe_usage, err_console, print_reports, stream_answer
from kestrel.cli.ui.trace import (
    print_run_list,
    show_run,
)
from kestrel.core.config import (
    ConfigError,
    KestrelConfig,
    ProviderConfig,
    default_data_dir,
    load_config,
)
from kestrel.core.events import runs_dir
from kestrel.core.types import Event, Message, ModelResponse, ProviderError, Role, StopReason
from kestrel.ladder import RungSpec, ladder_home, parse_rung
from kestrel.providers.discovery import Status, discover
from kestrel.providers.openai_compat import open_provider
from kestrel.safety.paths import PathNotAllowedError, Workspace
from kestrel.team import run_team
from kestrel.tools.mcp import McpHub


class KestrelGroup(TyperGroup):
    """Keep both the short --resume and the original --resume ID syntax."""

    def parse_args(self, ctx: Context, args: list[str]) -> list[str]:
        if args == ["--resume"] or (
            args and args[0] in ("chat", "code") and args[-1] == "--resume"
        ):
            args = [*args, "last"]
        return super().parse_args(ctx, args)


app = typer.Typer(
    cls=KestrelGroup,
    name=__app_name__,
)

ResumeOption = Annotated[
    str | None,
    typer.Option("--resume", help="Continue the last project session or supply its ID."),
]
ModelOption = Annotated[
    str | None,
    typer.Option("--model", "-m", help="Model name. Default: default_model in config."),
]
ProviderOption = Annotated[
    str | None,
    typer.Option("--provider", "-p", help="Provider name. Default: default_provider."),
]


def _version_callback(value: bool) -> None:
    """Print the version and exit when `--version` is passed."""
    if value:
        console.print(f"{__app_name__} {__version__}")
        raise typer.Exit()


@app.callback(invoke_without_command=True)
def main(
    ctx: typer.Context,
    version: Annotated[
        bool,
        typer.Option(
            "--version",
            "-V",
            help="Show the version and exit.",
            callback=_version_callback,
            is_eager=True,
        ),
    ] = False,
    resume: ResumeOption = None,
) -> None:
    """Kestrel: local-first agent harness for small local models.

    Run kestrel in a project. Use kestrel code for coding or kestrel --resume to continue.
    """
    if ctx.invoked_subcommand is not None:
        return
    if sys.stdin.isatty() and sys.stdout.isatty():
        _start_shell(model=None, provider=None, resume=resume)
    else:
        console.print(ctx.get_help())


@app.command()
def chat(
    model: ModelOption = None, provider: ProviderOption = None, resume: ResumeOption = None
) -> None:
    """Open the interactive shell: talk to a model, use /commands."""
    _start_shell(model=model, provider=provider, resume=resume)


@app.command()
def code(
    model: ModelOption = None, provider: ProviderOption = None, resume: ResumeOption = None
) -> None:
    """Start the coding agent in the current directory."""
    _start_shell(model=model, provider=provider, resume=resume, coder=True)


@app.command()
def doctor() -> None:
    """Find running local backends and the models they serve."""
    config = _load_config_or_exit()
    reports = asyncio.run(discover(config.providers, env=os.environ))
    print_reports(reports, console)
    if not any(r.status is Status.up for r in reports):
        if shutil.which("ollama"):
            hint = "Ollama is installed but not running: open the Ollama app or run `ollama serve`."
        else:
            hint = "Install one, e.g. `brew install ollama`, then `ollama pull qwen3:8b`."
        console.print(f"No backend is running. {hint}")
        raise typer.Exit(1)


@app.command()
def ask(
    prompt: Annotated[str, typer.Argument(help="What to ask the model.")],
    model: ModelOption = None,
    provider: ProviderOption = None,
    show_thinking: Annotated[
        bool, typer.Option("--show-thinking", help="Print the model's reasoning, dimmed.")
    ] = False,
    think: Annotated[
        bool, typer.Option("--think", help="Let the model think first (slower).")
    ] = False,
) -> None:
    """Send one message to a model and stream the answer. No agent, no tools."""
    provider_name, provider_config, model_name = _resolve_or_exit(provider, model)
    messages = [Message(role=Role.user, content=prompt)]
    try:
        response = asyncio.run(
            _ask(
                provider_name,
                provider_config,
                messages,
                model_name,
                show_thinking,
                None if think else False,
            )
        )
    except ProviderError as exc:
        err_console.print(f"[red]Error:[/red] {escape(str(exc))}")
        err_console.print("Run `kestrel doctor` to check backends and models.")
        raise typer.Exit(1) from None
    except KeyboardInterrupt:
        err_console.print("[dim]Stopped.[/dim]")
        raise typer.Exit(130) from None
    if response.usage is not None:
        err_console.print(f"[dim]{describe_usage(response.usage)}[/dim]")


async def _ask(
    name: str,
    config: ProviderConfig,
    messages: Sequence[Message],
    model: str,
    show_thinking: bool,
    think: bool | None,
) -> ModelResponse:
    async with open_provider(name, config) as provider:
        return await stream_answer(
            provider, messages, model=model, show_thinking=show_thinking, think=think
        )


@app.command()
def team(task: str, model: ModelOption = None, provider: ProviderOption = None) -> None:
    """Run a local explorer, coder and reviewer in the current directory."""
    name, _, chosen = _resolve_or_exit(provider, model)
    views = {role: CliFrontend() for role in ("explorer", "coder", "reviewer")}
    active = ""

    def display(role: str, event: Event) -> None:
        nonlocal active
        if role != active:
            active = role
            suffix = "" if role == "coder" else " (read-only)"
            err_console.print(role.title() + suffix, style="bold")
        views[role].on_event(event)

    try:
        result = asyncio.run(
            run_team(
                task,
                workspace=Path.cwd(),
                model=chosen,
                provider=name,
                confirm=views["coder"].confirm,
                on_event=display,
                open_provider=open_provider,
            )
        )
    except (ValueError, OSError, PathNotAllowedError, ProviderError, RuntimeError) as exc:
        err_console.print(escape(str(exc)))
        raise typer.Exit(2) from None
    finally:
        for view in views.values():
            view.stop()
    err_console.print(f"Team total {result.tokens:,} tokens · advisory review only")
    if result.reviewer is None:
        err_console.print("Coder stopped early. Review skipped.")
        raise typer.Exit(1)
    if not result.inspected or result.reviewer.stopped_reason != StopReason.final:
        err_console.print("Review incomplete. No finished review with a successful file read.")
        raise typer.Exit(1)


@app.command()
def run(
    task: Annotated[str, typer.Argument(help="What the agent should do.")],
    model: ModelOption = None,
    provider: ProviderOption = None,
    agent: Annotated[str | None, typer.Option(help="Agent name or .yaml path.")] = None,
    trust_agent: Annotated[
        bool, typer.Option("--trust-agent", help="Allow the agent file to loosen permissions.")
    ] = False,
    show_thinking: Annotated[
        bool, typer.Option("--show-thinking", help="Print the model's reasoning, dimmed.")
    ] = False,
    think: Annotated[
        bool, typer.Option("--think", help="Let the model think first (slower).")
    ] = False,
) -> None:
    """Run an agent on a task, with its tools, inside the workspace folder."""
    config = _load_config_or_exit()
    try:
        chosen = load_agent(agent or config.default_agent, os.environ, trusted=trust_agent)
    except AgentError as exc:
        err_console.print(f"[red]{escape(str(exc))}[/red]")
        raise typer.Exit(2) from None
    provider_name, provider_config, model_name = _resolve_or_exit(
        provider or chosen.provider, model or (chosen.model[0] if chosen.model else None)
    )
    workspace = _workspace_or_exit(config)
    hub = (
        McpHub(
            config.mcp_servers,
            workspace=workspace.root,
            env=os.environ,
            log_dir=default_data_dir(os.environ) / "mcp",
        )
        if chosen.mcp
        else None
    )
    try:
        result = start_run(
            task,
            agent=chosen,
            workspace=workspace,
            provider_name=provider_name,
            provider_config=provider_config,
            open_provider=open_provider,
            model=model_name,
            env=os.environ,
            uppers=_agent_rungs(chosen.model, model_name, config, provider_name),
            mcp_hub=hub,
            show_thinking=show_thinking,
            think=None if think else False,
        )
    finally:
        if hub is not None:
            hub.close()
    if result is None:
        raise typer.Exit(130)
    if result.stopped_reason is not StopReason.final:
        raise typer.Exit(1)


@app.command()
def trace(
    run: Annotated[str, typer.Argument(help="Run id, a unique prefix, or 'last'.")] = "last",
    full: Annotated[bool, typer.Option("--full", help="Show full text, not previews.")] = False,
    compare: Annotated[
        str | None, typer.Option("--compare", help="Compare with another run ID.")
    ] = None,
    as_json: Annotated[bool, typer.Option("--json", help="Print a JSON summary.")] = False,
    prompt: Annotated[
        int | None, typer.Option("--prompt", min=1, help="Show a step's input.")
    ] = None,
    list_runs: Annotated[bool, typer.Option("--list", help="List recent runs.")] = False,
) -> None:
    """Show what happened in a recorded run."""
    directory = runs_dir(os.environ)
    if sum((list_runs, full, prompt is not None, as_json or compare is not None)) > 1:
        raise typer.BadParameter("Choose --list, --full, --prompt or --compare/--json.")
    if list_runs:
        print_run_list(directory, console)
        return
    if not show_run(directory, run, full=full, prompt=prompt, compare=compare, as_json=as_json):
        raise typer.Exit(2)


def _start_shell(
    model: str | None, provider: str | None, resume: str | None = None, *, coder: bool = False
) -> None:
    from kestrel.cli.project import PREFERRED_MODEL, local_models, project_env, project_workspace
    from kestrel.cli.shell import Session, Shell
    from kestrel.cli.ui.prompt import input_history
    from kestrel.cli.ui.tui import Tui

    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        err_console.print("Open an interactive terminal or use kestrel run.")
        raise typer.Exit(2)
    config = _load_config_or_exit()
    previous = console.no_color, err_console.no_color
    console.no_color = err_console.no_color = False
    try:
        workspace = project_workspace(config)
        env = project_env(workspace.root, os.environ)
        agent = load_agent("coder" if coder else config.default_agent, env)
        provider_name, _ = _pick_provider_or_exit(config, provider or agent.provider)
        first_model = agent.model[0] if agent.model else None
        session = Session(
            provider=provider_name, model=model or first_model or config.default_model, agent=agent
        )
        shell = Shell(config, session, open_provider=open_provider, env=env, workspace=workspace)
        if resume:
            shell.handle(f"/resume {resume}")
            if coder:
                session.agent = agent
                session.team = False
            if model:
                session.model = model
            if provider:
                session.provider = provider
        active = session.agent.provider or session.provider
        with local_models(active, config.provider(active), session.model) as names:
            shell.model_names = names
            if names and not session.model:
                session.model = PREFERRED_MODEL if PREFERRED_MODEL in names else names[0]
            Tui(shell, input_history(env)).run()
    except (
        AgentError,
        ConfigError,
        PathNotAllowedError,
        OSError,
        httpx.HTTPError,
        RuntimeError,
        ValueError,
    ) as exc:
        err_console.print(f"[red]{escape(str(exc))}[/red]")
        raise typer.Exit(2) from None
    finally:
        console.no_color, err_console.no_color = previous


def _resolve_or_exit(provider: str | None, model: str | None) -> tuple[str, ProviderConfig, str]:
    """Provider name, its config, and the model, from options or config defaults."""
    config = _load_config_or_exit()
    provider_name, provider_config = _pick_provider_or_exit(config, provider)
    model_name = model or config.default_model
    if model_name is None:
        err_console.print(
            "[red]No model given.[/red] Pass --model, or set default_model in config.toml. "
            "Run `kestrel doctor` to see which models are available."
        )
        raise typer.Exit(2)
    if provider_config.is_remote:
        err_console.print(
            f"[bold yellow]REMOTE[/bold yellow] {escape(provider_config.base_url)}: "
            "your prompt leaves this machine."
        )
    return provider_name, provider_config, model_name


def _workspace_or_exit(config: KestrelConfig) -> Workspace:
    try:
        return agent_run.default_workspace(config)
    except (PathNotAllowedError, OSError) as exc:
        err_console.print(f"[red]Workspace:[/red] {escape(str(exc))}")
        raise typer.Exit(2) from None


def _load_config_or_exit() -> KestrelConfig:
    try:
        return load_config()
    except ConfigError as exc:
        err_console.print(f"[red]Config error:[/red] {escape(str(exc))}")
        raise typer.Exit(2) from None


def _pick_provider_or_exit(config: KestrelConfig, name: str | None) -> tuple[str, ProviderConfig]:
    chosen = name or config.default_provider
    try:
        return chosen, config.provider(chosen)
    except ConfigError as exc:
        err_console.print(f"[red]Config error:[/red] {escape(str(exc))}")
        raise typer.Exit(2) from None


def _agent_rungs(
    models: list[str], first: str, config: KestrelConfig, provider: str
) -> list[RungSpec]:
    """The agent file's ladder above the model the run starts on."""
    try:
        home = ladder_home(config, provider if not config.provider(provider).is_remote else None)
        return [parse_rung(m, config, home) for m in models[1:] if m != first]
    except ValueError as exc:
        err_console.print(f"[red]Ladder:[/red] {escape(str(exc))}")
        raise typer.Exit(2) from None


@app.command("eval")
def eval_coding(
    model: str = typer.Option("qwen3:8b", "--model", "-m"),
    task: str | None = typer.Option(None, help="Run one task by ID."),
    variant: Literal["bash", "kestrel", "coder", "production", "team"] | None = typer.Option(
        None, "--variant", help="Run only one approach."
    ),
    suite: Literal["smoke", "repo", "extended", "handoff", "holdout"] = typer.Option(
        "repo", help="Choose smoke (5), repo (3), handoff (5), extended (15) or holdout (2)."
    ),
    across_models: bool = typer.Option(
        False, "--across-models", help="Allow different models with the same harness and tasks."
    ),
    require_edit: bool = typer.Option(
        False,
        "--require-edit",
        help="Experiment with the existing edit requirement on production trials.",
    ),
    reverse: bool = typer.Option(
        False, "--reverse", help="Start paired runs with the team instead of solo."
    ),
    shell_comparison: bool = typer.Option(False, "--shell-comparison", hidden=True),
    list_tasks: bool = typer.Option(False, "--list", help="List tasks without loading a model."),
    report_path: Annotated[
        Path | None, typer.Option("--report", help="Read a saved JSON report offline.")
    ] = None,
    compare: Annotated[
        Path | None, typer.Option(help="Compare with an earlier JSON report.")
    ] = None,
) -> None:
    """Compare local coding agents. Repository suites require Docker."""
    from kestrel.cli.project import local_models
    from kestrel_evals import reporting
    from kestrel_evals.runner import BACKEND, REPO_VARIANTS, Report, Trial, evaluate, selection

    def progress(row: Trial) -> None:
        typer.echo(reporting.detail(row))

    try:
        if across_models and not compare:
            raise ValueError("--across-models requires --compare.")
        if require_edit and (
            report_path or suite == "smoke" or variant not in (None, "production", "team")
        ):
            raise ValueError("--require-edit needs a live production trial.")
        if reverse and (variant or suite == "smoke" or report_path):
            raise ValueError("--reverse requires a paired repository run.")
        if shell_comparison and suite == "smoke":
            raise ValueError("Shell comparisons require repository tasks.")
        previous = Report.model_validate_json(compare.read_bytes()) if compare else None
        if report_path:
            report = Report.model_validate_json(report_path.read_bytes())
            path = report_path
            for row in report.trials:
                progress(row)
        else:
            tasks = selection(suite, task)
            if list_tasks:
                for item in tasks:
                    typer.echo(f"{item.id:12} {item.prompt.strip()}")
                return
            with local_models("ollama", BACKEND, model) as names:
                if model not in names or "cloud" in model.lower():
                    raise RuntimeError("Choose an installed local model from ollama list.")
                report, path = asyncio.run(
                    evaluate(
                        model,
                        progress,
                        task,
                        suite=suite,
                        require_edit=require_edit,
                        variants=(variant,)
                        if variant
                        else REPO_VARIANTS[::-1]
                        if reverse
                        else None,
                    )
                )
        for line in reporting.summary(report):
            typer.echo(line)
        typer.echo(f"Report: {path}")
        if previous:
            for line in reporting.compare(report, previous, across_models=across_models):
                typer.echo(line)
    except (RuntimeError, ValueError, OSError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc
