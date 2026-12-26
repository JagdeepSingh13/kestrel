"""Read PDF text locally, keeping the parser in a time-limited child process."""

import sys
from pathlib import Path
from typing import Annotated

from pydantic import Field

from kestrel.tools.process import run_process, safe_env
from kestrel.tools.registry import ToolContext, ToolError, tool

MAX_BYTES = 25_000_000
ERRORS = {
    2: "PDF is locked. Provide an unlocked copy.",
    3: "Cannot parse this PDF. Check for damage or an unsupported format.",
    4: "Page outside the PDF. Start at page 1 to see the total.",
    5: "Offset past the page text. Start at offset 0.",
}


@tool(timeout=15)
async def read_pdf(
    ctx: ToolContext,
    path: str,
    start_page: Annotated[int, Field(ge=1)] = 1,
    max_pages: Annotated[int, Field(ge=1, le=5)] = 5,
    offset: Annotated[int, Field(ge=0)] = 0,
) -> str:
    """Read text from a workspace PDF with page numbers. Use offset only as directed to continue."""
    file = ctx.workspace.resolve(path)
    if not file.is_file() or file.suffix.lower() != ".pdf":
        raise ToolError("Choose an existing .pdf file in this workspace.")
    if file.stat().st_size > MAX_BYTES:
        raise ToolError("PDF exceeds 25 MB. Split it into smaller documents.")
    worker = Path(__file__).with_name("_pdf_worker.py")
    argv = [
        sys.executable,
        "-I",
        "-X",
        "utf8",
        str(worker),
        str(file),
        str(start_page),
        str(max_pages),
        str(offset),
    ]
    code, text = await run_process(
        None, argv, cwd=ctx.workspace.root, env=safe_env(ctx.env), seconds=10
    )
    if code:
        raise ToolError(ERRORS.get(code, "PDF reader stopped before finishing."))
    return f"{ctx.workspace.relative(file)} · {text.strip()}"
