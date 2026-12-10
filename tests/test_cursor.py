"""The Cursor adapter and integration, on synthetic databases with Cursor's layout."""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path, PurePath
from typing import Any

import pytest

from cocomem import ingest
from cocomem.adapters import (
    DatabaseAdapter,
    adapter_for,
    database_raw_path,
    read_session_text,
)
from cocomem.adapters import cursor as cursor_adapter
from cocomem.adapters.base import iter_lines
from cocomem.adapters.cursor import WORKSPACE_FIELD, CursorAdapter
from cocomem.integrations import IntegrationError
from cocomem.integrations import cursor as integration
from cocomem.integrations.claude_code import skill_text
from cocomem.model import (
    KIND_ANSWER,
    KIND_PROMPT,
    KIND_SUMMARY,
    KIND_TASK,
    KIND_THINKING,
    KIND_TOOL_CALL,
    KIND_TOOL_RESULT,
    OP_DELETE,
    OP_EDIT,
    OP_READ,
    OP_WRITE,
    STARTED_BY_AGENT,
    STARTED_BY_USER,
)
from cocomem.settings import ExcludeSpec, SourceSpec

NEW = "11111111-1111-4111-8111-111111111111"
OLD = "22222222-2222-4222-8222-222222222222"
EMPTY = "33333333-3333-4333-8333-333333333333"
CHILD = "44444444-4444-4444-8444-444444444444"
B = [f"b0000000-0000-4000-8000-00000000000{i}" for i in range(10)]
T0 = 1767225600000  # 2026-01-01T00:00:00.000Z in ms


# --- a synthetic Cursor user folder ---------------------------------------------------------


class CursorFolder:
    """``<user>/globalStorage/state.vscdb`` and ``<user>/workspaceStorage``, as Cursor lays
    them out."""

    def __init__(self, root: Path) -> None:
        self.user = root / "Cursor" / "User"
        self.db = self.user / "globalStorage" / "state.vscdb"
        self.db.parent.mkdir(parents=True)
        conn = sqlite3.connect(self.db)
        conn.executescript(
            "CREATE TABLE ItemTable (key TEXT UNIQUE ON CONFLICT REPLACE, value BLOB);"
            "CREATE TABLE cursorDiskKV (key TEXT UNIQUE ON CONFLICT REPLACE, value BLOB);"
            "CREATE TABLE composerHeaders (composerId TEXT PRIMARY KEY, workspaceId TEXT,"
            " createdAt INTEGER, lastUpdatedAt INTEGER, isArchived INTEGER,"
            " isSubagent INTEGER, recency INTEGER, checkpointAt INTEGER, value TEXT);"
        )
        conn.commit()
        conn.close()

    def put(self, key: str, value: Any) -> None:
        conn = sqlite3.connect(self.db)
        text = value if value is None or isinstance(value, str) else json.dumps(value)
        conn.execute("INSERT INTO cursorDiskKV VALUES (?, ?)", (key, text))
        conn.commit()
        conn.close()

    def delete(self, key: str) -> None:
        conn = sqlite3.connect(self.db)
        conn.execute("DELETE FROM cursorDiskKV WHERE key = ?", (key,))
        conn.commit()
        conn.close()

    def composer(self, composer_id: str, bubbles: list[dict[str, Any]], **fields: Any) -> None:
        """A chat of the newer layout: its messages under keys of their own."""
        headers = [{"bubbleId": b["bubbleId"], "type": b["type"]} for b in bubbles]
        record = {
            "_v": 10,
            "composerId": composer_id,
            "createdAt": T0,
            "lastUpdatedAt": T0 + 1000 * len(bubbles),
            "fullConversationHeadersOnly": headers,
            "codeBlockData": {"x": {"big": "y" * 100}},
            "status": "completed",
            **fields,
        }
        self.put(f"composerData:{composer_id}", record)
        for bubble in bubbles:
            self.put(f"bubbleId:{composer_id}:{bubble['bubbleId']}", bubble)

    def workspace(self, name: str, folder: str, composer_ids: list[str]) -> Path:
        directory = self.user / "workspaceStorage" / name
        directory.mkdir(parents=True)
        (directory / "workspace.json").write_text(json.dumps({"folder": f"file://{folder}"}))
        conn = sqlite3.connect(directory / "state.vscdb")
        conn.execute("CREATE TABLE ItemTable (key TEXT UNIQUE ON CONFLICT REPLACE, value BLOB)")
        data = {"allComposers": [{"composerId": c} for c in composer_ids]}
        conn.execute(
            "INSERT INTO ItemTable VALUES ('composer.composerData', ?)", (json.dumps(data),)
        )
        conn.commit()
        conn.close()
        return directory


def user(bubble_id: str, text: str, **fields: Any) -> dict[str, Any]:
    return {"_v": 3, "bubbleId": bubble_id, "type": 1, "text": text, **fields}


def assistant(bubble_id: str, text: str = "", **fields: Any) -> dict[str, Any]:
    return {"_v": 3, "bubbleId": bubble_id, "type": 2, "text": text, **fields}


def tool(
    name: str,
    raw_args: dict[str, Any] | None = None,
    params: dict[str, Any] | None = None,
    result: dict[str, Any] | None = None,
    status: str = "completed",
    call_id: str = "tool_1",
    **fields: Any,
) -> dict[str, Any]:
    data: dict[str, Any] = {"tool": 15, "toolCallId": call_id, "status": status, "name": name}
    if raw_args is not None:
        data["rawArgs"] = json.dumps(raw_args)
    if params is not None:
        data["params"] = json.dumps(params)
    if result is not None:
        data["result"] = json.dumps(result)
    return {**data, **fields}


@pytest.fixture(autouse=True)
def _fresh_workspace_index(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cursor_adapter, "_WORKSPACES", cursor_adapter._WorkspaceIndex())


@pytest.fixture
def cursor(tmp_path: Path) -> CursorFolder:
    return CursorFolder(tmp_path)


def parse(folder: CursorFolder, composer_id: str) -> Any:
    adapter = CursorAdapter()
    data = adapter.export_session(folder.db, composer_id)
    assert data is not None
    return adapter.parse(PurePath(composer_id), data, folder.db)


def blocks_of(raw: Any) -> list[tuple[int, str, str]]:
    return [(r.seq, b.kind, b.text) for r in raw.records for b in r.blocks]


# --- the adapter --------------------------------------------------------------------------------


def test_cursor_is_a_database_adapter() -> None:
    adapter = adapter_for("cursor")
    assert isinstance(adapter, CursorAdapter) and isinstance(adapter, DatabaseAdapter)


def test_list_sessions_skips_empty_chats_and_versions_change(cursor: CursorFolder) -> None:
    adapter = CursorAdapter()
    cursor.composer(NEW, [user(B[0], "hello")])
    cursor.composer(EMPTY, [])
    cursor.put(f"composerData:{OLD}", {"composerId": OLD, "conversation": [user(B[1], "hi")]})
    cursor.put("composerData:55555555-5555-4555-8555-555555555555", None)
    cursor.put("composerData:66666666-6666-4666-8666-666666666666", "not json")
    listing = adapter.list_sessions(cursor.db)
    assert set(listing) == {NEW, OLD}

    # A new message changes the version; so does a rewrite of the chat record.
    cursor.put(f"bubbleId:{NEW}:{B[2]}", assistant(B[2], "answer"))
    after_bubble = adapter.list_sessions(cursor.db)
    assert after_bubble[NEW] != listing[NEW] and after_bubble[OLD] == listing[OLD]
    cursor.composer(NEW, [user(B[0], "hello"), assistant(B[2], "answer")], name="Title")
    assert adapter.list_sessions(cursor.db)[NEW] != after_bubble[NEW]

    cursor.delete(f"composerData:{OLD}")
    assert set(adapter.list_sessions(cursor.db)) == {NEW}


def test_export_is_one_line_per_message_in_conversation_order(cursor: CursorFolder) -> None:
    bubbles = [user(B[0], "first"), assistant(B[1], "second"), user(B[2], "third")]
    cursor.composer(NEW, bubbles, name="A chat")
    cursor.delete(f"bubbleId:{NEW}:{B[1]}")  # listed by the chat, gone from the database
    adapter = CursorAdapter()
    data = adapter.export_session(cursor.db, NEW)
    assert data is not None and data == adapter.export_session(cursor.db, NEW)
    lines = [line.obj for line in iter_lines(data)]
    assert len(lines) == 4
    head = lines[0]
    assert head is not None and head["composerId"] == NEW and head["name"] == "A chat"
    assert "fullConversationHeadersOnly" not in head and "codeBlockData" not in head
    assert [line["bubbleId"] for line in lines[1:] if line] == [B[0], B[1], B[2]]
    assert lines[2] == {"bubbleId": B[1], "type": 2, "missing": True}
    assert adapter.decode(PurePath(NEW), data) == data
    assert adapter.export_session(cursor.db, EMPTY) is None


def test_old_layout_keeps_messages_inline(cursor: CursorFolder) -> None:
    conversation = [user(B[0], "old prompt"), assistant(B[1], "old answer")]
    cursor.put(f"composerData:{OLD}", {"composerId": OLD, "conversation": conversation})
    raw = parse(cursor, OLD)
    assert blocks_of(raw) == [(1, KIND_PROMPT, "old prompt"), (2, KIND_ANSWER, "old answer")]
    assert raw.started_by == STARTED_BY_USER


def test_messages_become_blocks(cursor: CursorFolder) -> None:
    bubbles = [
        user(B[0], "fix the bug", createdAt="2026-01-01T00:00:01.000Z"),
        assistant(
            B[1],
            thinking={"text": "let me look", "signature": "s"},
            timingInfo={"clientStartTime": T0 + 2000},
            modelInfo={"modelName": "model-x"},
        ),
        assistant(B[2], "done"),
        user(B[3], "   "),
        {"_v": 3, "bubbleId": B[4], "type": 7, "text": "?"},
    ]
    cursor.composer(NEW, bubbles, name="Fix", createdOnBranch="main")
    raw = parse(cursor, NEW)
    assert blocks_of(raw) == [
        (1, KIND_PROMPT, "fix the bug"),
        (2, KIND_THINKING, "let me look"),
        (3, KIND_ANSWER, "done"),
    ]
    assert [r.ts for r in raw.records] == [
        "2026-01-01T00:00:01.000Z",
        "2026-01-01T00:00:02.000Z",
        None,
    ]
    assert raw.session_id == NEW and raw.title == "Fix" and raw.branch == "main"
    assert raw.model == "model-x" and raw.n_unknown_records == 1


def test_tool_calls_pair_with_their_results(cursor: CursorFolder) -> None:
    bubbles = [
        user(B[0], "go"),
        assistant(
            B[1],
            toolFormerData=tool(
                "run_terminal_cmd",
                raw_args={"command": "make test", "is_background": False},
                result={"output": "1 failed", "exitCodeV2": 1},
                call_id="tool_a",
            ),
        ),
        assistant(
            B[2],
            toolFormerData=tool(
                "run_terminal_command_v2",
                params={"command": "ls", "cwd": "/w"},
                result={"output": "a.py", "exitCode": 0},
                call_id="tool_b",
            ),
        ),
        assistant(
            B[3],
            toolFormerData=tool(
                "read_file",
                raw_args={"target_file": "src/a.py"},
                result={"contents": "print()"},
                call_id="tool_c",
            ),
        ),
        assistant(
            B[4],
            toolFormerData=tool(
                "edit_file_v2", params={"relativeWorkspacePath": "src/b.py"}, call_id="tool_d"
            ),
        ),
        assistant(
            B[5],
            toolFormerData=tool(
                "search_replace",
                raw_args={"file_path": "/w/c.py", "old_string": "a", "new_string": "b"},
                result={"rejected": True},
                call_id="tool_e",
            ),
        ),
        assistant(
            B[6],
            toolFormerData=tool(
                "write", raw_args={"file_path": "d.py", "contents": "x"}, call_id="tool_f"
            ),
        ),
        assistant(
            B[7],
            toolFormerData=tool(
                "delete_file",
                raw_args={"target_file": "e.py"},
                status="error",
                error="no such file",
                call_id="tool_g",
            ),
        ),
        assistant(
            B[8],
            toolFormerData=tool(
                "mcp_cocomem_search", raw_args={"query": "x"}, status="loading", call_id="tool_h"
            ),
        ),
        assistant(B[9], toolFormerData={"additionalData": {"status": "pending"}}),
    ]
    cursor.composer(NEW, bubbles, gitWorktree={"worktreePath": "/w", "branchName": "wt"})
    raw = parse(cursor, NEW)
    calls = [b for r in raw.records for b in r.blocks if b.kind == KIND_TOOL_CALL]
    results = {
        b.tool_call_id: b for r in raw.records for b in r.blocks if b.kind == KIND_TOOL_RESULT
    }
    by_id = {c.tool_call_id: c for c in calls}
    assert list(by_id) == [f"tool_{x}" for x in "abcdefgh"]
    assert by_id["tool_a"].shell_command == "make test" and by_id["tool_a"].text == "make test"
    assert by_id["tool_b"].shell_command == "ls"
    assert by_id["tool_c"].file_ops == [("src/a.py", OP_READ)]
    assert by_id["tool_d"].file_ops == [("src/b.py", OP_EDIT)]
    assert by_id["tool_e"].file_ops == [("/w/c.py", OP_EDIT)]
    assert by_id["tool_f"].file_ops == [("d.py", OP_WRITE)]
    assert by_id["tool_g"].file_ops == [("e.py", OP_DELETE)]
    assert by_id["tool_a"].file_ops is None and by_id["tool_c"].shell_command is None
    assert results["tool_a"].text == "1 failed" and results["tool_a"].is_error
    assert results["tool_b"].text == "a.py" and not results["tool_b"].is_error
    assert results["tool_c"].text == "print()" and not results["tool_c"].is_error
    assert "tool_d" not in results  # no result recorded yet
    assert results["tool_e"].is_error
    assert results["tool_g"].text == "no such file" and results["tool_g"].is_error
    assert "tool_h" not in results
    assert raw.cwd == "/w" and raw.branch == "wt"

    rows = ingest.session_rows(
        PurePath(NEW), cursor.db, parse_bytes(cursor, NEW), source(cursor), ExcludeSpec()
    )
    assert rows is not None
    assert [(c.command, c.ok) for c in rows.commands] == [("make test", 0), ("ls", 1)]
    touched = {(t.path, t.op, t.ok) for t in rows.file_touches}
    assert touched == {
        ("src/a.py", OP_READ, 1),
        ("src/b.py", OP_EDIT, None),
        ("c.py", OP_EDIT, 0),
        ("d.py", OP_WRITE, None),
        ("e.py", OP_DELETE, 0),
    }
    # A call to cocomem's own MCP tool is known as such.
    echo = [e for e in rows.events if e.tool == "mcp_cocomem_search"]
    assert len(echo) == 1


def parse_bytes(folder: CursorFolder, composer_id: str) -> bytes:
    data = CursorAdapter().export_session(folder.db, composer_id)
    assert data is not None
    return data


def source(folder: CursorFolder) -> SourceSpec:
    return SourceSpec(name="cursor", agent="cursor", root=str(folder.db))


def test_cwd_comes_from_a_message_then_the_workspace_storage(cursor: CursorFolder) -> None:
    cursor.composer(
        NEW, [user(B[0], "a", workspaceUris=["file:///home/dev/my%20proj", "file:///other"])]
    )
    assert parse(cursor, NEW).cwd == "/home/dev/my proj"

    cursor.composer(OLD, [user(B[1], "b")])
    cursor.workspace("abc123", "/home/dev/widgets", [OLD])
    data = parse_bytes(cursor, OLD)
    head = next(iter_lines(data)).obj
    assert head is not None and head[WORKSPACE_FIELD] == "/home/dev/widgets"
    assert parse(cursor, OLD).cwd == "/home/dev/widgets"


def test_cwd_from_the_header_of_a_newer_version(cursor: CursorFolder) -> None:
    cursor.composer(NEW, [user(B[0], "a")])
    workspace = cursor.workspace("w1", "/home/dev/headers", [])
    conn = sqlite3.connect(cursor.db)
    conn.execute(
        "INSERT INTO composerHeaders (composerId, workspaceId) VALUES (?, ?)", (NEW, workspace.name)
    )
    conn.commit()
    conn.close()
    assert parse(cursor, NEW).cwd == "/home/dev/headers"


def test_a_chat_with_no_folder_has_no_cwd(cursor: CursorFolder) -> None:
    cursor.composer(NEW, [user(B[0], "a")])
    assert parse(cursor, NEW).cwd is None


def test_subagent_chat_names_its_parent(cursor: CursorFolder) -> None:
    cursor.composer(CHILD, [user(B[0], "the brief")], subagentInfo={"parentComposerId": NEW})
    raw = parse(cursor, CHILD)
    assert raw.parent_session_id == NEW and raw.started_by == STARTED_BY_AGENT
    assert blocks_of(raw) == [(1, KIND_TASK, "the brief")]


def test_summaries_are_kept_once(cursor: CursorFolder) -> None:
    bubbles = [
        user(B[0], "a"),
        assistant(B[1], "b", cachedConversationSummary={"summary": "the story so far"}),
    ]
    cursor.composer(
        NEW, bubbles, latestConversationSummary={"summary": {"summary": "the story so far"}}
    )
    assert [b for b in blocks_of(parse(cursor, NEW)) if b[1] == KIND_SUMMARY] == [
        (2, KIND_SUMMARY, "the story so far")
    ]
    cursor.composer(
        OLD, [user(B[2], "c")], latestConversationSummary={"summary": {"summary": "earlier"}}
    )
    assert blocks_of(parse(cursor, OLD))[0] == (0, KIND_SUMMARY, "earlier")


def test_odd_content_does_not_raise(cursor: CursorFolder) -> None:
    bubbles: list[dict[str, Any]] = [
        user(B[0], "ok"),
        assistant(B[1], toolFormerData={"name": "read_file", "rawArgs": "{not json", "result": 5}),
        assistant(B[2], thinking="not a dict", createdAt=12, timingInfo=[]),
        assistant(B[3], toolFormerData=tool("grep", raw_args={"pattern": "x"}, result=None)),
    ]
    cursor.composer(NEW, bubbles, name=7, subagentInfo="x", gitWorktree=[])
    cursor.put(f"bubbleId:{NEW}:{B[3]}", '{"text": "\\ud83d lone"}')
    raw = parse(cursor, NEW)
    assert raw.records and raw.title is None
    assert CursorAdapter().parse(PurePath(NEW), b"").records == []
    assert CursorAdapter().parse(PurePath(NEW), b"[1]\nnot json\n").n_bad_lines == 2


def test_read_raw_reads_the_session_from_the_database(cursor: CursorFolder) -> None:
    cursor.composer(NEW, [user(B[0], "hello"), assistant(B[1], "hi")])
    raw_path = database_raw_path(cursor.db, NEW)
    text = read_session_text("cursor", raw_path)
    assert text == parse_bytes(cursor, NEW) and text.count(b"\n") == 3
    with pytest.raises(OSError):
        read_session_text("cursor", database_raw_path(cursor.db, EMPTY))
    with pytest.raises(OSError):
        read_session_text("cursor", database_raw_path(cursor.db.with_name("gone.vscdb"), NEW))

    rows = ingest.session_rows(
        PurePath(NEW), cursor.db, text, source(cursor), ExcludeSpec(), raw_path
    )
    assert rows is not None and rows.session.raw_path == raw_path
    assert rows.session.agent == "cursor" and rows.session.raw_compressed == 0
    assert [e.seq for e in rows.events] == [1, 2]


def test_the_database_is_never_written(cursor: CursorFolder) -> None:
    cursor.composer(NEW, [user(B[0], "hello")])
    before = cursor.db.read_bytes()
    adapter = CursorAdapter()
    adapter.list_sessions(cursor.db)
    adapter.export_session(cursor.db, NEW)
    assert cursor.db.read_bytes() == before


def test_default_roots(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    assert CursorAdapter().default_roots() == []
    db = tmp_path / ".config" / "Cursor" / "User" / "globalStorage" / "state.vscdb"
    db.parent.mkdir(parents=True)
    db.write_bytes(b"")
    assert CursorAdapter().default_roots() == [db]
    monkeypatch.setattr(sys, "platform", "darwin")
    mac = tmp_path / "Library" / "Application Support" / "Cursor" / "User" / "globalStorage"
    mac.mkdir(parents=True)
    (mac / "state.vscdb").write_bytes(b"")
    assert CursorAdapter().default_roots() == [mac / "state.vscdb"]


# --- the integration ----------------------------------------------------------------------------


def test_folder_is_the_cursor_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert integration.folder_for_root(tmp_path / "x" / "state.vscdb") == tmp_path / ".cursor"


def test_install_into_no_config_and_uninstall_leaves_nothing(tmp_path: Path) -> None:
    home = tmp_path / ".cursor"
    done = integration.install(home)
    assert any("added the MCP server" in line for line in done)
    data = json.loads((home / "mcp.json").read_text())
    assert data == {"mcpServers": {"cocomem": {"command": "cocomem", "args": ["mcp"]}}}
    assert (home / "skills" / "cocomem" / "SKILL.md").read_text() == skill_text()
    assert integration.is_installed(home)
    assert integration.install(home) == []  # a second run does nothing

    done = integration.uninstall(home)
    assert any("removed the MCP server" in line for line in done)
    assert not (home / "mcp.json").exists() and not (home / "skills" / "cocomem").exists()
    assert not integration.is_installed(home)
    assert integration.uninstall(home) == []


def test_install_keeps_the_users_servers(tmp_path: Path) -> None:
    home = tmp_path / ".cursor"
    home.mkdir()
    original = {"mcpServers": {"other": {"url": "https://x"}}, "extra": 1}
    (home / "mcp.json").write_text(json.dumps(original, indent=4) + "\n")
    integration.install(home)
    data = json.loads((home / "mcp.json").read_text())
    assert data["mcpServers"]["other"] == {"url": "https://x"} and data["extra"] == 1
    assert "cocomem" in data["mcpServers"]
    integration.uninstall(home)
    assert json.loads((home / "mcp.json").read_text()) == original


def test_an_entry_of_the_users_own_is_left_alone(tmp_path: Path) -> None:
    home = tmp_path / ".cursor"
    home.mkdir()
    own = {"mcpServers": {"cocomem": {"command": "/opt/bin/cocomem", "args": ["mcp"]}}}
    (home / "mcp.json").write_text(json.dumps(own))
    done = integration.install(home)
    assert any("left as it is" in line for line in done)
    integration.uninstall(home)
    assert json.loads((home / "mcp.json").read_text()) == own


def test_an_edited_entry_is_not_removed(tmp_path: Path) -> None:
    home = tmp_path / ".cursor"
    integration.install(home)
    data = json.loads((home / "mcp.json").read_text())
    data["mcpServers"]["cocomem"]["env"] = {"A": "1"}
    (home / "mcp.json").write_text(json.dumps(data))
    done = integration.uninstall(home)
    assert any("remove it by hand" in line for line in done)
    assert "cocomem" in json.loads((home / "mcp.json").read_text())["mcpServers"]


@pytest.mark.parametrize("text", ["{not json", "[1, 2]", '{"mcpServers": []}'])
def test_a_config_that_cannot_be_read_is_not_changed(tmp_path: Path, text: str) -> None:
    home = tmp_path / ".cursor"
    home.mkdir()
    (home / "mcp.json").write_text(text)
    with pytest.raises(IntegrationError):
        integration.install(home)
    assert (home / "mcp.json").read_text() == text
    assert not (home / "skills").exists()
    assert not integration.is_installed(home)


def test_a_chat_a_workspace_lists_later_gets_a_new_version(
    cursor: CursorFolder, monkeypatch: pytest.MonkeyPatch
) -> None:
    adapter = CursorAdapter()
    cursor.composer(NEW, [user(B[0], "a")])
    first = adapter.list_sessions(cursor.db)[NEW]
    assert parse(cursor, NEW).cwd is None  # no workspace lists it yet

    reads: list[Path] = []
    real_read = cursor_adapter._read_workspace

    def counting(workspace_dir: Path, stamp: Any) -> Any:
        reads.append(workspace_dir)
        return real_read(workspace_dir, stamp)

    monkeypatch.setattr(cursor_adapter, "_read_workspace", counting)
    cursor.workspace("w1", "/home/dev/widgets", [NEW])
    second = adapter.list_sessions(cursor.db)[NEW]
    assert second != first  # so the pipeline exports it again
    assert parse(cursor, NEW).cwd == "/home/dev/widgets"
    # A workspace whose database did not change is not read again.
    n = len(reads)
    assert adapter.list_sessions(cursor.db)[NEW] == second
    assert len(reads) == n


def test_install_keeps_the_indentation_of_mcp_json(tmp_path: Path) -> None:
    home = tmp_path / ".cursor"
    home.mkdir()
    original = json.dumps({"mcpServers": {"other": {"command": "x"}}}, indent=4) + "\n"
    (home / "mcp.json").write_text(original)
    integration.install(home)
    assert '\n    "mcpServers": {' in (home / "mcp.json").read_text()
    integration.uninstall(home)
    assert (home / "mcp.json").read_text() == original
