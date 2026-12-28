"""CLI options for live trials and offline reports. Load the evaluator only on demand."""

import asyncio
from pathlib import Path
from typing import Annotated, Literal

import typer


def eval_coding(
    model: str = typer.Option("qwen3:8b", "--model", "-m"),
    task: str | None = typer.Option(None, help="Run one task by ID."),
    variant: Literal["kestrel", "production", "team"] | None = typer.Option(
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
    from kestrel_evals.reports import REPO_VARIANTS, Report, Trial
    from kestrel_evals.runner import BACKEND, evaluate, selection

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
