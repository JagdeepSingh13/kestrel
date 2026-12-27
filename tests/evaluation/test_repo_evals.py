"""Repository suite acceptance tests. Only the live tests start containers."""

import json
import os
from pathlib import Path

import pytest
from typer.testing import CliRunner

from kestrel.cli.app import app
from kestrel.providers.profiles import Profile
from kestrel_evals import reporting, runner, sandbox
from kestrel_evals.repositories import Repo, grade, repositories

DOCKER_CONFIG = os.environ.get("DOCKER_CONFIG", str(Path.home() / ".docker"))

FIXES = {
    "routing": {
        "teams.py": """QUEUES = {"sales":"leads","support":"helpdesk"}
def queue_for(tag):
    return QUEUES.get(tag.strip().lower(),"general")
"""
    },
    "archive": {
        "api.py": """from catalog import list_titles
def search(records, query, include_archived=False):
    return [t for t in list_titles(records,include_archived) if query.lower() in t.lower()]
""",
        "catalog.py": """def list_titles(records,include_archived=False):
    return [r['title'] for r in records if include_archived or not r.get('archived')]
""",
    },
    "cache": {
        "filters.py": """def combine(defaults, overrides):
    return {**defaults, **overrides}
"""
    },
    "slugs": {
        "shared.py": """def slug(text):
    return '-'.join(text.lower().split())
def site_name():
    return "News"
""",
        "authors.py": """from shared import slug
def url(name):
    return '/people/'+slug(name)
""",
        "articles.py": """import shared
def url(title):
    return '/posts/'+shared.slug(title)
""",
    },
    "retries": {
        "jobs.py": """from policy import delay
def next_job(status,attempt,base=2):
    wait=delay(status,attempt,base)
    return None if wait is None else {'wait':wait,'attempt':attempt+1}
""",
        "policy.py": """def delay(status,attempt,base):
    if (status==429 or 500<=status<600) and 0<=attempt<=3:
        return min(30,base*2**attempt)
""",
    },
}


def populate(repo: Repo, root: Path) -> None:
    for name, content in repo.workspace().items():
        (root / name).write_text(content, encoding="utf8")


def test_split_and_list():
    assert len(runner.selection("smoke", None)) == 5
    dev = {r.id for r in runner.selection("repo", None)}
    held = {r.id for r in runner.selection("holdout", None)}
    assert len(dev) == 3 and len(held) == 2 and dev | held == set(FIXES)
    with pytest.raises(RuntimeError):
        runner.selection("repo", "slugs")
    result = CliRunner().invoke(app, ["eval", "--suite", "repo", "--list"])
    assert result.exit_code == 0 and "routing" in result.output and "slugs" not in result.output


async def test_hidden_and_regression_isolation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    repo = repositories()[0]
    populate(repo, tmp_path)
    assert "marketing" in (tmp_path / "test_project.py").read_text()
    assert "Question" not in str(repo.workspace())
    payloads: list[str] = []

    async def fake(payload: str) -> str:
        payloads.append(payload)
        groups = [
            [{"value": c.expected} for c in cases] for cases in [repo.regression, repo.public]
        ]
        if len(payloads) == 2:
            groups.append([{"value": None}, {"value": None}])
        elif len(payloads) == 3:
            groups[0][0] = {"value": None}
        return json.dumps(groups)

    monkeypatch.setattr(sandbox, "run", fake)
    assert await grade(repo, tmp_path) == "passed"
    assert "Question" not in payloads[0]
    assert await grade(repo, tmp_path, hidden=True) == "hidden failure"
    assert "Question" in payloads[1]
    assert (await grade(repo, tmp_path)).startswith("regression")
    (tmp_path / "test_project.py").write_text("pass")
    assert await grade(repo, tmp_path, hidden=True) == "modified tests or documentation"
    assert len(payloads) == 3


def test_offline_comparison(tmp_path: Path):
    profile = Profile(model="fake", backend="local")
    new = runner.Report(
        profile=profile,
        variants=("kestrel",),
        suite_hash="v1",
        tasks=["routing", "cache"],
        suite="repo",
        trials=[
            runner.Trial(
                task="routing", variant="kestrel", verdict="passed", tokens=123, failed_checks=1
            ),
            runner.Trial(task="cache", variant="kestrel", verdict="cancelled"),
        ],
    )
    old = new.model_copy(deep=True)
    old.trials[0].verdict = "public failure"
    old.trials[1].verdict = "passed"
    old.trials[0].tokens = 404
    left, right = tmp_path / "new.json", tmp_path / "old.json"
    left.write_text(new.model_dump_json())
    right.write_text(old.model_dump_json())
    result = CliRunner().invoke(app, ["eval", "--report", str(left), "--compare", str(right)])
    assert result.exit_code == 0, result.output
    assert "Incomplete" in result.output and "1 gained, 0 lost" in result.output
    assert "-281 tokens" in result.output and "1/1" in result.output
    old.suite_hash = "changed"
    with pytest.raises(ValueError):
        reporting.compare(new, old)


@pytest.mark.live
@pytest.mark.parametrize("repo", repositories(), ids=lambda r: r.id)
async def test_docker_fixtures(repo: Repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("DOCKER_CONFIG", DOCKER_CONFIG)
    populate(repo, tmp_path)
    assert (await grade(repo, tmp_path)).startswith("public failure")
    assert await grade(repo, tmp_path, hidden=True) == "public failure"
    for name, code in FIXES[repo.id].items():
        (tmp_path / name).write_text(code)
    assert await grade(repo, tmp_path, hidden=True) == "passed"


async def test_bash_workspace_sync(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from kestrel.core.types import ToolCall
    from kestrel.safety.paths import Workspace
    from kestrel.tools.registry import ToolContext, ToolRegistry
    from kestrel_evals.shell_eval import shell_tool

    task = repositories()[0]
    tmp_path = tmp_path / "work"
    tmp_path.mkdir()
    populate(task, tmp_path)

    async def action(payload: str, *, worker_name: str, image: str) -> str:
        sources, command = json.loads(payload)
        assert command == "edit" and worker_name == "bash_worker.txt"
        sources["teams.py"] = "changed"
        return json.dumps([0, "", sources])

    monkeypatch.setattr(sandbox, "run", action)
    registry = ToolRegistry(
        [shell_tool(task, tmp_path)], ToolContext(workspace=Workspace.open(tmp_path), env={})
    )
    result = await registry.execute(ToolCall(id="1", name="bash", arguments={"command": "edit"}))
    assert not result.is_error and (tmp_path / "teams.py").read_text() == "changed"


def test_cross_model_requires_matching_source_and_tasks() -> None:
    a = runner.Report(
        profile=Profile(model="small", backend="local"),
        suite_hash="suite",
        source_hash="code",
        tasks=["routing"],
    )
    b = a.model_copy(update={"profile": Profile(model="large", backend="local")})
    with pytest.raises(ValueError):
        reporting.compare(a, b)
    assert "small vs large" in reporting.compare(a, b, across_models=True)[0]
    b.source_hash = "other"
    with pytest.raises(ValueError):
        reporting.compare(a, b, across_models=True)
    b.source_hash = "code"
    b.tasks = []
    with pytest.raises(ValueError):
        reporting.compare(a, b, across_models=True)


EXTRA_FIXES = {
    "paging": {"pages.py": "def page(items,index,n): return items[(index-1)*n:index*n]"},
    "unique": {"tags.py": "def unique(tags): return list(dict.fromkeys(tags))"},
    "defaults": {
        "config.py": "def option(data,key,default):\n"
        "    return default if data.get(key) is None else data[key]"
    },
    "intervals": {"timebox.py": "def overlap(a,b): return max(a[0],b[0]) < min(a[1],b[1])"},
    "csv": {"reader.py": "import csv\ndef fields(line): return next(csv.reader([line]))"},
    "chunks": {
        "batch.py": "def chunks(items,n):\n"
        "    return [items[i:i+n] for i in range(0,len(items),n)] if n>0 else []"
    },
    "ranking": {
        "board.py": "def rank(rows): return [k for k,v in sorted(rows,key=lambda r:(-r[1],r[0]))]"
    },
    "suffix": {"names.py": "def strip_suffix(name,suffix): return name.removesuffix(suffix)"},
    "duration": {"clockface.py": "def display(seconds): return '%d:%02d' % divmod(seconds,60)"},
    "tax": {
        "pricing.py": "def total(prices,tax_cents=0): return sum(prices)+tax_cents",
        "orders.py": "from pricing import total\ndef invoice(prices,tax_cents=0):\n"
        "    return {'due':total(prices,tax_cents)}",
    },
    "labels": {
        "labels.py": "def join_names(names,separator=', '): return separator.join(names)",
        "report.py": "from labels import join_names\ndef heading(names,separator=', '):\n"
        "    return 'Team: '+join_names(names,separator)",
    },
    "stock": {
        "inventory.py": "def available(items,minimum=1):\n"
        "    return [i for i in items if i[1]>=minimum]",
        "shop.py": "from inventory import available\ndef names(items,minimum=1):\n"
        "    return [i[0] for i in available(items,minimum)]",
    },
}


def test_extended_suite_keeps_holdout_separate():
    tasks = runner.selection("extended", None)
    assert len(tasks) == 15
    assert tasks[:3] == runner.selection("repo", None)
    assert {t.id for t in tasks[3:]} == set(EXTRA_FIXES)
    assert all(isinstance(t, Repo) and not t.holdout and t.hidden for t in tasks)


@pytest.mark.live
@pytest.mark.parametrize("task", runner.selection("extended", None)[3:], ids=lambda t: t.id)
async def test_extended_grader(task: Repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("DOCKER_CONFIG", DOCKER_CONFIG)
    populate(task, tmp_path)
    assert await grade(task, tmp_path, hidden=True) == "public failure"
    for name, code in EXTRA_FIXES[task.id].items():
        (tmp_path / name).write_text(code)
    assert await grade(task, tmp_path, hidden=True) == "passed"


@pytest.mark.live
async def test_real_patch_in_coder_container_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from kestrel.core.types import ToolCall
    from kestrel.safety.paths import Workspace
    from kestrel.tools.registry import ToolContext, ToolRegistry
    from kestrel_evals.shell_eval import shell_tool

    monkeypatch.setenv("DOCKER_CONFIG", DOCKER_CONFIG)
    task = repositories()[0]
    tmp_path = tmp_path / "work"
    tmp_path.mkdir()
    populate(task, tmp_path)
    cmd = """apply_patch teams.py 'QUEUES.get(tag,' 'QUEUES.get(tag.strip().lower(),'"""
    for enabled in (False, True):
        registry = ToolRegistry(
            [shell_tool(task, tmp_path, patches=enabled)],
            ToolContext(workspace=Workspace.open(tmp_path), env={}),
        )
        result = await registry.execute(ToolCall(id="1", name="bash", arguments={"command": cmd}))
        assert result.is_error != enabled
        if not enabled:
            assert (tmp_path / "teams.py").read_text() == task.files["teams.py"]
    assert await grade(task, tmp_path, hidden=True) == "passed"


def test_scorecard_matches_by_task_and_rejects_duplicate_or_incomplete_trials() -> None:
    from scripts.score_coder import scorecard

    report = runner.Report(
        profile=Profile(model="test", backend="local"),
        suite_hash="suite",
        source_hash="source",
        variants=("kestrel", "production"),
        tasks=["routing", "cache"],
        trials=[
            runner.Trial(task="routing", variant="kestrel", verdict="passed", trace="a"),
            runner.Trial(
                task="routing", variant="production", verdict="timeout", trace="b", tokens=9
            ),
            runner.Trial(
                task="cache", variant="production", verdict="passed", trace="c", tokens=11
            ),
            runner.Trial(task="cache", variant="kestrel", verdict="regression", trace="d"),
        ],
    )
    text = scorecard([report])
    assert "gained cache · lost routing" in text
    assert "production | 1/2 | 0 | 0 | 1 | 0.0s | 0.0s | 20 | 20 |" in text
    with pytest.raises(ValueError, match="repeated"):
        scorecard([report, report])
    report.trials[-1].verdict = "infrastructure error"
    with pytest.raises(ValueError, match="Incomplete"):
        scorecard([report])


@pytest.mark.live
async def test_production_container_public_check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from kestrel.core.types import ToolCall
    from kestrel.tools.registry import ToolContext, ToolRegistry
    from kestrel_evals.shell_eval import CHECK, ContainerWorkspace, ProductionRepo, shell_tool

    monkeypatch.setenv("DOCKER_CONFIG", DOCKER_CONFIG)
    task = ProductionRepo.model_validate(repositories()[0], from_attributes=True)
    workspace = ContainerWorkspace.open(tmp_path / "fixture")
    populate(task, workspace.root)
    registry = ToolRegistry(
        [shell_tool(task, workspace.root, production=True)],
        ToolContext(workspace=workspace, env={}),
    )
    check = ToolCall(id="1", name="run_shell", arguments={"command": CHECK})
    before = await registry.execute(check)
    assert before.is_error and "/work/test_project.py" in before.content
    assert "inbox.dispatch: expected" in before.content and "got {" in before.content
    assert "Question" not in before.content
    workspace.resolve("/work/teams.py").write_text(FIXES["routing"]["teams.py"])
    after = await registry.execute(check)
    assert not after.is_error and after.content == "exit code 0"
    assert await grade(task, workspace.root, hidden=True) == "passed"


def test_public_pass_and_hidden_failure_are_distinct() -> None:
    row = runner.Trial(
        variant="production", task="intervals", verdict="hidden failure", checks="passed"
    )
    detail = reporting.detail(row)
    assert "grade hidden failure" in detail
    assert "public checks passed" in detail


def test_diagnostics_reveal_only_public_examples() -> None:
    from kestrel_evals.shell_eval import ProductionRepo

    for task in runner.selection("extended", None):
        fixture = ProductionRepo.model_validate(task, from_attributes=True)
        before = fixture.workspace()
        assert before["test_project.py"].count("got {actual!r}") == len(fixture.public) + len(
            fixture.regression
        )
        assert fixture.model_copy(update={"hidden": []}).workspace() == before
