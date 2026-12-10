"""Gemini CLI: which files are sessions, what a session parses to, and the integration."""

from __future__ import annotations

import json
import shutil
from pathlib import Path, PurePath
from typing import Any

import pytest

from cocomem import ingest
from cocomem.adapters import adapter_for, read_session_text
from cocomem.adapters.base import DecodeError, iter_lines, read_raw_lines
from cocomem.adapters.gemini_cli import GeminiCliAdapter
from cocomem.integrations import IntegrationError, _files, gemini_cli, target_of
from cocomem.model import (
    OP_EDIT,
    OP_READ,
    OP_WRITE,
    STARTED_BY_AGENT,
    STARTED_BY_USER,
    RawSession,
)
from cocomem.normalize import ECHO_PLACEHOLDER
from cocomem.settings import ExcludeSpec, SourceSpec

FIXTURES = Path(__file__).parent / "fixtures" / "gemini_cli"
MAIN_REL = PurePath("widgets/chats/session-2026-01-02T10-00-aaaaaaaa.jsonl")
SUB_REL = PurePath(
    "widgets/chats/aaaaaaaa-1111-4222-8333-444444444444/bbbbbbbb-1111-4222-8333-444444444444.jsonl"
)
LEGACY_NAME = "session-2025-12-01T09-00-cccccccc.json"
LEGACY_HASH = "5353f1d5476feda20b02e72e3e218ce3c5a19b7aa3bed300cf8cec2aa065bd66"

adapter = GeminiCliAdapter()


@pytest.fixture
def gemini_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A Gemini home with the fixture sessions: ``<GEMINI_CLI_HOME>/.gemini``."""
    home = tmp_path / "gemini-cli-home" / ".gemini"
    shutil.copytree(FIXTURES, home)
    monkeypatch.setenv("GEMINI_CLI_HOME", str(home.parent))
    return home


def _parse(home: Path, rel: PurePath) -> RawSession:
    path = home / "tmp" / rel
    return adapter.parse(rel, path.read_bytes(), path)


# --- files ---------------------------------------------------------------------------------


def test_registry_and_default_root(gemini_home: Path) -> None:
    assert isinstance(adapter_for("gemini-cli"), GeminiCliAdapter)
    assert adapter.default_roots() == [gemini_home / "tmp"]
    assert gemini_cli.folder_for_root(gemini_home / "tmp") == gemini_home
    assert target_of("gemini-cli", str(gemini_home / "tmp")).folder == gemini_home


def test_session_files_and_preference() -> None:
    sid = adapter.session_id
    assert sid(MAIN_REL) == "session-2026-01-02T10-00-aaaaaaaa"
    assert sid(SUB_REL) == "bbbbbbbb-1111-4222-8333-444444444444"
    assert sid(PurePath(f"legacy/chats/{LEGACY_NAME}")) == "session-2025-12-01T09-00-cccccccc"
    assert sid(PurePath("p/chats/session-2026-01-02T10-00-1-aaaaaaaa.jsonl")) is not None
    for not_a_session in (
        "p/logs.json",
        "p/chats/notes.txt",
        "p/chats/session-x.jsonl.unreadable-123",
        "p/chats/session-x.jsonl.tmp-42",
        "p/checkpoints/session-x.json",
        "p/chats/parent/child.json",  # a subagent writes only the log form
    ):
        assert sid(PurePath(not_a_session)) is None, not_a_session
    assert adapter.is_dir_included(PurePath("widgets"))
    assert adapter.is_dir_included(PurePath("widgets/chats"))
    assert adapter.is_dir_included(PurePath("widgets/chats/parent-id"))
    assert not adapter.is_dir_included(PurePath("bin"))
    assert not adapter.is_dir_included(PurePath("widgets/checkpoints"))
    assert not adapter.is_dir_included(PurePath("widgets/chats/a/b"))

    # Both project folders and both forms of a session: the log in the named folder wins.
    forms = [
        PurePath(f"{LEGACY_HASH}/chats/{LEGACY_NAME}"),
        PurePath(f"legacy/chats/{LEGACY_NAME}"),
        PurePath(f"{LEGACY_HASH}/chats/{LEGACY_NAME}l"),
        PurePath(f"legacy/chats/{LEGACY_NAME}l"),
    ]
    assert len({sid(f) for f in forms}) == 1
    assert sorted(forms, key=adapter.preference) == [forms[3], forms[2], forms[1], forms[0]]


# --- the log form --------------------------------------------------------------------------


def test_decode_replays_the_log_into_one_line_per_message(gemini_home: Path) -> None:
    data = (gemini_home / "tmp" / MAIN_REL).read_bytes()
    text = adapter.decode(MAIN_REL, data)
    assert text == adapter.decode(MAIN_REL, data)  # deterministic
    lines = [line.obj for line in iter_lines(text)]
    assert all(obj is not None for obj in lines) and text.endswith(b"\n")
    header, *messages = lines
    assert header is not None
    assert header["sessionId"] == "aaaaaaaa-1111-4222-8333-444444444444"
    assert header["summary"] == "Fix the widget build"  # from a `$set`
    assert header["lastUpdated"] == "2026-01-02T10:00:02.000Z"
    # m2 written twice is one message, in its first place; m5 was rewound away with what
    # came after it; m9 is still being written.
    assert [m["id"] for m in messages if m] == ["m1", "m2", "m3", "m4", "m6", "m7", "m8"]
    m2 = messages[1]
    assert m2 is not None and len(m2["toolCalls"]) == 7
    patched = next(c for c in m2["toolCalls"] if c["id"] == "c5")
    assert "Read 2 files." in json.dumps(patched["result"])  # from a `$patch`
    # `read --raw` reads the same lines, through the registry.
    raw = read_session_text("gemini-cli", str(gemini_home / "tmp" / MAIN_REL))
    assert read_raw_lines(raw, 2, 2)[0][1] == json.dumps(m2, separators=(",", ":"))


def test_parse_a_main_session(gemini_home: Path) -> None:
    raw = _parse(gemini_home, MAIN_REL)
    assert raw.session_id == "aaaaaaaa-1111-4222-8333-444444444444"
    assert raw.cwd == "/home/dev/src/widgets"  # from `.project_root`
    assert raw.title == "Fix the widget build"
    assert raw.model == "gemini-3-pro"
    assert raw.started_by == STARTED_BY_USER and raw.parent_session_id is None
    assert raw.n_unknown_records == 1  # the `hologram` message; `info` is known
    by_seq = {r.seq: r for r in raw.records}
    assert sorted(by_seq) == [1, 2, 3, 4, 7]  # the info and unknown messages give nothing

    assert [(b.kind, b.text) for b in by_seq[1].blocks] == [
        ("prompt", "Why does the widget build fail?")
    ]
    blocks = by_seq[2].blocks
    assert [b.kind for b in blocks[:2]] == ["thinking", "answer"]
    assert blocks[0].text == "Reading the build error\nThe compiler cannot find a header."
    calls = {b.tool_call_id: b for b in blocks if b.kind == "tool_call"}
    results = {b.tool_call_id: b for b in blocks if b.kind == "tool_result"}
    assert list(calls) == ["c1", "c2", "c3", "c4", "c5", "c6", "c7"]
    assert calls["c1"].shell_command == "make build" and calls["c1"].text == "make build"
    assert calls["c1"].file_ops is None
    assert calls["c2"].file_ops == [("src/widget.c", OP_READ)]
    assert calls["c3"].file_ops == [("/home/dev/src/widgets/src/widget.h", OP_WRITE)]
    assert calls["c4"].file_ops == [("/home/dev/src/widgets/Makefile", OP_EDIT)]
    assert calls["c5"].file_ops == [("README.md", OP_READ)]  # the glob is left out
    assert calls["c6"].tool == "mcp_cocomem_search"
    assert results["c1"].text == "error: missing header widget.h" and not results["c1"].is_error
    assert results["c4"].is_error and results["c4"].text == "old_string not found"
    assert results["c7"].is_error and results["c7"].text == ""  # cancelled, no result

    # A slash command: what was typed is the prompt, what was sent is harness text.
    assert [(b.kind, b.text) for b in by_seq[3].blocks] == [
        ("prompt", "/review src"),
        ("injected", "You are a command parser. Parse: /review src"),
    ]


def test_rows_of_a_main_session(gemini_home: Path) -> None:
    path = gemini_home / "tmp" / MAIN_REL
    src = SourceSpec(name="gemini", agent="gemini-cli", root=str(gemini_home / "tmp"))
    rows = ingest.session_rows(MAIN_REL, path, path.read_bytes(), src, ExcludeSpec())
    assert rows is not None
    assert rows.session.agent == "gemini-cli" and rows.session.n_prompts == 3
    assert [t.prompt for t in rows.turns] == [
        "Why does the widget build fail?",
        "/review src",
        "Thanks, ship it",
    ]
    assert [(c.command, c.program, c.ok) for c in rows.commands] == [("make build", "make", 1)]
    touches = {(t.path, t.op, t.ok) for t in rows.file_touches}
    assert touches == {
        ("src/widget.c", "read", 1),
        ("src/widget.h", "write", 1),
        ("Makefile", "edit", 0),
        ("README.md", "read", 1),
    }
    # cocomem's own output is not stored again.
    texts = {e.text for e in rows.events}
    assert ECHO_PLACEHOLDER in texts and "older session text" not in texts


def test_parse_a_subagent_session(gemini_home: Path) -> None:
    raw = _parse(gemini_home, SUB_REL)
    assert raw.session_id == "bbbbbbbb-1111-4222-8333-444444444444"
    assert raw.parent_session_id == "aaaaaaaa-1111-4222-8333-444444444444"
    assert raw.started_by == STARTED_BY_AGENT
    assert raw.cwd == "/home/dev/src/widgets"
    assert [b.kind for r in raw.records for b in r.blocks] == ["task", "answer"]


# --- the document form ---------------------------------------------------------------------


def test_legacy_document_in_a_hashed_and_a_named_folder(gemini_home: Path) -> None:
    hashed = PurePath(f"{LEGACY_HASH}/chats/{LEGACY_NAME}")
    named = PurePath(f"legacy/chats/{LEGACY_NAME}")
    a, b = _parse(gemini_home, hashed), _parse(gemini_home, named)
    assert a == b
    # Neither folder has `.project_root`: the hash is matched against projects.json.
    assert a.cwd == "/home/dev/src/legacy"
    assert a.session_id == "cccccccc-1111-4222-8333-444444444444"
    assert a.started_by is None  # an older file does not say
    text = adapter.decode(named, (gemini_home / "tmp" / named).read_bytes())
    assert [sorted(line.obj or {}) for line in iter_lines(text)][0] == [
        "lastUpdated",
        "projectHash",
        "sessionId",
        "startTime",
    ]
    call = next(b for r in a.records for b in r.blocks if b.kind == "tool_call")
    assert call.tool == "list_directory" and call.file_ops is None

    # Without projects.json the cwd is unknown, and nothing fails.
    (gemini_home / "projects.json").unlink()
    assert _parse(gemini_home, hashed).cwd is None
    assert adapter.parse(hashed, (gemini_home / "tmp" / hashed).read_bytes()).cwd is None


def test_a_document_being_written_cannot_be_decoded(gemini_home: Path) -> None:
    rel = PurePath(f"legacy/chats/{LEGACY_NAME}")
    data = (gemini_home / "tmp" / rel).read_bytes()
    with pytest.raises(DecodeError):
        adapter.decode(rel, data[: len(data) // 2])


def test_odd_content_does_not_raise() -> None:
    rel = PurePath("p/chats/session-2026-01-02T10-00-dddddddd.jsonl")
    lines = [
        {"sessionId": "dddddddd-0000-4000-8000-000000000000", "projectHash": "x"},
        {"id": "a", "type": "user", "content": None},
        {"id": "b", "type": "user", "content": [{"inlineData": {}}, 3, "text part"]},
        {"id": "c", "type": "gemini", "content": {"text": "one part"}, "thoughts": "x"},
        {"id": "d", "type": "gemini", "toolCalls": [None, {"args": "x", "result": 5}]},
        {"$patch": "x"},
        {"$patch": {"id": "zz", "updates": [None, {"id": "c", "content": "patched"}]}},
        {"$patch": {"removeIds": [1, "a"], "orderIds": ["d", 7]}},
        {"$set": {"messages": [None, {"id": "e", "type": "user", "content": "kept"}]}},
        {"$rewindTo": "missing"},
        [1, 2],
        {"id": "f", "type": "user", "content": "after the rewind"},
    ]
    data = "".join(json.dumps(x) + "\n" for x in lines).encode() + b"not json\n"
    raw = adapter.parse(rel, data)
    assert raw.session_id == "dddddddd-0000-4000-8000-000000000000"
    assert [b.text for r in raw.records for b in r.blocks] == ["after the rewind"]
    # Each step on its own.
    cut = "".join(json.dumps(x) + "\n" for x in lines[:8]).encode()
    assert [b.text for r in adapter.parse(rel, cut).records for b in r.blocks] == [
        "text part",
        "patched",
        "{}",
        "",
    ]


def test_a_log_whose_id_is_not_the_file_name_keeps_the_file_name() -> None:
    rel = PurePath("p/chats/session-2026-01-02T10-00-eeeeeeee.jsonl")
    data = json.dumps({"sessionId": "ffffffff-0000-4000-8000-000000000000"}).encode() + b"\n"
    assert adapter.parse(rel, data).session_id == "session-2026-01-02T10-00-eeeeeeee"
    with pytest.raises(ValueError):
        adapter.parse(PurePath("p/notes.json"), b"")


# --- integration ---------------------------------------------------------------------------

SERVER = {"command": "cocomem", "args": ["mcp"]}


def _settings(home: Path) -> Any:
    return json.loads((home / "settings.json").read_text())


def test_install_into_a_home_with_no_settings(tmp_path: Path) -> None:
    home = tmp_path / ".gemini"
    done = gemini_cli.install(home)
    assert len(done) == 2 and gemini_cli.is_installed(home)
    assert _settings(home) == {"mcpServers": {"cocomem": SERVER}}
    assert _files.MD_SECTION in (home / "GEMINI.md").read_text()
    assert gemini_cli.install(home) == []  # safe to run twice
    assert len(gemini_cli.uninstall(home)) == 2
    assert not (home / "settings.json").exists() and not (home / "GEMINI.md").exists()
    assert not gemini_cli.is_installed(home)
    assert gemini_cli.uninstall(home) == []


@pytest.mark.parametrize(
    "text",
    [
        '{\n  "hooks": {\n    "BeforeAgent": []\n  }\n}\n',
        '// settings\n{\n    // theme\n    "theme": "dark", /* x */\n'
        '    "mcpServers": {\n        "other": {"command": "x"} // keep\n    }\n}\n',
        '{\n\t"a": [1, 2],\n\t"mcpServers": {\n\t\t"b": {"url": "http://x/y?a=\\"1\\""}\n\t}\n}',
        "{}",
    ],
)
def test_install_keeps_the_file_and_uninstall_restores_it(tmp_path: Path, text: str) -> None:
    home = tmp_path / ".gemini"
    home.mkdir()
    (home / "settings.json").write_text(text)
    (home / "GEMINI.md").write_text("# Mine\n")
    gemini_cli.install(home)
    after = (home / "settings.json").read_text()
    assert "// keep" in after if "// keep" in text else True
    assert gemini_cli._parse(home / "settings.json", after)["mcpServers"]["cocomem"] == SERVER
    assert gemini_cli.install(home) == []
    gemini_cli.uninstall(home)
    assert (home / "settings.json").read_text() == text
    assert (home / "GEMINI.md").read_text() == "# Mine\n"


def test_install_into_an_empty_server_list(tmp_path: Path) -> None:
    home = tmp_path / ".gemini"
    home.mkdir()
    (home / "settings.json").write_text('{\n  "a": 1,\n  "mcpServers": {}\n}\n')
    gemini_cli.install(home)
    assert _settings(home) == {"a": 1, "mcpServers": {"cocomem": SERVER}}
    gemini_cli.uninstall(home)
    assert _settings(home) == {"a": 1, "mcpServers": {}}


def test_a_users_own_entry_is_left_alone(tmp_path: Path) -> None:
    home = tmp_path / ".gemini"
    home.mkdir()
    own = '{"mcpServers": {"cocomem": {"command": "/opt/cocomem", "args": ["mcp"]}}}'
    (home / "settings.json").write_text(own)
    assert any("left as it is" in line for line in gemini_cli.install(home))
    assert gemini_cli.is_installed(home)
    assert any("remove it by hand" in line for line in gemini_cli.uninstall(home))
    assert (home / "settings.json").read_text() == own


@pytest.mark.parametrize("text", ['{"a": 1,}', "[1]", '{"mcpServers": []}', "{nope"])
def test_settings_that_cannot_be_edited_are_refused(tmp_path: Path, text: str) -> None:
    home = tmp_path / ".gemini"
    home.mkdir()
    (home / "settings.json").write_text(text)
    with pytest.raises(IntegrationError):
        gemini_cli.install(home)
    assert (home / "settings.json").read_text() == text
    assert not (home / "GEMINI.md").exists()
    assert not gemini_cli.is_installed(home)


def test_the_context_file_follows_the_settings(tmp_path: Path) -> None:
    home = tmp_path / ".gemini"
    home.mkdir()
    (home / "settings.json").write_text('{"context": {"fileName": ["AGENTS.md", "CONTEXT.md"]}}')
    gemini_cli.install(home)
    assert _files.MD_SECTION in (home / "AGENTS.md").read_text()
    assert not (home / "GEMINI.md").exists()
    gemini_cli.uninstall(home)
    assert not (home / "AGENTS.md").exists()
    assert _settings(home) == {"context": {"fileName": ["AGENTS.md", "CONTEXT.md"]}}


def _log(*records: dict[str, Any]) -> bytes:
    return b"".join(json.dumps(r).encode() + b"\n" for r in records)


HEADER = {"sessionId": "dddddddd-1111-4222-8333-444444444444", "projectHash": "f" * 64}
MESSAGE = {"id": "m1", "type": "user", "timestamp": "2026-01-02T10:00:00.000Z", "content": "hi"}


def test_cwd_falls_back_to_the_first_directory_of_the_header(tmp_path: Path) -> None:
    rel = PurePath("ffff/chats/session-2026-01-02T10-00-dddddddd.jsonl")
    path = tmp_path / rel  # no .project_root, and no projects.json lists the hash
    data = _log({**HEADER, "directories": ["/home/dev/other", "/x"]}, MESSAGE)
    raw = GeminiCliAdapter().parse(rel, data, path)
    assert raw.cwd == "/home/dev/other"


def test_the_replay_counts_what_it_skips(tmp_path: Path) -> None:
    rel = PurePath("ffff/chats/session-2026-01-02T10-00-dddddddd.jsonl")
    data = _log(HEADER, MESSAGE, {"$future": {"x": 1}}) + b"not json\n\n"
    raw = GeminiCliAdapter().parse(rel, data, tmp_path / rel)
    assert raw.n_bad_lines == 1 and raw.n_unknown_records == 1
    assert [r.seq for r in raw.records] == [1]  # the decoded lines are what seq counts
