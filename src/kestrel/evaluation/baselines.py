"""One-shot source replacement and a plain native tool loop with redacted logs."""

import os
import re
import time
from contextlib import closing
from pathlib import Path

from kestrel.__about__ import __version__
from kestrel.core.context import estimate_tokens
from kestrel.core.events import EventBus, JsonlWriter, runs_dir
from kestrel.core.types import EventType, Message, Provider, Role
from kestrel.safety.redact import Redactor
from kestrel.tools.registry import ToolRegistry

from .grading import Task
from .repositories import Repo
from .shell_eval import CHECK


async def baseline(
    task: Task | Repo,
    root: Path,
    provider: Provider,
    model: str,
    registry: ToolRegistry | None,
    steps: int,
    run_id: str,
    *,
    variant: str = "basic",
) -> tuple[int, str]:
    """Record the same prompt and response events as a Kestrel trace."""
    bus = EventBus(run_id)
    start = time.monotonic()
    specs = registry.specs() if registry else []
    messages = [
        Message(role=Role.system, content="Solve the task using the available tools."),
        Message(role=Role.user, content=task.instruction),
    ]
    if variant in ("bash", "hybrid"):
        messages[-1] = Message(
            role=Role.user,
            content=task.instruction.replace(
                "Use run_tests for public checks.", f"Run public checks with {CHECK}."
            ),
        )
    if registry is None:
        assert isinstance(task, Task)
        prompt = (
            f"{task.instruction}\nReturn only the complete corrected Python file.\n{task.source}"
        )
        messages = [Message(role=Role.user, content=prompt)]
        steps = 1
    log = runs_dir(os.environ) / f"{run_id}.jsonl"
    with closing(JsonlWriter(log, Redactor(os.environ).json)) as writer:
        bus.subscribe(writer)
        bus.emit(
            EventType.run_start,
            0,
            {
                "agent": variant if registry else "raw",
                "task": task.instruction,
                "kestrel_version": __version__,
                "model": model,
                "provider": provider.name,
                "temperature": 0,
                "think": False,
                "max_steps": steps,
                "tools": [s.name for s in specs],
                "tool_specs": [s.model_dump(mode="json") for s in specs],
            },
        )
        reason = "error"
        calls = step = inputs = outputs = 0
        try:
            for step in range(1, steps + 1):
                bus.emit(
                    EventType.model_request,
                    step,
                    {
                        "model": model,
                        "provider": provider.name,
                        "message_count": len(messages),
                        "est_tokens": estimate_tokens(messages),
                        "messages": [
                            m.model_dump(mode="json", exclude_none=True) for m in messages
                        ],
                    },
                )
                reply = await provider.chat(
                    messages, specs or None, model=model, temperature=0, think=False
                )
                msg = reply.message
                if reply.usage:
                    inputs += reply.usage.prompt_tokens or 0
                    outputs += reply.usage.completion_tokens or 0
                bus.emit(
                    EventType.model_response,
                    step,
                    {
                        **msg.model_dump(mode="json"),
                        "raw_text": reply.raw_text,
                        "finish_reason": reply.finish_reason,
                        "model": model,
                        "provider": provider.name,
                        "usage": reply.usage.model_dump() if reply.usage else None,
                    },
                )
                messages.append(msg)
                if registry is None:
                    code = (msg.content or "").strip()
                    fence = re.search(r"```(?:python|py)?\s*\n(.*?)```", code, re.S)
                    (root / "solution.py").write_text(fence[1] if fence else code, encoding="utf8")
                    reason = "final"
                    break
                if not msg.tool_calls:
                    reason = "final"
                    break
                for call in msg.tool_calls:
                    calls += 1
                    bus.emit(EventType.tool_call, step, call.model_dump(mode="json"))
                    result = registry.precheck(call) or await registry.execute(call)
                    bus.emit(
                        EventType.tool_result,
                        step,
                        {
                            "id": call.id,
                            "name": call.name,
                            "content": result.content,
                            "is_error": result.is_error,
                            **({"unchanged": True} if result.unchanged else {}),
                        },
                    )
                    messages.append(
                        Message(
                            role=Role.tool,
                            tool_call_id=call.id,
                            name=call.name,
                            content=result.content,
                        )
                    )
            else:
                reason = "max_steps"
        finally:
            bus.emit(
                EventType.run_end,
                step,
                {
                    "stopped_reason": reason,
                    "steps": step,
                    "tool_calls": calls,
                    "prompt_tokens": inputs,
                    "completion_tokens": outputs,
                    "wall_seconds": round(time.monotonic() - start, 3),
                },
            )
    return step, reason
