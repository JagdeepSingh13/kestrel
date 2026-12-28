"""Parse bounded explorer notes and check reviewer citations against observed reads."""

import json
import re

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from kestrel.core.context import wrap_untrusted
from kestrel.core.types import Event, EventType, RunResult, StopReason


def checklist(answer: str) -> list[str]:
    """Accept complete fields only. Ignore arbitrary prose and never cut a row in half."""
    rows: list[str] = []
    for line in answer.splitlines():
        name, _, value = line.strip(" -*").partition(":")
        key = name.strip("* ").lower()
        parts = [p.strip(" *`") for p in value.split("|")]
        if len(parts) != {"target": 3, "test": 2, "edge": 2}.get(key) or not all(parts):
            continue
        row = f"[ ] {key.title()} · " + " | ".join(parts)
        if len(row) <= 300 and row not in rows and len("\n".join([*rows, row])) <= 1200:
            rows.append(row)
    return rows


def brief(task: str, explorer: RunResult | None) -> str:
    if not explorer or explorer.stopped_reason != StopReason.final:
        return task
    rows = checklist(explorer.answer or "")
    if not rows:
        return task
    return (
        task + "\n\nVerify each project hint against the request. Inspect every named function. "
        "Check uncovered edge cases after editing. Preserve read-only requests.\n"
        + wrap_untrusted("explorer", "\n".join(rows))
    )


class Finding(BaseModel):
    model_config = ConfigDict(
        extra="forbid", str_strip_whitespace=True, str_min_length=1, str_max_length=300, strict=True
    )
    file: str
    line: int = Field(gt=0)
    source: str
    input: str
    expected: str
    actual: str

    @field_validator("expected", "actual", mode="before")
    @classmethod
    def normalize_result(cls, value: object) -> str:
        """Small models often use native JSON values even with a string example."""
        if isinstance(value, str):
            return value
        return json.dumps(value, allow_nan=False, ensure_ascii=False)


def _value(text: str) -> object:
    try:
        return json.loads(text)
    except ValueError:
        return text


class ReviewEvidence:
    """Only a successful read can support a citation. No model text is executed."""

    def __init__(self) -> None:
        self.lines: dict[tuple[str, int], str] = {}

    def record(self, event: Event) -> None:
        data = event.data
        if (
            event.type != EventType.tool_result
            or data.get("name") != "read_file"
            or data.get("is_error")
        ):
            return
        header, _, body = str(data.get("content", "")).partition("\n")
        path = header.rpartition(": ")[0]
        for line in body.splitlines():
            if match := re.fullmatch(r"\s*(\d{1,9})\| (.*)", line):
                self.lines[path, int(match[1])] = match[2].strip()

    def validate(self, answer: str) -> str:
        rejected = "Review inconclusive. No supported counterexample."
        text = answer.strip().removeprefix("```json").removesuffix("```").strip()
        if text == "NO_FINDING" and self.lines:
            return "No counterexample reported. Coverage remains unverified."
        try:
            finding = Finding.model_validate_json(text)
        except ValidationError:
            return rejected
        if (
            self.lines.get((finding.file, finding.line)) != finding.source
            or _value(finding.expected) == _value(finding.actual)
            or any(
                v.casefold()
                in {
                    "unknown",
                    "n/a",
                    "...",
                    "?",
                    "result inferred from the code",
                    "required result",
                    "concrete function call",
                }
                for v in (finding.input, finding.expected, finding.actual)
            )
            or any(not v.isprintable() for v in (finding.input, finding.expected, finding.actual))
        ):
            return rejected
        return (
            f"Possible defect · {finding.file}:{finding.line} · {finding.source}\n"
            f"Input {finding.input}\nExpected {finding.expected}\n"
            f"Inferred {finding.actual} (not executed)"
        )
