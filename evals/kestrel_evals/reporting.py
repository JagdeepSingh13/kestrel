"""Offline diagnostics. Only score paired, completed attempts."""

from .reports import Report, Trial


def variant_label(variant: str) -> str:
    return {
        "production": "Solo coder",
        "team": "Team",
        "bash": "Plain Bash",
        "kestrel": "Kestrel+tools",
        "coder": "Kestrel+Bash",
    }.get(variant, variant)


def detail(row: Trial) -> str:
    """Display facts from the trace separately from the independent grade."""
    notes = [f"grade {row.verdict}"]
    if row.diagnosis and row.diagnosis != row.verdict:
        notes.append(row.diagnosis)
    if row.diagnosis == "no change" and not row.tool_calls:
        notes.append("no tool calls")
    if row.variant == "team":
        for role in ("explorer", "reviewer"):
            state = row.role_stops.get(role, "skipped")
            if role == "reviewer" and state == "final" and not row.review_inspected:
                state = "no file read"
            notes.append(f"{role} {state}")
        if "handoff_rows" in row.model_fields_set:
            notes.append(f"checklist rows {row.handoff_rows}")
        if row.review_outcome:
            notes.append(row.review_outcome.splitlines()[0])
    if row.stop and row.stop != "final":
        notes.append(row.stop)
    if row.checks and row.variant not in ("bash", "hybrid", "coder"):
        notes.append(f"public checks {row.checks}")
    for label, n in (
        ("approvals", row.approvals),
        ("patch calls", row.patch_calls),
        ("skipped commands", row.skipped_commands),
        ("reused reads", row.reused_reads),
        ("edit warnings", row.destructive_edits),
        ("unchanged", row.unchanged),
        ("tool errors", row.tool_errors),
        ("nudges", row.nudges),
        ("repairs", row.repairs),
    ):
        if n:
            notes.append(f"{label} {n}")
    return (
        f"{row.task:12} {variant_label(row.variant):14} {' · '.join(notes)}"
        f" · {row.seconds:.1f}s · {row.trace or '-'}"
    )


def completed(report: Report, variant: str) -> dict[str, Trial]:
    return {
        r.task: r
        for r in report.trials
        if r.variant == variant
        and r.verdict not in ("cancelled", "pending", "infrastructure error")
    }


def delta(label: str, new: dict[str, Trial], old: dict[str, Trial]) -> str:
    paired = sorted(new.keys() & old.keys())
    if not paired:
        return f"{label}: no completed pairs"
    gained = [t for t in paired if new[t].verdict == "passed" and old[t].verdict != "passed"]
    lost = [t for t in paired if old[t].verdict == "passed" and new[t].verdict != "passed"]
    seconds = sum(new[t].seconds - old[t].seconds for t in paired)
    return (
        f"{label}: {len(gained)} gained, {len(lost)} lost · {len(paired)} paired "
        f"· {seconds:+.1f}s"
        + (f" · gained {', '.join(gained)}" if gained else "")
        + (f" · lost {', '.join(lost)}" if lost else "")
    )


def summary(report: Report) -> list[str]:
    """Aggregate cost including failed attempts and identify gains by name."""
    lines: list[str] = []
    if report.require_edit:
        lines.append("Production experiment · edit required")
    if report.tasks and any(
        set(completed(report, v)) != set(report.tasks) for v in report.variants
    ):
        lines.append("Incomplete report. Only completed attempts count.")
    for variant in report.variants:
        rows = list(completed(report, variant).values())
        if not rows:
            continue
        solved = sum(r.verdict == "passed" for r in rows)
        seconds = sum(r.seconds for r in rows)
        regressions = sum(r.verdict == "regression" for r in rows)
        lines.append(
            f"{variant_label(variant)}: {solved}/{len(rows)} passed in {seconds:.1f}s "
            f"· {seconds / len(rows):.1f}s/task · {regressions} regressions"
        )
        if variant in ("production", "team"):
            edited = [r for r in rows if r.changed is True]
            if all(r.changed is not None for r in rows):
                checked = sum(r.checks in ("passed", "failed") for r in edited)
                lines.append(
                    f"  Changed {len(edited)}/{len(rows)} · final checks {checked}/{len(edited)}"
                )
            if variant == "team":
                reviewed = sum(
                    r.review_inspected and r.role_stops.get("reviewer") == "final" for r in rows
                )
                lines.append(f"  Completed reviews with a file read {reviewed}/{len(rows)}")
        if report.tasks and variant not in ("raw", "bash", "hybrid", "coder"):
            failed = [r for r in rows if r.failed_checks]
            recovered = sum(r.verdict == "passed" for r in failed)
            gaps = sum(r.checks == "passed" and r.verdict != "passed" for r in rows)
            if failed:
                lines.append(f"  Solved after failed checks {recovered}/{len(failed)}")
            if gaps:
                lines.append(f"  Passing checks with failed grade {gaps}")
    if "team" in report.variants and "production" in report.variants:
        lines.append(
            delta("Team vs solo", completed(report, "team"), completed(report, "production"))
        )
    if "production" in report.variants and "kestrel" in report.variants:
        lines.append(
            delta(
                "Production vs Kestrel+tools",
                completed(report, "production"),
                completed(report, "kestrel"),
            )
        )
    if "coder" in report.variants and "bash" in report.variants:
        lines.append(
            delta(
                "Kestrel+Bash vs Plain Bash", completed(report, "coder"), completed(report, "bash")
            )
        )
    for other in ("basic", "raw", "bash", "hybrid", "coder"):
        if other in report.variants and "kestrel" in report.variants:
            lines.append(
                delta(
                    f"Kestrel+tools vs {variant_label(other)}",
                    completed(report, "kestrel"),
                    completed(report, other),
                )
            )
    return lines


def compare(new: Report, old: Report, *, across_models: bool = False) -> list[str]:
    """Change either the model or the harness while holding other settings fixed."""

    def settings(r: Report) -> tuple[object, ...]:
        return (
            r.suite,
            r.suite_hash,
            r.profile.backend if across_models else r.profile.key,
            r.profile.window,
            r.limits,
            r.temperature,
            r.thinking,
            r.image,
            r.shell_image,
            r.source_hash if across_models else r.profile.digest,
            r.require_edit if across_models else None,
        )

    if not new.suite_hash or settings(new) != settings(old):
        raise ValueError("Comparison needs matching suite, model, image and settings.")
    if across_models and (not new.source_hash or new.tasks != old.tasks):
        raise ValueError("Model comparisons require matching tasks and harness source.")
    label = f"{new.profile.model} vs {old.profile.model}" if across_models else "vs previous"
    lines = [
        delta(f"{variant_label(v)} {label}", completed(new, v), completed(old, v))
        for v in new.variants
        if v in old.variants
    ]
    if not lines:
        raise ValueError("No shared variants.")
    return lines
