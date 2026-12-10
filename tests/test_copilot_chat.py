"""GitHub Copilot Chat in VS Code: reading its chat sessions, and installing into VS Code.

The fixtures are synthetic. ``tests/fixtures/copilot_chat/User`` is a VS Code user folder
with a session in each form: a mutation log (``.jsonl``) with patches, the older whole
document (``.json``), and a session of a window with no folder.
"""

from __future__ import annotations

import json
from pathlib import Path, PurePath

import pytest

from cocomem import adapters, ingest
from cocomem.adapters.base import DecodeError, iter_lines
from cocomem.adapters.copilot_chat import CopilotChatAdapter
from cocomem.discovery import iter_session_files
from cocomem.integrations import IntegrationError
from cocomem.integrations import copilot_chat as integration
from cocomem.model import SessionRows
from cocomem.settings import ExcludeSpec, SourceSpec

ROOT = Path(__file__).parent / "fixtures" / "copilot_chat" / "User"
LOG_ID = "11111111-2222-4333-8444-555555555555"
OLD_ID = "22222222-3333-4444-8555-666666666666"
EMPTY_WINDOW_ID = "33333333-4444-4555-8666-777777777777"
LOG = PurePath(f"workspaceStorage/aaaa1111/chatSessions/{LOG_ID}.jsonl")
OLD = PurePath(f"workspaceStorage/bbbb2222/chatSessions/{OLD_ID}.json")
EMPTY_WINDOW = PurePath(f"globalStorage/emptyWindowChatSessions/{EMPTY_WINDOW_ID}.jsonl")

adapter = CopilotChatAdapter()


def _rows(rel: PurePath, root: Path = ROOT) -> SessionRows:
    path = root / rel
    src = SourceSpec(name="copilot", agent="copilot-chat", root=str(root))
    rows = ingest.session_rows(rel, path, path.read_bytes(), src, ExcludeSpec())
    assert rows is not None
    return rows


def _lines(data: bytes) -> list[dict[str, object]]:
    return [line.obj for line in iter_lines(data) if line.obj is not None]


# --- where the sessions are --------------------------------------------------------------


def test_the_walk_finds_the_chat_sessions_and_nothing_else() -> None:
    found = sorted(iter_session_files(adapter, ROOT))
    assert found == [
        (EMPTY_WINDOW, EMPTY_WINDOW_ID),
        (LOG.with_suffix(".json"), LOG_ID),
        (LOG, LOG_ID),
        (OLD, OLD_ID),
    ]
    assert not adapter.is_dir_included(PurePath("History"))
    assert not adapter.is_dir_included(PurePath("globalStorage/github.copilot-chat"))
    assert not adapter.is_dir_included(PurePath("workspaceStorage/aaaa1111/other"))
    assert adapter.session_id(PurePath("workspaceStorage/aaaa1111/state.vscdb")) is None
    assert adapter.session_id(PurePath(f"chatSessions/{LOG_ID}.jsonl")) is None


def test_the_mutation_log_is_preferred_to_the_older_document() -> None:
    forms = [LOG.with_suffix(".json"), LOG]
    assert min(forms, key=adapter.preference) == LOG


def test_default_roots_are_user_folders_with_chat_sessions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / ".config"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "AppData"))
    assert adapter.default_roots() == []
    from cocomem.adapters import copilot_chat

    stable, insiders = copilot_chat._user_folders()
    (stable / "workspaceStorage" / "abc" / "chatSessions").mkdir(parents=True)
    (insiders / "workspaceStorage" / "abc").mkdir(parents=True)  # no chat sessions
    assert adapter.default_roots() == [stable]


# --- decoding ----------------------------------------------------------------------------


def test_the_mutation_log_is_replayed_into_one_line_per_request() -> None:
    lines = _lines(adapter.decode(LOG, (ROOT / LOG).read_bytes()))
    assert len(lines) == 3
    header, first, second = lines
    assert "requests" not in header
    assert header["customTitle"] == "Retry loop"  # not the line still being written
    assert header["responderUsername"] == "GitHub Copilot"
    assert header["inputState"] == {"attachments": [], "mode": {"id": "agent", "kind": "agent"}}
    assert first["requestId"] == "request_0" and first["modelState"] == {
        "value": 1,
        "completedAt": 1767348090000,
    }
    assert len(first["response"]) == 9  # type: ignore[arg-type]
    # The push with `i` cut the response before it added to it.
    response = second["response"]
    assert isinstance(response, list) and len(response) == 2
    assert response[1] == {"value": "Done.", "isTrusted": False}


def test_raw_lines_are_the_decoded_lines() -> None:
    text = adapters.read_session_text("copilot-chat", str(ROOT / LOG))
    assert text == adapter.decode(LOG, (ROOT / LOG).read_bytes())
    assert text.endswith(b"\n") and text.count(b"\n") == 3


def test_the_older_document_gives_the_same_shape() -> None:
    lines = _lines(adapter.decode(OLD, (ROOT / OLD).read_bytes()))
    assert [line.get("requestId") for line in lines] == [None, "request_a", "request_b"]
    assert lines[0]["sessionId"] == OLD_ID


@pytest.mark.parametrize(
    ("log", "expected"),
    [
        (b"", b""),
        (b'{"kind":1,"k":["a"],"v":1}\n', b""),  # no initial state yet
        (b'{"kind":0,"v":{"requests":[]}', b""),  # its line is not complete
        (b'{"kind":0,"v":[1]}\n', b""),  # not an object
    ],
)
def test_a_log_with_no_state_gives_no_lines(log: bytes, expected: bytes) -> None:
    assert adapter.decode(LOG, log) == expected


def test_replay_follows_javascript_and_skips_what_does_not_apply() -> None:
    entries = [
        {"kind": 0, "v": {"requests": [{"a": 1}], "x": {"y": 1}}},
        {"kind": 1, "k": ["requests", 2], "v": {"a": 3}},  # past the end: a hole
        {"kind": 3, "k": ["requests", 0]},  # deleted in an array: null
        {"kind": 3, "k": ["x", "y"]},
        {"kind": 2, "k": ["new"], "v": [1, 2]},  # pushed onto a missing array
        {"kind": 2, "k": ["new"], "i": 0},  # cut to nothing
        {"kind": 1, "k": ["missing", "deep"], "v": 1},  # no such parent: skipped
        {"kind": 2, "k": ["x"], "v": [1]},  # not an array: replaced by one
        {"kind": 7, "k": ["x"], "v": 1},  # an unknown kind
        {"kind": 1, "k": [], "v": 1},  # the root
    ]
    data = b"".join(json.dumps(e).encode() + b"\n" for e in entries)
    header, *requests = _lines(adapter.decode(LOG, data))
    assert header == {"x": [1], "new": []}
    # A null request is not a JSON object: it is a line, but not a record.
    assert requests == [{"a": 3}]
    text = adapter.decode(LOG, data)
    assert text.split(b"\n")[1:3] == [b"null", b"null"]


def test_a_document_that_is_not_an_object_cannot_be_decoded() -> None:
    with pytest.raises(DecodeError):
        adapter.decode(OLD, b"[1, 2]")
    assert adapter.decode(OLD, b"  ") == b""


# --- parsing -----------------------------------------------------------------------------


def test_a_session_of_the_mutation_log() -> None:
    rows = _rows(LOG)
    session = rows.session
    assert session.session_id == LOG_ID and session.agent == "copilot-chat"
    assert session.cwd == "/home/dev/src/widgets"  # from workspace.json
    assert session.title == "Retry loop"
    assert session.model == "copilot/gpt-4.1"
    assert session.started_by == "user"
    assert session.started_at == "2026-01-02T10:01:00.000Z"
    assert session.n_prompts == 2
    assert session.n_unknown_records == 1  # the part kind from the future
    assert session.raw_path == str(ROOT / LOG)

    kinds = [(e.seq, e.kind, e.tool) for e in rows.events]
    assert kinds == [
        (1, "injected", None),
        (1, "prompt", None),
        (1, "thinking", None),
        (1, "answer", None),
        (1, "tool_call", "copilot_readFile"),
        (1, "tool_result", "copilot_readFile"),
        (1, "tool_call", "run_in_terminal"),
        (1, "tool_result", "run_in_terminal"),
        (1, "file_change", None),
        (1, "tool_call", "mcp__cocomem__search"),
        (1, "tool_result", "mcp__cocomem__search"),
        (1, "answer", None),
        (2, "prompt", None),
        (2, "tool_call", "copilot_applyPatch"),
        (2, "tool_result", "copilot_applyPatch"),
        (2, "answer", None),
    ]
    texts = {(e.seq, e.block): e for e in rows.events}
    injected = texts[(1, 0)].text
    assert injected.startswith("Answer briefly.")
    assert "instructions file /home/dev/.vscode/style.instructions.md" in injected
    assert texts[(1, 2)].text == "The loop checks the wrong flag."
    assert texts[(1, 3)].text == "Let me look at the file."  # streamed parts joined
    assert texts[(1, 7)].is_error == 1 and texts[(1, 7)].call_seq == 1
    assert texts[(1, 10)].text == "[cocomem output omitted]"
    assert [t.turn for t in rows.turns] == [0, 1]
    assert rows.turns[0].answer == "Fixed: the loop now stops after five tries."


def test_tool_calls_give_commands_file_touches_and_no_echoed_links() -> None:
    rows = _rows(LOG)
    assert [(c.command, c.program, c.ok) for c in rows.commands] == [
        ("pytest -x tests/test_client.py", "pytest", 0)
    ]
    touches = sorted((t.seq, t.path, t.op, t.ok) for t in rows.file_touches)
    assert touches == [
        (1, "src/client.py", "edit", 1),  # the edit group
        (1, "src/client.py", "read", 1),
        (2, "src/client.py", "edit", 1),  # the patch
        (2, "tests/test_retry.py", "write", 1),
    ]
    assert rows.links == []  # the PR link was in cocomem's own output


def test_a_session_of_the_older_document() -> None:
    rows = _rows(OLD)
    assert rows.session.cwd is None  # its .code-workspace file is not there
    assert rows.session.model == "copilot/claude-sonnet-4"
    assert [(e.seq, e.kind, e.text) for e in rows.events] == [
        (1, "prompt", "Explain the cache"),
        (1, "answer", "The cache keeps the last 100 entries."),
        (2, "injected", "Summarize this conversation"),  # the editor sent it
        (2, "answer", "Summary: cache size."),
    ]


def test_a_session_of_a_window_with_no_folder() -> None:
    rows = _rows(EMPTY_WINDOW)
    assert rows.session.cwd == "/home/dev/scratch"  # its own working directory
    assert [e.kind for e in rows.events] == ["prompt", "answer"]


def test_the_folder_of_a_multi_root_workspace(tmp_path: Path) -> None:
    folder = tmp_path / "workspaceStorage" / "cccc3333"
    (folder / "chatSessions").mkdir(parents=True)
    workspace = tmp_path / "proj" / "team.code-workspace"
    workspace.parent.mkdir()
    workspace.write_text(json.dumps({"folders": [{"path": "api"}, {"path": "web"}]}))
    (folder / "workspace.json").write_text(json.dumps({"workspace": workspace.as_uri()}))
    rel = PurePath(f"workspaceStorage/cccc3333/chatSessions/{LOG_ID}.json")
    (tmp_path / rel).write_bytes((ROOT / OLD).read_bytes())
    assert _rows(rel, tmp_path).session.cwd == str(tmp_path / "proj" / "api")
    # Without the path, the session still parses.
    raw = adapter.parse(rel, (tmp_path / rel).read_bytes())
    assert raw.cwd is None and raw.records


def test_odd_content_is_skipped_not_raised() -> None:
    state = {
        "requests": [
            {"message": None, "response": "not a list", "timestamp": "soon"},
            {"message": "plain text", "timestamp": -5, "response": [None, 3, {"kind": None}]},
            {
                "message": {"text": " "},
                "variableData": {"variables": [None, {"kind": "promptFile", "value": 3}]},
                "response": [
                    {"kind": "toolInvocationSerialized", "toolId": None, "resultError": {"x": 1}},
                    {"kind": "thinking", "value": None},
                    {"kind": "textEditGroup", "uri": "untitled:Untitled-1"},
                ],
            },
        ]
    }
    data = json.dumps({"kind": 0, "v": state}).encode() + b"\n"
    raw = adapter.parse(LOG, data)
    assert [b.kind for r in raw.records for b in r.blocks] == [
        "prompt",
        "tool_call",
        "tool_result",
    ]
    assert raw.records[0].ts is None
    assert raw.records[1].blocks[1].is_error is True


def test_mcp_tools_are_named_as_in_claude_code() -> None:
    def call(tool_id: str, source: object) -> str | None:
        part = {"kind": "toolInvocationSerialized", "toolId": tool_id, "source": source}
        state = {"requests": [{"message": {"text": "go"}, "response": [part]}]}
        raw = adapter.parse(LOG, json.dumps({"kind": 0, "v": state}).encode() + b"\n")
        return raw.records[0].blocks[1].tool

    mcp = {"type": "mcp", "label": "My Server", "serverLabel": "My Server"}
    assert call("mcp_my_server_lookup", mcp) == "mcp__my_server__lookup"
    assert call("mcp_other_lookup", mcp) == "mcp_other_lookup"  # not its own prefix
    assert call("copilot_readFile", {"type": "internal"}) == "copilot_readFile"


# --- installing into VS Code -------------------------------------------------------------


def test_folder_for_root_is_the_user_folder() -> None:
    assert integration.folder_for_root(ROOT) == ROOT


def test_install_into_a_new_user_folder_and_uninstall_it(tmp_path: Path) -> None:
    user = tmp_path / "User"
    assert not integration.is_installed(user)
    done = integration.install(user)
    assert len(done) == 2
    mcp = json.loads((user / "mcp.json").read_text())
    assert mcp == {"servers": {"cocomem": {"type": "stdio", "command": "cocomem", "args": ["mcp"]}}}
    instructions = (user / "prompts" / "cocomem.instructions.md").read_text()
    assert instructions.startswith("---\ndescription: ") and "applyTo: '**'\n---\n" in instructions
    assert "## Session history (cocomem)" in instructions
    assert integration.is_installed(user)
    assert integration.install(user) == []  # safe to repeat

    assert len(integration.uninstall(user)) == 2
    # The file, its servers and the folder stay: the user may have had them before.
    assert json.loads((user / "mcp.json").read_text()) == {"servers": {}}
    assert not (user / "prompts" / "cocomem.instructions.md").exists()
    assert not integration.is_installed(user)
    assert integration.uninstall(user) == []


def test_uninstall_keeps_an_empty_servers_object_the_user_had(tmp_path: Path) -> None:
    user = tmp_path / "User"
    user.mkdir()
    (user / "mcp.json").write_text('{"servers": {}}\n')
    integration.install(user)
    integration.uninstall(user)
    assert json.loads((user / "mcp.json").read_text()) == {"servers": {}}


def test_install_keeps_the_users_servers_and_uninstall_restores_the_file(tmp_path: Path) -> None:
    user = tmp_path / "User"
    (user / "prompts").mkdir(parents=True)
    (user / "prompts" / "mine.instructions.md").write_text("mine\n")
    original = json.dumps(
        {"servers": {"other": {"type": "http", "url": "https://x"}}, "inputs": []}, indent=4
    )
    original += "\n"
    (user / "mcp.json").write_text(original)
    integration.install(user)
    text = (user / "mcp.json").read_text()
    assert '\n    "servers": {' in text  # its indentation is kept
    assert set(json.loads(text)["servers"]) == {"other", "cocomem"}
    integration.uninstall(user)
    assert (user / "mcp.json").read_text() == original
    assert (user / "prompts" / "mine.instructions.md").read_text() == "mine\n"


def test_an_empty_mcp_json_is_an_empty_configuration(tmp_path: Path) -> None:
    (tmp_path / "mcp.json").write_text("")
    integration.install(tmp_path)
    assert "\t" in (tmp_path / "mcp.json").read_text()  # as VS Code writes it
    assert integration.is_installed(tmp_path)


@pytest.mark.parametrize(
    "text",
    [
        '{\n  // my servers\n  "servers": {}\n}\n',
        '{"servers": {},}\n',
        "[1]\n",
        '{"servers": [1]}\n',
    ],
)
def test_a_configuration_cocomem_cannot_change_safely_is_left_as_it_is(
    tmp_path: Path, text: str
) -> None:
    (tmp_path / "mcp.json").write_text(text)
    with pytest.raises(IntegrationError, match="nothing was changed"):
        integration.install(tmp_path)
    assert (tmp_path / "mcp.json").read_text() == text
    assert not (tmp_path / "prompts").exists()  # no half install
    assert not integration.is_installed(tmp_path)


def test_entries_the_user_changed_are_left_to_the_user(tmp_path: Path) -> None:
    server = {"type": "stdio", "command": "/opt/bin/cocomem", "args": ["mcp"]}
    (tmp_path / "mcp.json").write_text(json.dumps({"servers": {"cocomem": server}}))
    (tmp_path / "prompts").mkdir()
    (tmp_path / "prompts" / "cocomem.instructions.md").write_text("my own words\n")
    done = integration.install(tmp_path)
    assert all("left as it is" in line for line in done) and len(done) == 2
    done = integration.uninstall(tmp_path)
    assert all("by hand" in line for line in done) and len(done) == 2
    assert json.loads((tmp_path / "mcp.json").read_text())["servers"]["cocomem"] == server
    assert (tmp_path / "prompts" / "cocomem.instructions.md").read_text() == "my own words\n"
