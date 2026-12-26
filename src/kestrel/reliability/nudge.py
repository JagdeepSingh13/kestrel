"""Nudges: one short note when a reply with no tool call stops too early.

Three cases (once per run in all):
- it returned no answer and no call;
- it announces an action and stops: "Let me do that for you." (M4.2);
- its last tool call failed and it gives up without trying another way (M4.3, after the
  Hookele harness: show the failure, nudge once if the model stalls).
Questions to the user pass through.
"""

import re

from kestrel.core.context import NOTE_PREFIX

NOTE = (
    f"{NOTE_PREFIX} you said you would do something but made no tool call, so nothing "
    "happened. If a tool is needed, call it now. Otherwise give your final answer.)"
)
AFTER_FAILURE = (
    f"{NOTE_PREFIX} your last tool call failed and you made no new call. If the task is "
    "not done, try another way now. If it cannot be done, say why in your final answer; "
    "never state a result that no tool gave you.)"
)

# A future-tense phrase alone can be courtesy, an example or a conditional offer.
_ACTION = re.compile(
    r"^(?:(?:now|next|first|okay|sure)[, ]+)?"
    r"(?:let me|i will|i'll|i am going to|i'm going to)\s+"
    r"(?:(?:just|quickly|now|first)\s+)?"
    r"(?:do (?:that|this|it)|add|append|apply|build|calculate|check|create|delete|"
    r"echo|edit|execute|fetch|find|fix|inspect|install|list|look|modify|open|patch|"
    r"read|remove|rename|replace|review|run|save|scan|search|test|update|verify|write)\b",
    re.IGNORECASE,
)
_WAITING = re.compile(
    r"\b(?:let me know|please (?:confirm|provide|send|tell|share)|"
    r"(?:if|once|when|after) you|upon (?:your )?(?:approval|confirmation))\b",
    re.IGNORECASE,
)


def _ending(text: str | None) -> str:
    """Only consider the closing sentence. An earlier plan can already be resolved."""
    clean = (text or "").strip().replace("\u2019", "'")
    return re.split(r"(?<=[.!?])\s+|\n+", clean)[-1].strip("* ")


def promises_action(text: str | None) -> bool:
    """Whether a reply ends with a concrete, unconditional tool action."""
    nudge = nudge_for(text, last_call_failed=False)
    return nudge is not None and nudge[0] == "promise"


def nudge_for(reply: str | None, *, last_call_failed: bool) -> tuple[str, str] | None:
    """Ask once for an unfinished action. Never interrupt a request for user input."""
    end = _ending(reply)
    if not (reply or "").strip():
        return "empty", f"{NOTE_PREFIX} continue the task with a tool call or an answer.)"
    if "?" in end or _WAITING.search(end):
        return None
    if _ACTION.match(end):
        return "promise", NOTE
    if last_call_failed:
        return "after_failure", AFTER_FAILURE
    return None
