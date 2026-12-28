"""Checks on agent output must also hold when a model ignores its instructions."""

import json

from kestrel.core.events import EventBus
from kestrel.core.types import EventType
from kestrel.reliability.handoff import ReviewEvidence, checklist


def test_checklist_keeps_multiple_targets_and_rejects_broken_rows() -> None:
    rows = checklist(
        "Target: a.py | total | add fee\nTarget: b.py | invoice | pass fee\n"
        "Target: b.py | invoice | pass fee\nTest: tests.py | public examples\n"
        "Edge: empty list | fee\nRun: arbitrary\nEdge: missing result\n" + "Test: a | " + "z" * 1300
    )
    assert len(rows) == 4 and all(row.startswith("[ ] ") for row in rows)
    assert len("\n".join(rows)) <= 1200


def test_review_requires_citation_and_distinct_outcomes() -> None:
    review = ReviewEvidence()
    bus = EventBus("case")
    bus.subscribe(review.record)
    claim = dict(
        file="calc.py", line=2, source="return 0", input="mean([5])", expected="5", actual="0"
    )
    raw = json.dumps(claim)
    assert "inconclusive" in review.validate(raw)
    bus.emit(
        EventType.tool_result,
        1,
        {
            "name": "read_file",
            "content": "calc.py: 2 lines total\n2|     return 0",
            "is_error": False,
        },
    )
    assert "Possible defect · calc.py:2" in review.validate(raw)
    for change in (
        dict(line=1),
        dict(source="return 5"),
        dict(file="other.py"),
        dict(actual="5.0"),
        dict(input=" "),
        dict(actual="5"),
    ):
        assert "inconclusive" in review.validate(json.dumps({**claim, **change}))
    assert "unverified" in review.validate("NO_FINDING")
    for value in ([1, 2], False, {"count": 1}):
        same = json.dumps({**claim, "expected": value, "actual": value})
        assert "inconclusive" in review.validate(same)
    native = json.dumps({**claim, "expected": 5, "actual": 0})
    assert review.validate(native) == review.validate(raw)
