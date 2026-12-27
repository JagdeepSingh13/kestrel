"""Small project fixtures and independent behavioral grading."""

import json
from importlib.resources import files
from pathlib import Path

import yaml
from pydantic import BaseModel, JsonValue, RootModel, ValidationError, model_validator

from . import sandbox


class Case(BaseModel):
    target: str
    args: list[JsonValue]
    expected: JsonValue
    probe: str | None = None

    @model_validator(mode="before")
    @classmethod
    def unpack(cls, values: list[JsonValue]) -> dict[str, JsonValue]:
        return dict(
            zip(["target", "args", "expected", "probe"][: len(values)], values, strict=True)
        )

    def example(self) -> str:
        return f"{self.target}({', '.join(map(repr, self.args))}) == {self.expected!r}"


class Repo(BaseModel):
    id: str
    prompt: str
    files: dict[str, str]
    public: list[Case]
    regression: list[Case]
    hidden: list[Case]
    holdout: bool = False

    @property
    def instruction(self) -> str:
        return (
            "Implement this issue in the current project (.).\n"
            + self.prompt.strip()
            + " Edit existing Python modules only. Use run_tests for public checks."
        )

    def workspace(self) -> dict[str, str]:
        """Materialize public examples only. Each test group starts fresh."""
        tests = ""
        for name, cases in (("existing", self.regression), ("issue", self.public)):
            modules = sorted({c.target.split(".")[0] for c in cases})
            tests += f"def test_{name}():\n"
            tests += "".join(f"    import {m}\n" for m in modules)
            tests += "".join(f"    assert {c.example()}\n" for c in cases) + "\n"
        return {
            **self.files,
            "test_project.py": tests,
            "README.md": "Use run_tests. Each group uses fresh imports.\n",
        }


def repositories() -> list[Repo]:
    """Load the three development and two reserved tasks."""
    data = files(__package__).joinpath("tasks", "repos.yaml").read_text("utf8")
    return [Repo.model_validate(item) for item in yaml.safe_load(data)]


class Observation(BaseModel):
    value: JsonValue = None
    error: str | None = None


class Results(RootModel[list[list[Observation]]]):
    pass


async def grade(task: Repo, root: Path, *, hidden: bool = False) -> str:
    """Keep expected values on the host and disclose only public diagnostics."""
    sources = snapshot(task, root)
    if isinstance(sources, str):
        return sources
    groups = [task.regression, task.public]
    if hidden:
        groups.append(task.hidden)
    calls = [[(c.target, c.args, c.probe) for c in cases] for cases in groups]
    output = await sandbox.run(json.dumps([sources, calls]))
    try:
        observed = Results.model_validate_json(output).root
    except ValidationError:
        return "execution failed"
    if list(map(len, observed)) != list(map(len, groups)):
        return "execution failed"
    for label, cases, results in zip(
        ("regression", "public failure", "hidden failure"), groups, observed, strict=False
    ):
        for case, result in zip(cases, results, strict=True):
            if (
                result.error
                or "value" not in result.model_fields_set
                or json.dumps(result.value, sort_keys=True)
                != json.dumps(case.expected, sort_keys=True)
            ):
                if hidden:
                    return label
                actual = result.error or repr(result.value)[:200]
                return f"{label}: expected {case.example()}, got {actual}"
    return "passed"


def snapshot(task: Repo, root: Path) -> dict[str, str] | str:
    """Reject unexpected files and edits to public tests."""
    original = task.workspace()
    if {p.name for p in root.iterdir()} != set(original):
        return "invalid workspace"
    sources: dict[str, str] = {}
    for name, content in original.items():
        path = root / name
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 16384:
            return "invalid workspace"
        text = path.read_text("utf8")
        if name in task.files:
            sources[name] = text
        elif text != content:
            return "modified tests or documentation"
    return sources
