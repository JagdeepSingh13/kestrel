"""Compare saved evidence, including old logs and side files."""

from pathlib import Path

import pytest

from kestrel.core.events import SIDE_FILE_BYTES, EventBus, JsonlWriter, load_value, read_events
from kestrel.core.inspection import first_difference, overview
from kestrel.core.types import EventType
from kestrel.providers.fake import FakeProvider


def record(path: Path, text: str, call_id: str) -> None:
    writer = JsonlWriter(path, lambda v: v)
    bus = EventBus(path.stem)
    bus.subscribe(writer)
    bus.emit(EventType.run_start, 0, {"task": "hello"})
    bus.emit(
        EventType.model_response,
        1,
        {"content": text, "tool_calls": [{"name": "list_dir", "id": call_id, "arguments": {}}]},
    )
    bus.emit(EventType.tool_result, 1, {"id": call_id, "content": "file"})
    writer.close()


def test_incomplete_old_run(tmp_path: Path) -> None:
    path = tmp_path / "old.jsonl"
    record(path, "hi", "x")
    data = overview(read_events(path))
    assert data["stopped_reason"] == "incomplete"
    assert data["settings"] == {}
    assert data["prompt_tokens"] is None


async def test_large_reply_replay_and_comparison(tmp_path: Path) -> None:
    a, b = tmp_path / "a.jsonl", tmp_path / "b.jsonl"
    text = "x" * (SIDE_FILE_BYTES + 1)
    record(a, text, "a")
    record(b, text, "b")
    left, right = read_events(a), read_events(b)
    assert first_difference(a, left, b, right).startswith("No difference")
    reply = await FakeProvider.replay_log(a).chat([], None, model="fake")
    assert reply.message.content == text
    right[-1].data["content"] = "changed"
    assert first_difference(a, left, b, right) == "Step 1 tool_result.content"
    right[1].data["content"] = {"side_file": "../outside.txt"}
    assert "Cannot compare" in first_difference(a, left, b, right)
    with pytest.raises(ValueError, match="unexpected side file"):
        load_value(b, right[1].data["content"])
