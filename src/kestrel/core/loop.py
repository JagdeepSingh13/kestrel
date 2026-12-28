"""Ask the model for an action, execute it and feed the result back until the run ends."""

import asyncio
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from kestrel.core.context import NOTE_PREFIX, ContextManager, wrap_untrusted
from kestrel.core.events import EventBus
from kestrel.core.types import (
    BadBackendResponseError,
    EventType,
    JSONObject,
    Ladder,
    Message,
    ModelResponse,
    PermissionGate,
    Provider,
    ProviderError,
    Role,
    Rung,
    RunResult,
    StopReason,
    Toolbox,
    ToolCall,
    ToolResult,
    ToolSpec,
)
from kestrel.reliability.edits import FileEvidence, Risk
from kestrel.reliability.progress import (
    Progress,
    Snapshot,
    assertion_values,
    failure_context,
    failure_source,
)
from kestrel.reliability.repair import repair
from kestrel.reliability.watchdog import Signal, Watchdog, WatchLimits

HANDOFF_NOTE = (
    f"{NOTE_PREFIX} a smaller model ({{small}}) got stuck here: {{reason}} ({{detail}}). "
    "You are a bigger model taking over this step. Do not repeat what failed; take "
    "another approach.)"
)

DENIED_PREFIX = "ERROR: (not allowed) "
"""Start of the result for a call the permission gate refused."""
ONE_CALL_NOTE = "(Only this call ran: one tool per step. Call others again if still needed.)"

DEFAULT_SYSTEM_PROMPT = (
    "You are a helpful agent. Use the available tools when they help you complete the "
    "task. Call tools one step at a time and read their results. When you have the "
    "answer, reply with it directly and do not call any more tools."
)


@dataclass(frozen=True)
class Budgets:
    """Limits for one run. Hitting any of them ends the run with a clear reason."""

    max_steps: int = 15
    max_tokens_total: int | None = None
    """Prompt plus completion tokens over the whole run, as reported by the backend."""
    max_wall_seconds: float | None = None
    watch: WatchLimits = field(default_factory=WatchLimits)
    """Watchdog thresholds: repeats, steps without progress, errors in a row."""
    max_repairs: int = 2
    """Consecutive invalid calls allowed before escalation."""


@dataclass
class FixedLadder:
    rung: Rung

    def current(self) -> Rung:
        return self.rung

    async def step_up(self, reason: str, detail: str) -> Rung | None:
        return None

    def after_step(self, ok: bool) -> Rung | None:
        return None


@dataclass
class _Totals:
    steps: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    tool_calls: int = 0
    by_model: dict[str, list[int]] = field(default_factory=dict[str, list[int]])

    def record(self, model: str, response: ModelResponse) -> None:
        counts = self.by_model.setdefault(model, [0, 0, 0])
        counts[0] += 1
        if usage := response.usage:
            counts[1] += usage.prompt_tokens or 0
            counts[2] += usage.completion_tokens or 0
            self.prompt_tokens += usage.prompt_tokens or 0
            self.completion_tokens += usage.completion_tokens or 0


async def run_agent(
    task: str,
    *,
    provider: Provider | None = None,
    model: str | None = None,
    toolbox: Toolbox,
    bus: EventBus,
    context: ContextManager,
    budgets: Budgets | None = None,
    gate: PermissionGate | None = None,
    temperature: float = 0.2,
    clock: Callable[[], float] = time.monotonic,
    think: bool | None = None,
    ladder: Ladder | None = None,
    labels: JSONObject | None = None,
    progress: Progress | None = None,
    snapshot: Callable[[], Snapshot | None] | None = None,
    evidence: FileEvidence | None = None,
    finalize: Callable[[str], str] | None = None,
) -> RunResult:
    """Escalate stalled runs. Return backend errors and propagate cancellation."""
    if ladder is None:
        if provider is None or model is None:
            raise ValueError("run_agent needs a ladder, or a provider and a model")
        ladder = FixedLadder(Rung(provider, model))
    budgets = budgets or Budgets()
    specs = toolbox.specs()
    if progress is None:
        evidence = None
    started = clock()
    totals = _Totals()
    answer: str | None = None
    reason = StopReason.max_steps
    repairs_used = 0
    watchdog = Watchdog(budgets.watch)
    nudged = False
    last_denied = False
    last_failed = False

    def handle_reply(message: Message, step: int, at_limit: bool) -> StopReason | Signal | None:
        nonlocal nudged, answer
        text = message.content or ""
        gap = progress.completion(text) if progress and not last_denied else None
        nudge = None
        if gap and progress:
            kind, note = gap
            if at_limit or step == budgets.max_steps:
                return StopReason.budget if at_limit else StopReason.max_steps
            if not progress.needs_reminder(kind):
                return Signal("stuck", kind, note)
            nudge = kind, f"{NOTE_PREFIX} {note} If blocked, report the outstanding issue.)"
        elif specs and not nudged and not last_denied and step < budgets.max_steps:
            if not text.strip():
                nudge = "empty", f"{NOTE_PREFIX} continue the task with a tool call or an answer.)"
            elif last_failed:
                nudge = (
                    "after_failure",
                    (
                        f"{NOTE_PREFIX} the last tool failed. Try another approach if appropriate "
                        "or report the failure and any input you need.)"
                    ),
                )

        if nudge and at_limit:
            return StopReason.budget
        if finalize and not nudge:
            text = finalize(text)
            message = message.model_copy(update={"content": text})
        if text.strip():
            context.add(message.model_copy(update={"reasoning": None}))
        if nudge:
            nudged = True
            kind, note = nudge
            context.add(Message(role=Role.user, content=note))
            bus.emit(
                EventType.nudge,
                step,
                {"kind": kind, "said": text[-200:]},
            )
            return None
        answer = text
        bus.emit(EventType.final, step, {"answer": text})
        return StopReason.final

    async def handle_turn(
        response: ModelResponse, step: int, over_budget: bool
    ) -> StopReason | Signal | None:
        nonlocal last_failed, repairs_used
        message = response.message
        repaired = repair(message, specs, step=step, truncated=response.finish_reason == "length")
        for fix in repaired.fixes:
            bus.emit(EventType.repair, step, vars(fix))

        used = totals.prompt_tokens + totals.completion_tokens
        at_limit = budgets.max_tokens_total is not None and used >= budgets.max_tokens_total
        repairs_used = repairs_used + 1 if repaired.problem else 0
        if not repaired.calls and not repaired.broken:
            return handle_reply(message, step, at_limit)
        if at_limit:
            return StopReason.budget

        if repaired.calls:
            full = watchdog.after_prompt(
                over_budget=over_budget,
                prompt_tokens=response.usage.prompt_tokens if response.usage else None,
                window=context.window,
            )
            if full:
                return full

        call = repaired.broken or repaired.calls[0]
        totals.tool_calls += 1
        context.add(_stored(message, call, repaired.content))
        bus.emit(EventType.tool_call, step, _call_data(call))
        extra = f"\n{ONE_CALL_NOTE}" if repaired.dropped else ""
        if repaired.problem:
            error = ToolResult(call_id=call.id, content=repaired.problem, is_error=True)
            bus.emit(EventType.tool_result, step, _result_data(call, error, 0))
            context.add(_tool_message(call, error.content + extra))
            last_failed = False
            if repairs_used > budgets.max_repairs:
                return Signal("stuck", "repairs_exhausted", repaired.problem)
            return None

        return await handle_tool(call, step, extra)

    async def handle_tool(call: ToolCall, step: int, extra: str) -> Signal | None:
        nonlocal last_failed, last_denied
        before = await asyncio.to_thread(snapshot) if progress and snapshot else None
        hits = evidence.hits if evidence else 0
        guard = evidence.shell_guard(call, before) if evidence else ""
        result = await _run_tool(toolbox, call, bus, step, clock, gate, specs, evidence, guard)
        content = (
            result.content
            if result.is_error and not result.outside  # Kestrel's own message
            else wrap_untrusted(_source(call), result.content)
        )
        content += extra
        # Permission decisions are not model failures or reasons to escalate.
        last_denied = result.is_error and result.content.startswith(DENIED_PREFIX)
        check = False
        if progress and not last_denied:
            after = await asyncio.to_thread(snapshot) if snapshot and before is not None else None
            risks = (
                await asyncio.to_thread(evidence.observe, call, result, before, after)
                if evidence
                else []
            )
            check, feedback = _record_progress(
                progress,
                call,
                result,
                bus,
                step,
                changed=before != after if after is not None else None,
                reused=bool(evidence and evidence.hits > hits),
                risks=risks,
            )
            if check and result.is_error:
                if values := assertion_values(result.content):
                    content += "\n" + wrap_untrusted("assertion", values)
                if len(result.content) > 1000 and (focus := failure_context(result.content)):
                    content += "\n" + wrap_untrusted("failed check", focus)
                if source := failure_source(result.content, context.history):
                    content += "\n" + wrap_untrusted("previously seen source", source)
            content += feedback
        signal = None if last_denied else watchdog.after_tool(call, result, check=check)
        if signal and signal.level == "warn":
            bus.emit(
                EventType.loop_warning,
                step,
                {"signal": signal.signal, "detail": signal.detail},
            )
            content += f"\n{signal.note}"
            signal = None
        last_failed = result.is_error and not last_denied and not check
        context.add(_tool_message(call, content))
        if signal is None:
            before_model = ladder.current().name
            down = ladder.after_step(not result.is_error)
            if down:
                bus.emit(EventType.step_down, step, {"from": before_model, "to": down.name})
        return signal

    bus.emit(
        EventType.run_start,
        0,
        {
            "task": task,
            "model": ladder.current().name,
            "provider": ladder.current().provider.name,
            "tools": [s.name for s in specs],
            "tool_specs": [s.model_dump(mode="json") for s in specs],
            "max_steps": budgets.max_steps,
            "max_tokens_total": budgets.max_tokens_total,
            "max_wall_seconds": budgets.max_wall_seconds,
            "temperature": temperature,
            "think": think,
            "max_tool_result_tokens": context.max_tool_result_tokens,
            "window": context.window,
            **(labels or {}),
        },
    )
    context.add(Message(role=Role.user, content=task))
    try:
        for step in range(1, budgets.max_steps + 1):
            if (
                budgets.max_wall_seconds is not None
                and clock() - started > budgets.max_wall_seconds
            ):
                reason = StopReason.budget
                break
            totals.steps = step
            rung = ladder.current()
            if rung.window is not None:
                context.window = rung.window  # each model gets the conversation trimmed to fit
            response, over_budget = await _ask_model(
                rung,
                specs,
                context,
                bus,
                step,
                temperature,
                think if rung.think is None else rung.think,
            )
            totals.record(rung.name, response)
            outcome = await handle_turn(response, step, over_budget)
            if outcome is None:
                continue
            if isinstance(outcome, StopReason):
                reason = outcome
                break

            signal = outcome
            detail = {"reason": signal.signal, "detail": signal.detail}
            bus.emit(EventType.stuck, step, {"signal": signal.signal, "detail": signal.detail})
            bigger = await ladder.step_up(signal.signal, signal.detail)
            if bigger is None:
                reason = StopReason.loop
                break
            bus.emit(EventType.step_up, step, {"from": rung.name, "to": bigger.name, **detail})
            note = HANDOFF_NOTE.format(small=rung.name, **detail)
            context.add(Message(role=Role.user, content=note))
            repairs_used = 0
            watchdog = Watchdog(budgets.watch)
            if progress:
                progress.reminders.clear()

    except ProviderError as exc:
        bus.emit(EventType.error, totals.steps, {"kind": type(exc).__name__, "message": str(exc)})
        reason = StopReason.error
    except (asyncio.CancelledError, KeyboardInterrupt):
        _end(bus, totals, StopReason.cancelled, clock() - started)
        raise

    return _end(bus, totals, reason, clock() - started, answer, progress)


def _record_progress(
    progress: Progress,
    call: ToolCall,
    result: ToolResult,
    bus: EventBus,
    step: int,
    *,
    changed: bool | None,
    reused: bool,
    risks: list[Risk],
) -> tuple[bool, str]:
    """Record evidence once, keeping trusted advice separate from file excerpts."""
    hint = progress.observe(call, result, changed)
    check = progress.is_check(call)
    if risks:
        hint = "Possible destructive edit. Review and restore missing code before testing."
    bus.emit(
        EventType.progress,
        step,
        {
            "revision": progress.revision,
            "checks": progress.checks,
            "read_reused": reused,
            "destructive_edits": len(risks),
            "changed": changed,
            "check": check,
            "check_failed": check and result.is_error,
            "verified_revision": progress.verified,
            "hint": hint,
        },
    )
    detail = _warn_edits(bus, step, risks) if risks else ""
    return check, detail + (f"\n{NOTE_PREFIX} {hint})" if hint else "")


def _warn_edits(bus: EventBus, step: int, risks: list[Risk]) -> str:
    """Keep file names and removed code outside trusted instructions."""
    excerpts: list[str] = []
    for risk in risks[:3]:
        counts = (
            f"+{risk.added} -{risk.removed}" if risk.removed is not None else "removed or emptied"
        )
        detail = f"Possible destructive edit in {ascii(risk.path)[:120]} ({counts})"
        bus.emit(
            EventType.loop_warning,
            step,
            {
                "signal": "destructive_edit",
                "detail": detail,
                "added": risk.added,
                "removed": risk.removed,
            },
        )
        excerpts.append(wrap_untrusted("removed lines", f"{risk.path[:180]}\n{risk.excerpt}"))
    return "\n" + "\n".join(excerpts)


async def _ask_model(
    rung: Rung,
    specs: list[ToolSpec],
    context: ContextManager,
    bus: EventBus,
    step: int,
    temperature: float,
    think: bool | None,
) -> tuple[ModelResponse, bool]:
    """Build the prompt, stream the reply (live pieces as `model_delta`), log the result.
    Also says whether the prompt was still over budget after trimming."""
    prompt = context.build()
    if prompt.trimmed or prompt.over_budget:
        bus.emit(
            EventType.context_trim,
            step,
            {
                "dropped_tool_results": prompt.dropped_tool_results,
                "dropped_messages": prompt.dropped_messages,
                "over_budget": prompt.over_budget,
                "est_tokens": prompt.est_tokens,
            },
        )
    bus.emit(
        EventType.model_request,
        step,
        {
            "model": rung.name,
            "model_id": rung.model,
            "provider": rung.provider.name,
            "message_count": len(prompt.messages),
            "est_tokens": prompt.est_tokens,
            # Replay needs the trimmed prompt the model actually saw.
            "messages": [_message_data(m) for m in prompt.messages],
        },
    )
    final: ModelResponse | None = None
    async for chunk in rung.provider.stream(
        prompt.messages, specs or None, model=rung.model, temperature=temperature, think=think
    ):
        if chunk.text or chunk.reasoning:
            bus.emit(
                EventType.model_delta, step, {"text": chunk.text, "reasoning": chunk.reasoning}
            )
        if chunk.done is not None:
            final = chunk.done
    if final is None:
        raise BadBackendResponseError("the stream ended without a final reply")

    bus.emit(
        EventType.model_response,
        step,
        {
            "content": final.message.content,
            "reasoning": final.message.reasoning,
            "raw_text": final.raw_text,
            "tool_calls": [_call_data(c) for c in final.message.tool_calls],
            "finish_reason": final.finish_reason,
            "usage": final.usage.model_dump() if final.usage else None,
            "model": rung.name,
            "model_id": rung.model,
            "provider": rung.provider.name,
        },
    )
    return final, prompt.over_budget


async def _run_tool(
    toolbox: Toolbox,
    call: ToolCall,
    bus: EventBus,
    step: int,
    clock: Callable[[], float],
    gate: PermissionGate | None,
    specs: list[ToolSpec],
    evidence: FileEvidence | None = None,
    guard: str = "",
) -> ToolResult:
    """Check permission, then execute one call. A refused or crashing call becomes an
    `ERROR:` result the model can read, never a crashed run."""

    def skipped(message: str) -> ToolResult:
        error = ToolResult(call_id=call.id, content=message, is_error=True)
        bus.emit(EventType.tool_result, step, _result_data(call, error, 0))
        return error

    if guard:
        bus.emit(EventType.loop_warning, step, {"signal": "shell_guard", "detail": guard})
        return skipped(f"ERROR: Command skipped. {guard}")
    try:
        early = toolbox.precheck(call)
    except Exception:  # a broken check must not end the run; execute reports the problem
        early = None
    if early is not None:  # cannot work: tell the model, never ask the user about it
        bus.emit(EventType.tool_result, step, _result_data(call, early, 0))
        return early
    spec = next((s for s in specs if s.name == call.name), None)
    if gate is not None and spec is not None:  # unknown tools are reported by the toolbox
        decision = await gate.check(call, spec)
        bus.emit(
            EventType.permission,
            step,
            {
                "id": call.id,
                "name": call.name,
                "allowed": decision.allowed,
                "reason": decision.reason,
            },
        )
        if not decision.allowed:
            return skipped(f"{DENIED_PREFIX}{call.name} was not run: {decision.reason}")
    if evidence and (cached := await asyncio.to_thread(evidence.reuse, call)):
        bus.emit(EventType.tool_result, step, {**_result_data(call, cached, 0), "cached": True})
        return cached
    started = clock()
    try:
        result = await toolbox.execute(call)
    except Exception as exc:  # tools must not take the loop down (CLAUDE.md rule 8)
        result = ToolResult(
            call_id=call.id,
            content=f"ERROR: tool {call.name} crashed: {type(exc).__name__}: {exc}",
            is_error=True,
        )
    bus.emit(EventType.tool_result, step, _result_data(call, result, clock() - started))
    return result


def _stored(message: Message, call: ToolCall, content: str | None) -> Message:
    """The reply as the conversation keeps it: its text (without a call written in it),
    the one call that is handled, no reasoning (never resent)."""
    return message.model_copy(update={"content": content, "tool_calls": [call], "reasoning": None})


def _tool_message(call: ToolCall, content: str) -> Message:
    return Message(role=Role.tool, tool_call_id=call.id, name=call.name, content=content)


def _result_data(call: ToolCall, result: ToolResult, seconds: float) -> JSONObject:
    return {
        "id": call.id,
        "name": call.name,
        "content": result.content,
        "is_error": result.is_error,
        **({"unchanged": True} if result.unchanged else {}),
        "ms": round(seconds * 1000),
    }


def _source(call: ToolCall) -> str:
    """`read_file:src/app.py`: the tool plus what it looked at, for the untrusted tag."""
    for key in ("path", "command", "question"):
        value = call.arguments.get(key)
        if isinstance(value, str):
            return f"{call.name}:{value[:80]}"
    return call.name


def _call_data(call: ToolCall) -> JSONObject:
    return call.model_dump(mode="json", exclude_none=True)


def _message_data(message: Message) -> JSONObject:
    exclude = {"reasoning"}
    if not message.tool_calls:
        exclude.add("tool_calls")
    return message.model_dump(mode="json", exclude_none=True, exclude=exclude)


def _end(
    bus: EventBus,
    totals: _Totals,
    reason: StopReason,
    wall: float,
    answer: str | None = None,
    progress: Progress | None = None,
) -> RunResult:
    result = RunResult(
        run_id=bus.run_id,
        stopped_reason=reason,
        answer=answer,
        steps=totals.steps,
        prompt_tokens=totals.prompt_tokens,
        completion_tokens=totals.completion_tokens,
        wall_seconds=round(wall, 3),
        checks=progress.checks if progress else None,
    )
    bus.emit(
        EventType.run_end,
        totals.steps,
        {
            **result.model_dump(mode="json", exclude={"run_id", "answer"}),
            "tool_calls": totals.tool_calls,
            "by_model": {
                name: {"steps": c[0], "prompt_tokens": c[1], "completion_tokens": c[2]}
                for name, c in totals.by_model.items()
            },
        },
    )
    return result
