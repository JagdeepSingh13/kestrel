"""Recover at most one tool call. Permissions and full validation stay with the runner."""

import json
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass, field

from kestrel.core.types import JSONObject, JSONValue, Message, ToolCall, ToolSpec

_FENCE = re.compile(r"```(?:json)?[ \t]*\n?(.*?)\n?[ \t]*```", re.I | re.S)
_TAG = re.compile(r"<tool_call>\s*(.*?)\s*</tool_call>", re.S)
_QUOTED = re.compile(r"""("(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')""", re.S)
_WORDS = {"True": "true", "False": "false", "None": "null"}
_TYPES = {
    "boolean": (bool,),
    "integer": (int,),
    "number": (int, float),
    "string": (str,),
    "array": (list,),
    "object": (dict,),
}
MAX_REPAIR_CHARS = 100_000


@dataclass(frozen=True)
class Fix:
    kind: str
    call: str
    before: JSONValue = None
    after: JSONValue = None


@dataclass(frozen=True)
class Repaired:
    calls: list[ToolCall] = field(default_factory=list[ToolCall])
    fixes: list[Fix] = field(default_factory=list[Fix])
    problem: str | None = None
    broken: ToolCall | None = None
    dropped: int = 0
    content: str | None = None


def repair(
    message: Message, specs: Sequence[ToolSpec], *, step: int = 0, truncated: bool = False
) -> Repaired:
    """Prefer native calls and run only the first, even when it needs a retry."""
    fixes: list[Fix] = []
    content = message.content
    if message.tool_calls:
        call = message.tool_calls[0]
    else:
        found = None if truncated else _text_call(content or "", specs, fixes, step)
        if not found:
            return Repaired()
        call, content = found
    dropped = max(0, len(message.tool_calls) - 1)
    checked = None
    problem = None
    spec = _resolve(call.name, specs, typo=True)
    if truncated:
        problem = f"ERROR: your call to {call.name} was cut off. Send it again, shorter."
    elif not spec:
        names = ", ".join(s.name for s in specs) or "none"
        problem = f"ERROR: unknown tool {call.name!r}. Available tools: {names}."
    else:
        if call.name != spec.name:
            fixes.append(Fix("tool_name", call.name, call.name, spec.name))
        try:
            args = _validate(call, spec, fixes)
            checked = ToolCall(id=call.id, name=spec.name, arguments=args)
        except ValueError as exc:
            props = spec.parameters.get("properties")
            keys = ", ".join(props) if isinstance(props, dict) else "an object"
            problem = (
                f"ERROR: your call to {spec.name} could not be used: {exc}. "
                f"{spec.name} expects: {keys}. Retry with valid arguments."
            )
    if dropped:
        fixes.append(Fix("one_call", call.name, [c.name for c in message.tool_calls], call.name))
    return Repaired(
        calls=[checked] if checked else [],
        fixes=fixes,
        problem=problem,
        broken=call if problem else None,
        dropped=dropped,
        content=content,
    )


def _decode(raw: str) -> tuple[JSONValue, bool]:
    """Recover small read-only requests without evaluating Python literals."""
    try:
        return json.loads(raw), False
    except json.JSONDecodeError:
        pass
    if len(raw) > MAX_REPAIR_CHARS:
        raise ValueError("arguments too long to repair")
    text = raw.strip()
    if fence := _FENCE.fullmatch(text):
        text = fence[1].strip()
    parts = _QUOTED.split(text)
    for i, part in enumerate(parts):
        if i % 2 == 0:
            part = re.sub(r",\s*(?=[}\]])", "", part)
            parts[i] = re.sub(r"\b(True|False|None)\b", lambda m: _WORDS[m[0]], part)
        elif part.startswith("'"):
            # Accept simple single-quoted strings without interpreting Python escapes.
            if "\\" in part:
                raise ValueError("ambiguous escapes in single-quoted text")
            parts[i] = json.dumps(part[1:-1])
    text = "".join(parts)
    try:
        return json.loads(text), True
    except json.JSONDecodeError:
        if text.startswith("{") and text.endswith('"'):
            return json.loads(text + "}"), True
        raise


def _normalize(name: str) -> str:
    return name.strip().removeprefix("functions.").lower().replace("-", "_").replace(" ", "_")


def _resolve(name: str, specs: Sequence[ToolSpec], *, typo: bool) -> ToolSpec | None:
    plain = _normalize(name)
    for spec in specs:
        if spec.name == name:
            return spec
    matches = [s for s in specs if s.name.lower() == plain]
    if not matches and typo and 4 <= len(plain) <= 64:
        matches = [
            s
            for s in specs
            if len(s.name) == len(plain)
            and sum(a != b for a, b in zip(plain, s.name.lower(), strict=False)) == 1
        ]
    if len(matches) != 1:
        return None
    spec = matches[0]
    if spec.side_effects and spec.name.lower() != plain:
        return None
    return spec


def _text_call(
    text: str, specs: Sequence[ToolSpec], fixes: list[Fix], step: int
) -> tuple[ToolCall, str | None] | None:
    if not specs or len(text) > MAX_REPAIR_CHARS or "{" not in text:
        return None
    matches = [*_TAG.finditer(text), *_FENCE.finditer(text)]
    if len(matches) > 1:
        return None
    block, prose = text.strip(), ""
    if matches:
        match = matches[0]
        block = match[1]
        prose = (text[: match.start()] + text[match.end() :]).strip()
    if len(prose) > 200:
        return None
    try:
        value, fixed = _decode(block)
    except (ValueError, RecursionError):
        return None
    if not isinstance(value, dict):
        return None
    name = value.get("name", value.get("tool"))
    args = value.get("arguments", value.get("parameters", {}))
    if not isinstance(name, str):
        return None
    spec = _resolve(name, specs, typo=False)
    if not spec or spec.side_effects:
        return None
    fixes.append(Fix("call_from_text", name, block))
    if fixed:
        fixes.append(Fix("json_syntax", name, block, json.dumps(value)))
    return ToolCall(
        id=f"call_text_{step}", name=name, arguments_text=json.dumps(args)
    ), prose or None


def _arguments(call: ToolCall, spec: ToolSpec, fixes: list[Fix]) -> JSONObject:
    value: JSONValue = call.arguments
    raw = call.arguments_text
    if not value and raw and raw.strip():
        try:
            if spec.side_effects:
                value, fixed = json.loads(raw), False
            else:
                value, fixed = _decode(raw)
            if fixed:
                fixes.append(Fix("json_syntax", call.name, raw, json.dumps(value)))
            if isinstance(value, str):
                inner = json.loads(value)
                fixes.append(Fix("arguments_string", call.name, value, inner))
                value = inner
        except (ValueError, RecursionError) as exc:
            raise ValueError("arguments are not valid JSON") from exc
    elif call.arguments_error:
        raise ValueError(call.arguments_error)
    if not isinstance(value, dict):
        raise ValueError("arguments are not an object")
    props = spec.parameters.get("properties")
    if (
        set(value) == {"arguments"}
        and isinstance(value["arguments"], dict)
        and isinstance(props, dict)
        and "arguments" not in props
    ):
        fixes.append(Fix("unwrap_arguments", call.name, value, value["arguments"]))
        return value["arguments"]
    return value


def _coerce(value: JSONValue, kind: JSONValue) -> JSONValue:
    """Only convert unambiguous scalar values. The registry checks the full schema."""
    if isinstance(value, str):
        text = value.strip()
        if kind == "boolean" and text.lower() in ("true", "false"):
            return text.lower() == "true"
        if kind == "integer" and re.fullmatch(r"-?\d+", text):
            return int(text)
        if kind == "number" and re.fullmatch(r"-?\d+(\.\d+)?([eE][-+]?\d+)?", text):
            value = float(text)
    if kind == "integer" and isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError
    if isinstance(kind, str) and kind in _TYPES and type(value) not in _TYPES[kind]:
        raise ValueError
    return value


def _unescape(text: str) -> str:
    if (
        "\n" in text
        or text.count("\\n") < 2
        or len(text) > MAX_REPAIR_CHARS
        or re.search(r"\b[A-Za-z]:\\", text)
    ):
        return text
    parts = _QUOTED.split(text)
    if sum(p.count("\\n") for p in parts[::2]) < 2:
        return text
    parts[::2] = [p.replace("\\r\\n", "\n").replace("\\n", "\n") for p in parts[::2]]
    return "".join(parts)


def _validate(call: ToolCall, spec: ToolSpec, fixes: list[Fix]) -> JSONObject:
    args = _arguments(call, spec, fixes)
    result: JSONObject = {}
    props = spec.parameters.get("properties")
    required = spec.parameters.get("required")
    if isinstance(required, list):
        for key in required:
            if isinstance(key, str) and key not in args:
                raise ValueError(f"{key}: field required")
    for key, value in args.items():
        schema = props.get(key) if isinstance(props, dict) else None
        if schema is None and spec.parameters.get("additionalProperties") is False:
            if spec.side_effects or _normalize(call.name) != spec.name.lower():
                raise ValueError(f"unknown argument {key}, intended call is not clear")
            fixes.append(Fix("unknown_argument", call.name, key))
            continue
        kind = schema.get("type") if isinstance(schema, dict) else None
        try:
            updated = _coerce(value, kind)
        except ValueError as exc:
            raise ValueError(f"{key}: expected {kind}") from exc
        if type(updated) is not type(value):
            fixes.append(Fix("coerce", call.name, {key: value}, {key: updated}))
        if key in spec.text_args and isinstance(updated, str):
            clean = _unescape(updated)
            if clean != updated:
                fixes.append(Fix("unescape_text", call.name, updated, clean))
                updated = clean
        result[key] = updated
    return result
