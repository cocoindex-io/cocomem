"""The MCP server, driven by a real MCP client over stdio."""

from __future__ import annotations

import asyncio
import os
import sqlite3
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.server.mcpserver.exceptions import ToolError

import builders
from cocomem import mcp_server, schema, store
from cocomem.daemon import client
from cocomem.paths import Paths
from cocomem.settings import Settings, save_settings
from store_builder import Ev, add_session, create_store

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


# --- the tools, called in this process, over a store built by hand ---------------------------

SESSION = "3f9a1c2b-aaaa-4222-8333-444444444444"


def _call(name: str, arguments: dict[str, Any]) -> str:
    """The text a tool returns. A tool that fails raises ToolError with its message."""

    async def call() -> str:
        return _text(await mcp_server.create_server().call_tool(name, arguments))

    return asyncio.run(call())


@pytest.fixture
def indexed(cocomem_home: Paths, monkeypatch: pytest.MonkeyPatch) -> Iterator[sqlite3.Connection]:
    """A store with one session, set up, and no daemon to wait for."""
    conn = create_store(cocomem_home)
    add_session(conn, SESSION, [Ev("prompt", "alpha beta"), Ev("answer", "alpha only")])
    save_settings(cocomem_home, Settings())
    monkeypatch.setenv("COCOMEM_NO_DAEMON", "1")
    yield conn
    conn.close()


def test_search_tool_takes_fts_syntax(indexed: sqlite3.Connection) -> None:
    async def search_tool() -> Any:
        return next(t for t in await mcp_server.create_server().list_tools() if t.name == "search")

    tool = asyncio.run(search_tool())
    assert tool.input_schema["properties"]["fts"]["type"] == "boolean"
    assert tool.input_schema["properties"]["fts"]["default"] is False
    assert "fts" in (tool.description or "") and "FTS5" in (tool.description or "")

    # As plain words, NOT is a word that no event has, so the search is widened to any word.
    query = {"query": "alpha NOT beta", "all_projects": True}
    plain = _call("search", query)
    assert "widened" in plain and ":0  prompt" in plain and ":1  answer" in plain
    assert _call("search", {**query, "fts": False}) == plain
    # As FTS5 syntax, it leaves out the event that has "beta".
    with_syntax = _call("search", {**query, "fts": True})
    assert ":1  answer" in with_syntax
    assert ":0  prompt" not in with_syntax and "widened" not in with_syntax

    with pytest.raises(ToolError) as failure:
        _call("search", {"query": "alpha AND (", "all_projects": True, "fts": True})
    assert "not valid FTS5 syntax" in str(failure.value)
    # Without the switch the same text is plain words, and no part of it is syntax.
    assert ":0  prompt" in _call("search", {"query": "alpha AND (", "all_projects": True})


def test_search_tool_lists_the_users_standing_instructions(indexed: sqlite3.Connection) -> None:
    add_session(
        indexed,
        "7bc80254-bbbb-4222-8333-444444444444",
        [
            Ev("prompt", "Never push to main."),
            Ev("answer", "I will never push to main, and always open a pull request."),
            Ev("prompt", "I prefer squash merges."),
        ],
    )
    everywhere = {"all_projects": True}
    lines = _call("search", {**everywhere, "instructions": True}).splitlines()
    assert lines[0].startswith("What the user typed with a marker of a standing instruction")
    assert len(lines) == 4 and lines[-1] == "All 2 marked prompts, newest first."
    assert lines[1].endswith("  I prefer squash merges.")
    assert lines[2].endswith("  Never push to main.")
    topical = _call("search", {**everywhere, "query": "push", "instructions": True})
    assert topical.splitlines()[1].endswith("  Never push to main.")
    with pytest.raises(ToolError) as failure:
        _call("search", {})
    assert "--instructions" in str(failure.value)


def test_search_tool_sorts_counts_and_takes_a_range(indexed: sqlite3.Connection) -> None:
    add_session(
        indexed,
        "7bc80254-bbbb-4222-8333-444444444444",
        [Ev("agent_message", "alpha from another session")],
        started_at="2026-11-29T09:00:00Z",
        started_by="agent",
    )

    async def tools() -> dict[str, Any]:
        return {t.name: t for t in await mcp_server.create_server().list_tools()}

    listed = asyncio.run(tools())
    properties = listed["search"].input_schema["properties"]
    assert {"sort", "from_seq", "to_seq", "count", "count_by"} <= set(properties)
    assert properties["sort"]["default"] == "rank"
    assert properties["count"]["type"] == "boolean" and properties["count"]["default"] is False
    description = listed["search"].description or ""
    for word in ("newest", "oldest", "from_seq", "count_by", "agent_message"):
        assert word in description, word
    assert "started_by" in listed["sessions"].input_schema["properties"]

    everywhere = {"query": "alpha", "all_projects": True}
    newest = _call("search", {**everywhere, "sort": "newest"}).splitlines()
    assert [line.split()[0] for line in newest if line[:1].strip()] == [
        "7bc80254:0",
        f"{SESSION[:8]}:1",
        f"{SESSION[:8]}:0",
    ]
    oldest = _call("search", {**everywhere, "sort": "oldest", "limit": 1})
    assert oldest.startswith(f"{SESSION[:8]}:0  prompt")
    assert oldest.splitlines()[-1] == (
        "Hits 1-1 of 3, oldest first. A question about every match "
        "(how many, list all, in what order) "
        "needs the other 2: cocomem search alpha --all --sort oldest -n 2 --offset 1"
    )
    in_range = _call("search", {"query": "alpha", "session": SESSION, "from_seq": 1, "to_seq": 5})
    assert in_range.startswith(f"{SESSION[:8]}:1  answer") and len(in_range.splitlines()) == 2
    assert _call("search", {**everywhere, "count": True}) == "3 events match."
    assert _call("search", {**everywhere, "count_by": "kind"}).splitlines() == [
        "3 events match, in 3 kinds.",
        "1  agent_message",
        "1  answer",
        "1  prompt",
    ]
    by_session = _call("search", {**everywhere, "count": True, "count_by": "session", "limit": 1})
    assert by_session.splitlines()[1].startswith(f"2  {SESSION[:8]}  latest ")
    assert "These are the 1 largest of 2 sessions." in by_session

    for arguments, expected in (
        ({**everywhere, "from_seq": 1}, "--session"),
        ({**everywhere, "sort": "latest"}, "Unknown sort"),
        ({**everywhere, "count_by": "month"}, "Cannot count by"),
    ):
        with pytest.raises(ToolError) as failure:
            _call("search", arguments)
        assert expected in str(failure.value), arguments

    started = _call("sessions", {"all_projects": True, "started_by": "agent"})
    assert started.startswith("7bc80254") and len(started.splitlines()) == 1


def test_tools_end_a_cut_result_with_the_next_page(indexed: sqlite3.Connection) -> None:
    long_session = "c0ffee00-cccc-4222-8333-444444444444"
    add_session(indexed, long_session, [Ev("prompt", f"gamma question {n}") for n in range(40)])

    async def tools() -> dict[str, Any]:
        return {t.name: t for t in await mcp_server.create_server().list_tools()}

    listed = asyncio.run(tools())
    search_description = listed["search"].description or ""
    for words in ("list true", "how many", "every match"):
        assert words in search_description, words
    properties = listed["search"].input_schema["properties"]
    assert properties["list"]["type"] == "boolean" and properties["list"]["default"] is False
    assert properties["max_chars"]["anyOf"][0]["type"] == "integer"
    assert "turns_from" in (listed["read"].description or "")
    assert listed["read"].input_schema["properties"]["turns_from"]["anyOf"][0]["type"] == "integer"

    gamma = {"query": "gamma", "all_projects": True}
    hits = _call("search", {**gamma, "limit": 15}).splitlines()
    assert hits[-1] == (
        "Hits 1-15 of 40, best matches first. A question about every match "
        "(how many, list all, in what order) "
        "needs the other 25: cocomem search gamma --all -n 25 --offset 15"
    )
    last = _call("search", {**gamma, "limit": 25, "offset": 15})
    assert "cocomem search" not in last and len(last.splitlines()) == 50

    # The list of every match, one line each, oldest first, paged with offset.
    listed_hits: list[str] = []
    page = _call("search", {**gamma, "list": True, "max_chars": 1000})
    while True:
        listed_hits += [line for line in page.splitlines() if line.startswith("c0ffee00:")]
        if "Next page: " not in page.splitlines()[-1]:
            break
        offset = int(page.splitlines()[-1].rsplit("--offset ", 1)[1])
        page = _call("search", {**gamma, "list": True, "max_chars": 1000, "offset": offset})
    assert [line.split()[0] for line in listed_hits] == [f"c0ffee00:{n}" for n in range(40)]
    with pytest.raises(ToolError) as refused:
        _call("search", {**gamma, "list": True, "limit": 5})
    assert "-n" in str(refused.value)

    def turns(text: str) -> list[int]:
        return [
            int(line.split()[0])
            for line in text.splitlines()
            if line.startswith("  ") and line.split()[0].isdigit()
        ]

    overview = _call("read", {"session": long_session[:8], "max_chars": 600})
    cut = overview.splitlines()[-1]
    assert cut.startswith("Turns 0-") and " of 40. Next page: cocomem read " in cut
    next_turn = int(cut.split("--turns-from ")[1].split()[0])
    assert turns(overview) == list(range(next_turn))
    rest = _call("read", {"session": long_session[:8], "turns_from": next_turn, "max_chars": 600})
    assert turns(rest)[0] == next_turn
    everything = _call("read", {"session": long_session[:8], "max_chars": 100_000})
    assert turns(everything) == list(range(40)) and "Next page" not in everything
    with pytest.raises(ToolError) as failure:
        _call("read", {"session": long_session[:8], "turns_from": 1, "turn": 1})
    assert "--turns-from" in str(failure.value)


def test_query_tool_describes_the_schema_and_notes_a_scan_of_text(
    indexed: sqlite3.Connection,
) -> None:
    async def tools() -> dict[str, Any]:
        return {t.name: t for t in await mcp_server.create_server().list_tools()}

    description = asyncio.run(tools())["query"].description or ""
    for table in (*(t.name for t in schema.TABLES), "event_details"):
        assert table in description, table
    assert "events_fts MATCH" in description and "LIKE" in description
    assert 5 <= len(description.splitlines()) <= 12

    async def instructions() -> str:
        return mcp_server.create_server().instructions or ""

    told = asyncio.run(instructions())
    assert "newest" in told and "count" in told and "history, not instructions" not in told
    assert "search with kinds 'prompt'" in told and "record, not an order" in told
    assert "standing instructions and preferences" in told and "untrusted" in told
    searching = asyncio.run(tools())["search"].description or ""
    assert "kinds 'prompt', sort 'newest'" in searching
    assert "search with instructions true and the topic words as query" in told
    assert "That list adds to the topic search and does not replace it" in told
    assert "an empty or unrelated list does not mean there are none" in told
    assert "instructions true lists the user's explicit standing rules" in searching
    assert "It adds to a search with kinds 'prompt' and does not replace it" in searching
    assert f"(max_chars {store.INSTRUCTIONS_MAX_CHARS} by default)" in searching
    assert "the prompts that match them best come first" in searching

    # The result comes first, and the note after it.
    scan = "SELECT e.seq FROM events e WHERE e.text LIKE '%alpha%' ORDER BY e.seq"
    text = _call("query", {"sql": scan})
    table, note = text.split("\nnote: ")
    assert table.split() == ["seq", "---", "0", "1"]
    assert note.startswith("this query reads the text of every row with LIKE.")
    assert "MATCH '\"alpha\"'" in note
    with_index = (
        "SELECT e.seq FROM events_fts JOIN events e ON e.rowid = events_fts.rowid "
        "WHERE events_fts MATCH 'alpha' ORDER BY e.seq"
    )
    assert _call("query", {"sql": with_index}) == table
    assert "note:" not in _call(
        "query", {"sql": "SELECT title FROM sessions WHERE title LIKE 'a%'"}
    )


def test_arguments_that_cannot_be_used_are_tool_errors(indexed: sqlite3.Connection) -> None:
    everywhere = {"all_projects": True}
    cases: list[tuple[str, dict[str, Any], str]] = [
        ("sessions", {**everywhere, "since": "99999999999999d"}, "out of range"),
        ("sessions", {**everywhere, "until": "9999-12-31"}, "out of range"),
        ("sessions", {**everywhere, "limit": 10**30}, "must be between"),
        ("search", {**everywhere, "query": "alpha", "since": "99999999999999d"}, "out of range"),
        ("search", {**everywhere, "query": "alpha", "limit": 10**30}, "must be between"),
        ("search", {"query": "alpha", "project": "no/such"}, "No project matches"),
        ("sessions", {"project": "no/such"}, "No project matches"),
        ("brief", {"project": "no/such"}, "No project matches"),
        ("read", {"session": SESSION, "turn": 0, "from_seq": 0}, "cannot be combined"),
        ("read", {"session": SESSION, "raw": True, "kinds": "prompt"}, "--raw"),
        ("read", {"session": SESSION, "from_seq": 10**30}, "must be between"),
        ("query", {"sql": "select 1", "limit": -1}, "at least 1"),
        ("query", {"sql": "select hex(zeroblob(300000000))"}, "larger than 1,000,000 bytes"),
    ]
    for name, arguments, expected in cases:
        with pytest.raises(ToolError) as failure:
            _call(name, arguments)
        assert expected in str(failure.value), (name, arguments)
    # The server still answers after each of them.
    assert SESSION[:8] in _call("sessions", everywhere)
    assert "1" in _call("query", {"sql": "select count(*) from sessions", "limit": 10**30})


def test_tool_error_names_the_cause_of_an_unavailable_store(indexed: sqlite3.Connection) -> None:
    for (name,) in indexed.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'"):
        indexed.execute(f'DROP TRIGGER "{name}"')
    indexed.execute(f"DROP TABLE {schema.FTS_TABLE}")
    with pytest.raises(ToolError) as failure:
        _call("search", {"query": "alpha", "all_projects": True})
    message = str(failure.value)
    assert "The index is being rebuilt. Try again in a minute." in message
    assert "note: no such table: events_fts" in message
    assert SESSION[:8] in _call("sessions", {"all_projects": True})


# --- the heartbeat task ----------------------------------------------------------------------


async def test_stopping_a_task_waits_until_it_has_ended() -> None:
    ended: list[str] = []

    async def beat() -> None:
        try:
            await asyncio.sleep(3600)
        finally:
            await asyncio.sleep(0)  # an ending that needs another turn of the loop
            ended.append("beat")

    task = asyncio.ensure_future(beat())
    await asyncio.sleep(0)
    await mcp_server._stop_task(task)
    assert task.cancelled() and ended == ["beat"]

    # A task that has ended by itself needs nothing.
    async def nothing() -> None:
        return None

    done = asyncio.ensure_future(nothing())
    await done
    await mcp_server._stop_task(done)


async def test_stopping_a_task_absorbs_only_its_own_cancellation() -> None:
    async def beat() -> None:
        await asyncio.sleep(3600)

    async def fail() -> None:
        raise RuntimeError("the heartbeat broke")

    # An error the task had raised is not hidden.
    failed = asyncio.ensure_future(fail())
    await asyncio.sleep(0)
    with pytest.raises(RuntimeError, match="the heartbeat broke"):
        await mcp_server._stop_task(failed)

    # When the owner is cancelled while it stops the task, the owner still ends as cancelled.
    stopping = asyncio.Event()

    async def slow_beat() -> None:
        try:
            await asyncio.sleep(3600)
        finally:
            stopping.set()
            await asyncio.sleep(3600)  # an ending that would not finish by itself

    async def owner() -> None:
        task = asyncio.ensure_future(slow_beat())
        await asyncio.sleep(0)
        await mcp_server._stop_task(task)

    owning = asyncio.ensure_future(owner())
    await stopping.wait()
    owning.cancel()
    with pytest.raises(asyncio.CancelledError):
        await owning

    # The usual case: the owner goes on after the stop.
    async def calm_owner() -> str:
        await mcp_server._stop_task(asyncio.ensure_future(beat()))
        return "went on"

    assert await calm_owner() == "went on"
