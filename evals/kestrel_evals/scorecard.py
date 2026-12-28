"""Print a Markdown scorecard for complete, matched production benchmark rounds."""

import argparse
import math
from pathlib import Path
from statistics import median

from kestrel_evals.reporting import compare, completed
from kestrel_evals.reports import Report, Trial


def scorecard(rounds: list[Report]) -> str:
    """Refuse to silently mix settings, duplicate trials or drop failures."""
    first = rounds[0]
    tasks = first.tasks
    variants = ("production", "team") if "team" in first.variants else ("kestrel", "production")
    labels = ("Solo", "Team") if "team" in first.variants else ("Structured", "Production")
    traces: set[str] = set()
    rows: dict[str, list[Trial]] = {v: [] for v in variants}
    for report in rounds:
        compare(report, first)
        if (
            report.require_edit
            or not first.source_hash
            or report.source_hash != first.source_hash
            or report.tools_by_variant != first.tools_by_variant
            or report.tasks != tasks
            or not tasks
            or len(set(tasks)) != len(tasks)
            or set(report.variants) != set(variants)
            or len(report.trials) != 2 * len(tasks)
        ):
            raise ValueError("Expected matching, complete paired rounds from one harness.")
        for variant in variants:
            results = completed(report, variant)
            if set(results) != set(tasks):
                raise ValueError(f"Incomplete {variant} round.")
            for task in tasks:
                trial = results[task]
                if not trial.trace or trial.trace in traces:
                    raise ValueError("Missing or repeated trace ID.")
                traces.add(trial.trace)
                rows[variant].append(trial)

    lines = [
        "| Agent | Passed | Regressions | No change | Timeouts | Median | p90 | Total |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for label, trials in zip(labels, rows.values(), strict=True):
        passed = sum(t.verdict == "passed" for t in trials)
        regressions = sum(t.verdict == "regression" for t in trials)
        unchanged = sum(t.diagnosis == "no change" for t in trials)
        timeouts = sum(t.verdict == "timeout" for t in trials)
        times = sorted(t.seconds for t in trials)
        p90 = times[math.ceil(0.9 * len(times)) - 1]
        lines.append(
            f"| {label} | {passed}/{len(trials)} | {regressions} | {unchanged} | "
            f"{timeouts} | {median(times):.1f}s | {p90:.1f}s | {sum(times):.1f}s |"
        )

    lines.extend(["", f"| Task | {labels[0]} | {labels[1]} |", "|---|---|---|"])
    for task in tasks:
        results = [
            " ".join("pass" if t.verdict == "passed" else "fail" for t in trials if t.task == task)
            for trials in rows.values()
        ]
        lines.append(f"| {task} | {results[0]} | {results[1]} |")
    lines.append("")
    for index, r in enumerate(rounds, start=1):
        baseline, production = (completed(r, v) for v in variants)
        wins: list[str] = []
        losses: list[str] = []
        for task in tasks:
            actual = production[task].verdict == "passed"
            if actual != (baseline[task].verdict == "passed"):
                (wins if actual else losses).append(task)
        lines.append(
            f"- Round {index} · {labels[0]} {sum(t.verdict == 'passed' for t in baseline.values())}"
            f"/{len(tasks)} · {labels[1]} {sum(t.verdict == 'passed' for t in production.values())}"
            f"/{len(tasks)} · gained {', '.join(wins) or 'none'}"
            f" · lost {', '.join(losses) or 'none'}"
        )
    for label, trials in zip(labels, rows.values(), strict=True):
        approvals = sum(t.approvals for t in trials)
        lines.append(f"- {label} · {approvals / len(trials):.2f} simulated approvals per attempt")
    return "\n".join(lines)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reports", type=Path, nargs="+")
    args = parser.parse_args()
    try:
        print(scorecard([Report.model_validate_json(p.read_bytes()) for p in args.reports]))
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
