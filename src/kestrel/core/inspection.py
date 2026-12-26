"""Offline inspection of saved events. Never instantiate a provider or a tool."""

from collections import Counter
from pathlib import Path

from kestrel.core.events import load_value
from kestrel.core.types import Event, EventType, JSONObject, JSONValue


def overview(events: list[Event]) -> JSONObject:
    """Compact, machine-readable run record without prompt or response bodies."""
    first: dict[EventType, JSONObject] = {}
    counts = Counter(e.type for e in events)
    for event in events:
        first.setdefault(event.type, event.data)
    start = first.get(EventType.run_start, {})
    end = first.get(EventType.run_end, {})
    return {
        "run_id": events[0].run_id if events else None,
        "started_at": events[0].ts.isoformat() if events else None,
        "settings": {
            key: start[key]
            for key in (
                "kestrel_version",
                "agent",
                "base_model_digest",
                "provider",
                "model",
                "temperature",
                "think",
                "coding_last_turn",
                "window",
                "max_steps",
                "max_tokens_total",
                "max_wall_seconds",
                "max_tool_result_tokens",
                "tools",
                "permissions",
                "ladder",
            )
            if key in start
        },
        "models": [
            {
                "step": e.step,
                "provider": e.data.get("provider"),
                "model": e.data.get("model_id", e.data.get("model")),
            }
            for e in events
            if e.type == EventType.model_request
        ],
        "stopped_reason": end.get("stopped_reason", "incomplete"),
        **({"checks": end["checks"]} if "checks" in end else {}),
        "steps": end.get("steps", counts[EventType.model_request]),
        "tool_calls": counts[EventType.tool_call],
        "failed_tools": sum(
            1 for e in events if e.type == EventType.tool_result and e.data.get("is_error")
        ),
        "repairs": counts[EventType.repair],
        "trims": counts[EventType.context_trim],
        "escalations": counts[EventType.step_up],
        "prompt_tokens": end.get("prompt_tokens"),
        "completion_tokens": end.get("completion_tokens"),
        "wall_seconds": end.get("wall_seconds"),
    }


# Compare decisions and observations, ignoring timing, token counts and generated call IDs.
_FIELDS = {
    EventType.run_start: ("task", "tool_specs"),
    EventType.model_request: ("provider", "model_id", "model", "messages"),
    EventType.model_response: ("content", "tool_calls", "finish_reason"),
    EventType.tool_call: ("name", "arguments"),
    EventType.permission: ("name", "allowed", "reason"),
    EventType.tool_result: ("name", "is_error", "content"),
    EventType.error: ("kind", "message"),
    EventType.run_end: ("stopped_reason",),
}


def _value(path: Path, event: Event, key: str) -> JSONValue:
    value = load_value(path, event.data.get(key))
    if key in {"messages", "tool_calls"} and isinstance(value, list):
        return [_normalize(item, key == "messages") for item in value]
    return value


def _normalize(item: JSONValue, message: bool) -> JSONValue:
    if not isinstance(item, dict):
        return item
    data = item.copy()
    data.pop("tool_call_id" if message else "id", None)
    calls = data.get("tool_calls")
    if message and isinstance(calls, list):
        data["tool_calls"] = [_normalize(call, False) for call in calls]
    return data


def first_difference(left: Path, a: list[Event], right: Path, b: list[Event]) -> str:
    """Locate the first changed input, reply or action without printing its contents."""
    before = [e for e in a if e.type in _FIELDS]
    after = [e for e in b if e.type in _FIELDS]
    for x, y in zip(before, after, strict=False):
        if (x.step, x.type) != (y.step, y.type):
            return f"Step {x.step} {x.type} vs step {y.step} {y.type}"
        for key in _FIELDS[x.type]:
            try:
                changed = _value(left, x, key) != _value(right, y, key)
            except (OSError, ValueError):
                return f"Cannot compare step {x.step} {x.type}.{key} (missing or damaged data)"
            if changed:
                return f"Step {x.step} {x.type}.{key}"
    if len(before) != len(after):
        extra = (before if len(before) > len(after) else after)[min(len(before), len(after))]
        return f"Only one run reached step {extra.step} {extra.type}"
    return "No difference in compared events"
