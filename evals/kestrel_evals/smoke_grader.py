"""Interpret only bounded integer arithmetic. Never import or run candidate Python."""

import ast
import operator
from collections.abc import Callable
from importlib.resources import files
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field

type Cases = list[tuple[list[int], int]]


class Task(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    prompt: str
    source: str
    public: Cases = Field(min_length=1)
    hidden: Cases = Field(min_length=1)

    @property
    def instruction(self) -> str:
        return (
            f"Fix solution.py. {self.prompt} Keep the function signature. "
            "Use only integer literals, local assignments, if/else, return, conditional "
            "expressions, "
            "+ - * // %, comparisons, min, max and abs. No imports or other files. "
            f"Public examples (arguments, expected): {self.public}"
        )


def smoke() -> list[Task]:
    """Load the packaged fixtures without consulting the working directory."""
    return [
        Task.model_validate(row)
        for row in yaml.safe_load(
            files(__package__).joinpath("tasks", "smoke.yaml").read_text("utf8")
        )
    ]


OPS: dict[type[ast.AST], Callable[[int, int], int]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.FloorDiv: lambda a, b: a // b,
    ast.Mod: operator.mod,
    ast.Lt: operator.lt,
    ast.Gt: operator.gt,
    ast.LtE: operator.le,
    ast.GtE: operator.ge,
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
}


def value(node: ast.expr, env: dict[str, int]) -> int:
    result = _expression(node, env)
    if result.bit_length() > 128:
        raise ValueError("integer too large")
    return result


def _expression(node: ast.expr, env: dict[str, int]) -> int:
    def get(n: ast.expr) -> int:
        return value(n, env)

    match node:
        case ast.Constant(value=int(n)):
            return n
        case ast.Name(id=name):
            return env[name]
        case ast.UnaryOp(op=ast.USub(), operand=x):
            return -get(x)
        case ast.BinOp(left=x, op=op, right=y):
            return OPS[type(op)](get(x), get(y))
        case ast.Compare(left=x, ops=ops, comparators=ys):
            a = get(x)
            for op, y in zip(ops, ys, strict=True):
                b = get(y)
                if not OPS[type(op)](a, b):
                    return False
                a = b
            return True
        case ast.IfExp(test=t, body=x, orelse=y):
            return get(x if get(t) else y)
        case ast.Call(func=ast.Name(id=name), args=args, keywords=[]) if name not in env:
            if name == "abs" and len(args) == 1:
                return abs(get(args[0]))
            if name in ("min", "max") and len(args) >= 2:
                return (min if name == "min" else max)(map(get, args))
        case _:
            pass
    raise ValueError("unsupported expression")


def block(body: list[ast.stmt], env: dict[str, int]) -> int | None:
    for statement in body:
        match statement:
            case ast.Assign(targets=[ast.Name(id=name)], value=x):
                env[name] = value(x, env)
            case ast.AugAssign(target=ast.Name(id=name) as target, op=op, value=x):
                env[name] = value(ast.BinOp(left=target, op=op, right=x), env)
            case ast.Return(value=ast.expr() as x):
                return value(x, env)
            case ast.If(test=t, body=yes, orelse=no):
                result = block(yes if value(t, env) else no, env)
                if result is not None:
                    return result
            case ast.Expr(value=ast.Constant(value=str())):
                pass
            case _:
                raise ValueError("unsupported statement")
    return None


def function(source: str) -> ast.FunctionDef:
    if len(source) > 4096:
        raise ValueError("oversized solution")
    tree = ast.parse(source)
    compile(tree, "solution.py", "exec")
    match tree.body:
        case [ast.FunctionDef(decorator_list=[], returns=None, type_params=[]) as fn]:
            return fn
        case _:
            raise ValueError("expected one function")


def check(task: Task, root: Path, *, hidden: bool = False) -> str:
    """Return a public diagnostic or a final verdict without hidden arguments."""
    path = root / "solution.py"
    if set(root.iterdir()) != {path} or not path.is_file() or path.stat().st_size > 4096:
        return "invalid workspace"
    try:
        fn = function(path.read_text("utf8"))
        original = function(task.source)
        if fn.name != original.name or ast.dump(fn.args) != ast.dump(original.args):
            return "signature changed"
        for args, expected in task.public + (task.hidden if hidden else []):
            env = dict(zip([a.arg for a in fn.args.args], args, strict=True))
            actual = block(fn.body, env)
            if type(actual) is not int or actual != expected:
                return (
                    "wrong answer"
                    if hidden
                    else f"{fn.name}{args}: expected {expected}, got {actual}"
                )
    except (SyntaxError, ValueError, ArithmeticError, KeyError, RecursionError):
        return "invalid or unsupported Python"
    return "passed"
