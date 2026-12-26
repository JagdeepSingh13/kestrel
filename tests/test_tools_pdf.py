"""PDF tools through the same registry used by the shell."""

import os
from pathlib import Path

import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from kestrel.agents.loader import load_agent
from kestrel.core.types import ToolCall, ToolResult
from kestrel.safety.paths import Workspace
from kestrel.tools.files import read_file
from kestrel.tools.pdf import MAX_BYTES, read_pdf
from kestrel.tools.registry import ToolContext, ToolRegistry


def document(path: Path, *pages: str, locked: bool = False) -> None:
    writer = PdfWriter()
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    for text in pages:
        page = writer.add_blank_page(width=600, height=800)
        page[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
        )
        stream = DecodedStreamObject()
        stream.set_data(f"BT /F1 12 Tf 30 700 Td ({text}) Tj ET".encode())
        page[NameObject("/Contents")] = stream
    if locked:
        writer.encrypt("private")
    writer.write(str(path))


@pytest.fixture
def registry(tmp_path: Path) -> ToolRegistry:
    return ToolRegistry([read_pdf, read_file], ToolContext(Workspace(tmp_path), os.environ))


async def read(registry: ToolRegistry, path: str = "test.pdf", **args: int) -> ToolResult:
    return await registry.execute(
        ToolCall(id="1", name="read_pdf", arguments={"path": path, **args})
    )


async def test_read_pdf(registry: ToolRegistry, tmp_path: Path) -> None:
    document(tmp_path / "test.pdf", "One", "Two", "")
    result = await read(registry, max_pages=1)
    assert not result.is_error
    assert "[Page 1]\nOne" in result.content and "Two" not in result.content
    assert "start_page=2" in result.content
    more = await read(registry, start_page=2)
    assert "[Page 2]\nTwo" in more.content and "OCR" in more.content
    assert not registry.context.seen
    assert (await read(registry, start_page=4)).is_error
    assert (await read(registry, start_page=0)).is_error
    hint = await registry.execute(
        ToolCall(id="2", name="read_file", arguments={"path": "test.pdf"})
    )
    assert hint.is_error and "read_pdf" in hint.content
    for name in ("default", "coder"):
        assert "read_pdf" in load_agent(name, {}).tools


async def test_dense_page_continues(registry: ToolRegistry, tmp_path: Path) -> None:
    document(tmp_path / "test.pdf", "x" * 4800 + "end", "Next")
    assert "start_page=1, offset=4800" in (await read(registry)).content
    more = await read(registry, offset=4800)
    assert "[Page 1]\nend" in more.content and "Next" in more.content


async def test_pdf_errors(registry: ToolRegistry, tmp_path: Path) -> None:
    assert "outside" in (await read(registry, "../outside.pdf")).content
    path = tmp_path / "test.pdf"
    document(path, "secret", locked=True)
    assert "locked" in (await read(registry)).content
    path.write_bytes(b"not PDF")
    assert "Cannot parse" in (await read(registry)).content
    with path.open("wb") as file:
        file.truncate(MAX_BYTES + 1)
    assert "25 MB" in (await read(registry)).content
