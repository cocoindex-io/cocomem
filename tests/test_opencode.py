"""opencode: the adapter over its SQLite database, and the integration into its config."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path, PurePath
from typing import Any

import pytest

from cocomem import adapters, ingest
from cocomem.adapters.base import DatabaseAdapter, iter_lines
from cocomem.adapters.opencode import OpencodeAdapter
from cocomem.integrations import IntegrationError, _files
from cocomem.integrations import opencode as integration
from cocomem.model import (
    KIND_ANSWER,
    KIND_FILE_CHANGE,
    KIND_INJECTED,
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
from cocomem.paths import Paths
from cocomem.settings import ExcludeSpec, SourceSpec
from test_pipeline import Runner, _settings

# The tables as opencode 1.3 creates them (observed), less the indexes.
DDL = """
CREATE TABLE project (
  id text PRIMARY KEY, worktree text NOT NULL, vcs text, name text, icon_url text,
  icon_color text, time_created integer NOT NULL, time_updated integer NOT NULL,
  time_initialized integer, sandboxes text NOT NULL, commands text
);
CREATE TABLE session (
  id text PRIMARY KEY, project_id text NOT NULL, parent_id text, slug text NOT NULL,
  directory text NOT NULL, title text NOT NULL, version text NOT NULL, share_url text,
  summary_additions integer, summary_deletions integer, summary_files integer,
  summary_diffs text, revert text, permission text, time_created integer NOT NULL,
  time_updated integer NOT NULL, time_compacting integer, time_archived integer,
  workspace_id text
);
CREATE TABLE message (
  id text PRIMARY KEY, session_id text NOT NULL, time_created integer NOT NULL,
  time_updated integer NOT NULL, data text NOT NULL
);
CREATE TABLE part (
  id text PRIMARY KEY, message_id text NOT NULL, session_id text NOT NULL,
  time_created integer NOT NULL, time_updated integer NOT NULL, data text NOT NULL
);
"""

CWD = "/home/dev/src/widgets"
T0 = 1_767_348_000_000  # 2026-01-02T10:00:00.000Z


class Db:
    """A synthetic opencode database."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.conn = sqlite3.connect(path, isolation_level=None)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(DDL)
        self.conn.execute(
            "INSERT INTO project VALUES "
            "('prj', ?, 'git', NULL, NULL, NULL, 0, 0, NULL, '[]', NULL)",
            (CWD,),
        )
        self.clock = T0
        self.n = 0

    def tick(self) -> int:
        self.clock += 1000
        return self.clock

    def next_id(self, prefix: str) -> str:
        self.n += 1
        return f"{prefix}_{self.n:06d}"

    def session(self, sid: str, *, parent: str | None = None, title: str = "Fix the widget") -> str:
        t = self.tick()
        self.conn.execute(
            "INSERT INTO session (id, project_id, parent_id, slug, directory, title, version, "
            "time_created, time_updated) VALUES (?, 'prj', ?, 'slug', ?, ?, '1.3.13', ?, ?)",
            (sid, parent, CWD, title, t, t),
        )
        return sid

    def message(self, sid: str, role: str, **data: Any) -> str:
        mid = self.next_id("msg")
        t = self.tick()
        body: dict[str, Any] = {"role": role, "time": {"created": t}}
        if role == "assistant":
            body |= {
                "modelID": "big-model",
                "providerID": "acme",
                "agent": "build",
                "path": {"cwd": CWD, "root": CWD},
            }
        body |= data
        self.conn.execute(
            "INSERT INTO message VALUES (?, ?, ?, ?, ?)", (mid, sid, t, t, json.dumps(body))
        )
        return mid

    def part(self, sid: str, mid: str, **data: Any) -> str:
        pid = self.next_id("prt")
        t = self.tick()
        self.conn.execute(
            "INSERT INTO part VALUES (?, ?, ?, ?, ?, ?)", (pid, mid, sid, t, t, json.dumps(data))
        )
        return pid

    def tool(self, sid: str, mid: str, tool: str, call_id: str, inp: dict[str, Any], **state: Any):
        state = {
            "status": "completed",
            "input": inp,
            "output": "ok",
            "title": "",
            "metadata": {},
        } | state
        return self.part(sid, mid, type="tool", tool=tool, callID=call_id, state=state)


@pytest.fixture
def db(tmp_path: Path) -> Db:
    return Db(tmp_path / "opencode.db")


def _full_session(db: Db, sid: str = "ses_main") -> str:
    db.session(sid)
    user = db.message(sid, "user")
    db.part(sid, user, type="text", text="please fix the widget")
    db.part(
        sid, user, type="text", text="<system-reminder>be brief</system-reminder>", synthetic=True
    )
    db.part(sid, user, type="file", mime="text/plain", url="file:///x", filename="x")
    step = db.message(sid, "assistant")
    db.part(sid, step, type="step-start", snapshot="abc")
    db.part(sid, step, type="reasoning", text="thinking it over", time={"start": 1})
    db.part(sid, step, type="text", text="I will look")
    db.tool(sid, step, "read", "c1", {"filePath": f"{CWD}/a.py"})
    db.tool(sid, step, "edit", "c2", {"filePath": "b.py", "oldString": "x", "newString": "y"})
    db.tool(sid, step, "write", "c3", {"filePath": f"{CWD}/c.py", "content": "z"})
    db.tool(sid, step, "bash", "c4", {"command": "make test", "description": "run"})
    db.tool(sid, step, "bash", "c5", {"command": "false"}, status="error", error="exit 1")
    db.tool(
        sid,
        step,
        "apply_patch",
        "c6",
        {"patchText": "*** Begin Patch\n*** Add File: d.py\n+x\n*** End Patch"},
        metadata={"files": [{"filePath": f"{CWD}/d.py", "type": "add"}]},
    )
    db.tool(sid, step, "cocomem_search", "c7", {"query": "widget"}, output="older text")
    db.tool(sid, step, "grep", "c8", {"pattern": "x"}, status="running", time={"start": 1})
    db.part(sid, step, type="patch", hash="h", files=[f"{CWD}/c.py", f"{CWD}/e.py"])
    db.part(sid, step, type="step-finish", reason="stop", cost=0, tokens={})
    compact = db.message(sid, "user")
    db.part(sid, compact, type="compaction", auto=True)
    summary = db.message(sid, "assistant", summary=True, agent="compaction")
    db.part(sid, summary, type="text", text="the summary so far")
    return sid


def _parse(db: Db, sid: str) -> Any:
    data = OpencodeAdapter().export_session(db.path, sid)
    assert data is not None
    return OpencodeAdapter().parse(PurePath(sid), data, db.path)


# --- the adapter ---------------------------------------------------------------------------


def test_is_a_database_adapter_in_the_registry() -> None:
    assert isinstance(adapters.adapter_for("opencode"), OpencodeAdapter)
    assert isinstance(OpencodeAdapter(), DatabaseAdapter)


def test_default_roots(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    assert OpencodeAdapter().default_roots() == []
    folder = tmp_path / "opencode"
    folder.mkdir()
    for name in ("opencode-dev.db", "opencode.db", "opencode.db-wal", "other.db"):
        (folder / name).write_bytes(b"")
    assert OpencodeAdapter().default_roots() == [folder / "opencode.db", folder / "opencode-dev.db"]


def test_export_is_ordered_json_lines(db: Db) -> None:
    sid = _full_session(db)
    data = OpencodeAdapter().export_session(db.path, sid)
    assert data is not None and data.endswith(b"\n")
    lines = [line.obj for line in iter_lines(data)]
    assert all(obj is not None for obj in lines)
    assert lines[0] is not None and lines[0]["type"] == "session"
    assert lines[0]["session"]["directory"] == CWD
    assert lines[0]["session"]["project_worktree"] == CWD
    types = [obj["type"] for obj in lines if obj is not None]
    assert types[1] == "message" and types.count("message") == 4
    # Each part follows its own message.
    current = None
    for obj in lines[1:]:
        assert obj is not None
        if obj["type"] == "message":
            current = obj["id"]
        else:
            assert obj["message_id"] == current
    # Stable: the same rows give the same bytes.
    assert OpencodeAdapter().export_session(db.path, sid) == data
    assert OpencodeAdapter().export_session(db.path, "ses_missing") is None


def test_parse_every_part_type(db: Db) -> None:
    raw = _parse(db, _full_session(db))
    assert raw.session_id == "ses_main"
    assert raw.cwd == CWD and raw.title == "Fix the widget" and raw.model == "big-model"
    assert raw.started_by == STARTED_BY_USER and raw.parent_session_id is None
    assert raw.agent_name is None and raw.n_unknown_records == 0
    blocks = [b for record in raw.records for b in record.blocks]
    kinds = [b.kind for b in blocks]
    assert kinds[:4] == [KIND_PROMPT, KIND_INJECTED, KIND_THINKING, KIND_ANSWER]
    assert kinds.count(KIND_TOOL_CALL) == 8 and kinds.count(KIND_TOOL_RESULT) == 7
    assert kinds[-1] == KIND_SUMMARY
    calls = {b.tool_call_id: b for b in blocks if b.kind == KIND_TOOL_CALL}
    assert calls["c1"].file_ops == [(f"{CWD}/a.py", OP_READ)]
    assert calls["c2"].file_ops == [("b.py", OP_EDIT)] and calls["c2"].text == "b.py\ny"
    assert calls["c3"].file_ops == [(f"{CWD}/c.py", OP_WRITE)]
    assert calls["c4"].shell_command == "make test" and calls["c4"].text == "make test"
    assert calls["c6"].file_ops == [(f"{CWD}/d.py", OP_WRITE)]
    assert calls["c8"].file_ops is None and calls["c8"].shell_command is None
    failed = [b for b in blocks if b.kind == KIND_TOOL_RESULT and b.tool_call_id == "c5"]
    assert failed[0].is_error and failed[0].text == "exit 1"
    # The step ran shell commands: the patch's files that no file tool named are credited
    # to the last of them, as files that command changed.
    shell_results = {b.tool_call_id: b.shell_changes for b in blocks if b.shell_changes}
    assert shell_results == {"c5": [(f"{CWD}/e.py", OP_EDIT)]}
    assert KIND_FILE_CHANGE not in kinds
    # Every record has the time of its row.
    assert raw.records[0].ts == "2026-01-02T10:00:03.000Z"


def test_rows_of_a_session(db: Db) -> None:
    sid = _full_session(db)
    data = OpencodeAdapter().export_session(db.path, sid)
    assert data is not None
    src = SourceSpec(name="opencode", agent="opencode", root=str(db.path))
    raw_path = adapters.database_raw_path(db.path, sid)
    rows = ingest.session_rows(PurePath(sid), db.path, data, src, ExcludeSpec(), raw_path)
    assert rows is not None
    assert rows.session.raw_path == raw_path and rows.session.raw_compressed == 0
    assert rows.session.agent == "opencode" and rows.session.n_prompts == 1
    assert [c.command for c in rows.commands] == ["make test", "false"]
    assert [c.ok for c in rows.commands] == [1, 0]
    touched = {(t.path, t.op) for t in rows.file_touches}
    assert touched == {
        ("a.py", OP_READ),
        ("b.py", OP_EDIT),
        ("c.py", OP_WRITE),
        ("d.py", OP_WRITE),
        ("e.py", OP_EDIT),
    }
    # cocomem's own output is not stored again.
    echo = [e for e in rows.events if e.kind == KIND_TOOL_RESULT and e.text == "older text"]
    assert echo == []


def test_a_shell_command_fails_by_its_exit_code(db: Db) -> None:
    sid = db.session("ses_x")
    db.part(sid, db.message(sid, "user"), type="text", text="run the tests")
    step = db.message(sid, "assistant")
    # opencode completes the call whatever the command's exit code is.
    for call_id, command, metadata in (
        ("x1", "make build", {"exit": 0}),
        ("x2", "make test", {"exit": 2}),
        ("x3", "make serve", {"exit": None}),  # stopped: it has no exit code
        ("x4", "make lint", {}),
    ):
        db.tool(sid, step, "bash", call_id, {"command": command}, metadata=metadata)
    db.tool(sid, step, "acme_run", "x5", {}, metadata={"exit": 1})  # not the shell tool
    data = OpencodeAdapter().export_session(db.path, sid)
    assert data is not None
    src = SourceSpec(name="opencode", agent="opencode", root=str(db.path))
    rows = ingest.session_rows(PurePath(sid), db.path, data, src, ExcludeSpec())
    assert rows is not None
    assert [(c.command, c.ok) for c in rows.commands] == [
        ("make build", 1),
        ("make test", 0),
        ("make serve", 1),
        ("make lint", 1),
    ]
    assert [e.is_error for e in rows.events if e.kind == KIND_TOOL_RESULT] == [0, 1, 0, 0, 0]


def test_a_patch_without_a_shell_command_changes_nothing(db: Db) -> None:
    sid = db.session("ses_p")
    db.part(sid, db.message(sid, "user"), type="text", text="look")
    step = db.message(sid, "assistant")
    db.tool(sid, step, "read", "r1", {"filePath": f"{CWD}/a.py"})
    db.part(sid, step, type="patch", hash="h", files=[f"{CWD}/other.py"])
    raw = _parse(db, sid)
    assert KIND_FILE_CHANGE not in [b.kind for r in raw.records for b in r.blocks]


def test_patch_text_and_moves(db: Db) -> None:
    sid = db.session("ses_m")
    step = db.message(sid, "assistant")
    patch = (
        "*** Begin Patch\n*** Update File: a.py\n@@\n-x\n+y\n*** Delete File: b.py\n"
        "*** Update File: c.py\n*** Move to: d.py\n*** End Patch"
    )
    db.tool(sid, step, "apply_patch", "p1", {"patchText": patch})
    db.tool(
        sid,
        step,
        "apply_patch",
        "p2",
        {"patchText": "x"},
        metadata={"files": [{"filePath": "/w/e.py", "type": "move", "movePath": "/w/f.py"}]},
    )
    raw = _parse(db, sid)
    calls = [b for r in raw.records for b in r.blocks if b.kind == KIND_TOOL_CALL]
    assert calls[0].file_ops == [
        ("a.py", OP_EDIT),
        ("b.py", OP_DELETE),
        ("c.py", OP_DELETE),
        ("d.py", OP_WRITE),
    ]
    assert calls[1].file_ops == [("/w/e.py", OP_DELETE), ("/w/f.py", OP_WRITE)]


def test_subagent_session(db: Db) -> None:
    db.session("ses_parent")
    sid = db.session(
        "ses_child", parent="ses_parent", title="Child session - 2026-01-02T10:00:00.000Z"
    )
    db.part(sid, db.message(sid, "user"), type="text", text="find the config loader")
    step = db.message(sid, "assistant", agent="explore")
    db.part(sid, step, type="text", text="found it")
    raw = _parse(db, sid)
    assert raw.parent_session_id == "ses_parent" and raw.started_by == STARTED_BY_AGENT
    assert raw.agent_name == "explore" and raw.title is None
    assert [b.kind for r in raw.records for b in r.blocks] == [KIND_TASK, KIND_ANSWER]


def test_odd_content_does_not_raise(db: Db) -> None:
    sid = db.session("ses_odd")
    mid = db.message(sid, "user")
    db.part(sid, mid, type="text", text="")
    db.part(sid, mid, type="brand-new-part")
    db.conn.execute("INSERT INTO part VALUES ('prt_bad', ?, ?, 1, 1, 'not json')", (mid, sid))
    db.conn.execute(
        "INSERT INTO message VALUES ('msg_bad', ?, 9e15, 9e15, '{\"role\": \"system\"}')", (sid,)
    )
    step = db.message(sid, "assistant")
    db.part(sid, step, type="tool", tool="bash", callID="x", state="nonsense")
    raw = _parse(db, sid)
    assert raw.n_unknown_records == 3  # the new part type, the text that is not JSON, the role
    calls = [b for r in raw.records for b in r.blocks]
    assert [b.kind for b in calls] == [KIND_TOOL_CALL] and calls[0].shell_command is None


def test_versions_change_with_the_session(db: Db) -> None:
    adapter = OpencodeAdapter()
    assert adapter.list_sessions(db.path) == {}
    sid = db.session("ses_v")
    first = adapter.list_sessions(db.path)
    assert set(first) == {sid}
    mid = db.message(sid, "user")
    second = adapter.list_sessions(db.path)
    pid = db.part(sid, mid, type="text", text="hello")
    third = adapter.list_sessions(db.path)
    db.conn.execute("UPDATE part SET time_updated = time_updated + 5 WHERE id = ?", (pid,))
    fourth = adapter.list_sessions(db.path)
    db.conn.execute("DELETE FROM part WHERE id = ?", (pid,))
    fifth = adapter.list_sessions(db.path)
    versions = [v[sid] for v in (first, second, third, fourth)]
    assert len(set(versions)) == 4
    # With the part gone the session is what it was before the part came, and so is its
    # export: the same version is right.
    assert fifth == second
    assert adapter.list_sessions(db.path) == fifth  # nothing changed


def test_read_raw_lines_from_the_database(db: Db) -> None:
    sid = _full_session(db)
    raw_path = adapters.database_raw_path(db.path, sid)
    assert adapters.read_session_text("opencode", raw_path) == OpencodeAdapter().export_session(
        db.path, sid
    )
    with pytest.raises(FileNotFoundError):
        adapters.read_session_text("opencode", adapters.database_raw_path(db.path, "ses_none"))
    with pytest.raises(FileNotFoundError):
        adapters.read_session_text(
            "opencode", adapters.database_raw_path(db.path.parent / "x.db", sid)
        )


async def test_pipeline_follows_the_database(cocomem_home: Paths, db: Db) -> None:
    sid = db.session("ses_live")
    db.part(sid, db.message(sid, "user"), type="text", text="alphaword please")
    async with Runner(cocomem_home, _settings(("opencode", "opencode", db.path))) as r:
        assert r.q("select count(*) from sessions")[0][0] == 1
        assert r.q("select raw_path from sessions")[0][0] == f"{db.path}#{sid}"
        step = db.message(sid, "assistant")
        db.part(sid, step, type="text", text="betaword done")
        await r.until("select count(*) from events_fts where events_fts match 'betaword'", 1)
        other = db.session("ses_other")
        db.part(other, db.message(other, "user"), type="text", text="gammaword")
        await r.until("select count(*) from sessions", 2)
        db.conn.execute("DELETE FROM part WHERE session_id = ?", (sid,))
        db.conn.execute("DELETE FROM message WHERE session_id = ?", (sid,))
        db.conn.execute("DELETE FROM session WHERE id = ?", (sid,))
        await r.until(f"select count(*) from events where session_id = '{sid}'", 0)
        await r.until("select count(*) from sessions", 1)


# --- the integration -----------------------------------------------------------------------


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    return tmp_path / "xdg" / "opencode"


def test_folder_follows_xdg(config: Path) -> None:
    assert integration.folder_for_root(Path("/any/opencode.db")) == config


def test_install_into_no_config_and_uninstall(config: Path) -> None:
    assert not integration.is_installed(config)
    done = integration.install(config)
    assert len(done) == 2
    data = json.loads((config / "opencode.json").read_text())
    assert data == {
        "mcp": {"cocomem": {"type": "local", "command": ["cocomem", "mcp"], "enabled": True}},
        "instructions": [str(config / "cocomem.md")],
    }
    assert _files.INSTRUCTIONS in (config / "cocomem.md").read_text()
    assert integration.is_installed(config)
    assert integration.install(config) == []  # twice is once
    integration.uninstall(config)
    assert list(config.iterdir()) == []
    assert not integration.is_installed(config)


def test_install_keeps_the_users_config(config: Path) -> None:
    config.mkdir(parents=True)
    before = {
        "$schema": "https://opencode.ai/config.json",
        "mcp": {"other": {"type": "remote", "url": "https://x"}},
        "instructions": ["CONTRIBUTING.md"],
        "theme": "dark",
    }
    text = json.dumps(before, indent=4) + "\n"
    (config / "opencode.json").write_text(text)
    integration.install(config)
    data = json.loads((config / "opencode.json").read_text())
    assert data["mcp"]["other"] == before["mcp"]["other"] and "cocomem" in data["mcp"]
    assert data["instructions"] == ["CONTRIBUTING.md", str(config / "cocomem.md")]
    assert (config / "opencode.json").read_text().startswith('{\n    "$schema"')
    integration.uninstall(config)
    assert (config / "opencode.json").read_text() == text


def test_install_uses_the_file_opencode_reads(config: Path) -> None:
    config.mkdir(parents=True)
    (config / "opencode.json").write_text("{}\n")
    (config / "opencode.jsonc").write_text('{"theme": "dark"}\n')
    integration.install(config)
    assert "cocomem" in json.loads((config / "opencode.jsonc").read_text())["mcp"]
    assert (config / "opencode.json").read_text() == "{}\n"


def test_config_with_comments_is_not_changed(config: Path) -> None:
    config.mkdir(parents=True)
    text = '{\n  // my theme\n  "theme": "dark", // "url": "http://x"\n}\n'
    (config / "opencode.jsonc").write_text(text)
    with pytest.raises(IntegrationError, match="comments"):
        integration.install(config)
    assert (config / "opencode.jsonc").read_text() == text
    assert not (config / "cocomem.md").exists()
    # An entry the user added by hand counts, comments or not.
    (config / "opencode.jsonc").write_text(
        '{\n  // mine\n  "mcp": {"cocomem": {"type": "local", "command": ["cocomem", "mcp"]}},\n}\n'
    )
    assert integration.is_installed(config)


def test_config_that_is_not_json_is_refused(config: Path) -> None:
    config.mkdir(parents=True)
    (config / "opencode.json").write_text("{not json")
    with pytest.raises(IntegrationError, match="not valid JSON"):
        integration.install(config)
    (config / "opencode.json").write_text('["a list"]')
    with pytest.raises(IntegrationError, match="JSON object"):
        integration.install(config)
    (config / "opencode.json").write_text('{"mcp": []}')
    with pytest.raises(IntegrationError, match="not an object"):
        integration.install(config)


def test_uninstall_leaves_an_edited_entry(config: Path) -> None:
    integration.install(config)
    path = config / "opencode.json"
    data = json.loads(path.read_text())
    data["mcp"]["cocomem"]["enabled"] = False
    path.write_text(json.dumps(data))
    done = integration.uninstall(config)
    assert any("edited" in line for line in done)
    assert "cocomem" in json.loads(path.read_text())["mcp"]
    assert "instructions" not in json.loads(path.read_text())
    assert not (config / "cocomem.md").exists()


def test_a_git_command_that_changed_files_gives_no_edits(db: Db) -> None:
    sid = db.session("ses_g")
    db.part(sid, db.message(sid, "user"), type="text", text="switch to main")
    step = db.message(sid, "assistant")
    db.tool(sid, step, "edit", "e1", {"filePath": "x.py", "oldString": "a", "newString": "b"})
    db.tool(sid, step, "bash", "g1", {"command": "git checkout main"})
    db.part(sid, step, type="patch", hash="h", files=[f"{CWD}/x.py", f"{CWD}/y.py"])
    data = OpencodeAdapter().export_session(db.path, sid)
    assert data is not None
    src = SourceSpec(name="opencode", agent="opencode", root=str(db.path))
    rows = ingest.session_rows(PurePath(sid), db.path, data, src, ExcludeSpec())
    assert rows is not None
    # x.py, named by the edit tool with a relative path, is not counted again from the patch;
    # y.py came from the checkout, so it is not an edit.
    assert sorted((t.path, t.op, t.via) for t in rows.file_touches) == [
        ("x.py", OP_EDIT, "tool"),
        ("y.py", OP_EDIT, "git"),
    ]
    assert [t.n_files_edited for t in rows.turns] == [1]


def test_export_of_an_older_schema_takes_the_columns_it_has(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE session (id TEXT PRIMARY KEY, directory TEXT, title TEXT, "
        "time_created INTEGER, time_updated INTEGER, summary_diffs TEXT);"
        "CREATE TABLE message (id TEXT, session_id TEXT, time_created INTEGER, "
        "time_updated INTEGER, data TEXT);"
        "CREATE TABLE part (id TEXT, message_id TEXT, session_id TEXT, time_created INTEGER, "
        "time_updated INTEGER, data TEXT);"
        "INSERT INTO session VALUES ('ses_old', '/repo', 't', 1, 2, 'bulky');"
    )
    conn.commit()
    conn.close()
    data = OpencodeAdapter().export_session(path, "ses_old")
    assert data is not None
    header = json.loads(data.splitlines()[0])["session"]
    assert header == {
        "id": "ses_old",
        "directory": "/repo",
        "title": "t",
        "time_created": 1,
        "time_updated": 2,
    }
