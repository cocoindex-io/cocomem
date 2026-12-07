"""The MCP server, driven by a real MCP client over stdio."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

import builders
from cocomem.daemon import client
from cocomem.paths import Paths

TOOLS = {"search", "read", "sessions", "query", "describe", "brief"}


def _text(result: object) -> str:
    return "\n".join(getattr(c, "text", "") for c in getattr(result, "content", []))


def _server() -> StdioServerParameters:
    return StdioServerParameters(
        command=sys.executable, args=["-m", "cocomem", "mcp"], env=dict(os.environ)
    )


async def test_tools_before_setup(cocomem_home: Paths) -> None:
    async with stdio_client(_server()) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        tools = {t.name for t in (await session.list_tools()).tools}
        assert tools == TOOLS
        result = await session.call_tool("search", {"query": "anything"})
        assert result.is_error
        assert "cocomem is not set up. Run: cocomem init" in _text(result)
        described = await session.call_tool("describe", {})
        assert not described.is_error and "TABLE events" in _text(described)


@pytest.mark.daemon
async def test_tools_return_what_the_commands_print(cocomem_home: Paths) -> None:
    import subprocess

    home = Path(os.environ["HOME"])
    builders.write_jsonl(builders.codex_session_path(home / ".codex"), builders.sample_codex())
    init = subprocess.run(
        [sys.executable, "-m", "cocomem", "init", "--yes"], capture_output=True, text=True
    )
    assert init.returncode == 0, init.stderr
    try:
        async with stdio_client(_server()) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            found = await session.call_tool("search", {"query": "lexer", "all_projects": True})
            assert not found.is_error
            cli = subprocess.run(
                [sys.executable, "-m", "cocomem", "search", "--all", "lexer"],
                capture_output=True,
                text=True,
            )
            assert _text(found).strip() == cli.stdout.strip()
            address = _text(found).split()[0]
            shown = await session.call_tool("read", {"session": address})
            assert not shown.is_error and "lexer" in _text(shown)
            listed = await session.call_tool("sessions", {"all_projects": True})
            assert not listed.is_error and address.split(":")[0] in _text(listed)
            rows = await session.call_tool("query", {"sql": "select count(*) from sessions"})
            assert not rows.is_error and "1" in _text(rows)
            refused = await session.call_tool("query", {"sql": "delete from events"})
            assert refused.is_error
            brief = await session.call_tool("brief", {})
            assert not brief.is_error
    finally:
        client.stop_running_daemon(cocomem_home)
