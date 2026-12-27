"""Every built-in tool, by name. Agent files pick from this list."""

from typing import Annotated

from pydantic import Field

from kestrel.tools.files import (
    append_file,
    edit_file,
    list_dir,
    read_file,
    search_files,
    write_file,
)
from kestrel.tools.pdf import read_pdf
from kestrel.tools.process import python_exec, run_shell
from kestrel.tools.registry import Tool, ToolContext, ToolError, tool
from kestrel.tools.research import research


@tool(timeout=3600)
async def ask_user(
    ctx: ToolContext,
    question: Annotated[str, Field(description="One short, clear question for the user.")],
) -> str:
    """Ask the user a question when you are missing information. Returns their answer."""
    if ctx.ask is None:
        raise ToolError("no user is available to answer questions in this run")
    answer = await ctx.ask(question)
    return answer.strip() or "(the user gave no answer)"


BUILTIN_TOOLS: dict[str, Tool] = {
    t.name: t
    for t in [
        list_dir,
        read_file,
        read_pdf,
        search_files,
        write_file,
        append_file,
        edit_file,
        run_shell,
        python_exec,
        ask_user,
        research,
    ]
}
