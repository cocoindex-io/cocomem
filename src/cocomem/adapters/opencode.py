"""The opencode adapter.

opencode keeps every session in one SQLite database, ``opencode.db`` in its data folder
(``$XDG_DATA_HOME/opencode``, by default ``~/.local/share/opencode`` on macOS too). A
release channel other than ``latest`` and ``beta`` writes ``opencode-<channel>.db`` next to
it. A source root is one such database file.

The tables ``session``, ``message`` and ``part`` hold a session, its messages and the parts
of each message; ``message.data`` and ``part.data`` are JSON. A session is exported as JSON
Lines: the session row first, then each message followed by its parts, in the order
opencode itself reads them. ``seq`` counts those lines.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path, PurePath
from typing import Any

from cocomem.adapters.base import (
    epoch_ms_to_iso,
    iter_records,
    jsonl,
    open_database,
    parse_json,
    typed_text_kind,
)
from cocomem.model import (
    KIND_ANSWER,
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
    RawBlock,
    RawRecord,
    RawSession,
)

_DB_NAME_RE = re.compile(r"opencode(?:-[A-Za-z0-9._-]+)?\.db")

# The columns of a session row that the export holds. Diffs, the revert state and the
# permission rules are left out: they are large, and they say nothing of the conversation.
_SESSION_COLUMNS = (
    "id",
    "project_id",
    "workspace_id",
    "parent_id",
    "slug",
    "directory",
    "title",
    "version",
    "share_url",
    "time_created",
    "time_updated",
    "time_compacting",
    "time_archived",
)

# Part types that carry nothing cocomem stores.
_KNOWN_UNUSED_PARTS = frozenset(
    {"step-start", "step-finish", "snapshot", "agent", "retry", "compaction", "file"}
)
_KNOWN_PARTS = _KNOWN_UNUSED_PARTS | {"text", "reasoning", "tool", "patch", "subtask"}

# The title opencode gives a session until it has a real one.
_DEFAULT_TITLE_RE = re.compile(
    r"(?:New session - |Child session - )\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z"
)

_FILE_TOOL_OPS = {"read": OP_READ, "edit": OP_EDIT, "multiedit": OP_EDIT, "write": OP_WRITE}
_PATCH_TOOLS = ("apply_patch", "patch")
_PATCH_CHANGE_OPS = {"add": OP_WRITE, "update": OP_EDIT, "delete": OP_DELETE}
_PATCH_HEADER_RE = re.compile(
    r"^\*\*\* (Add|Update|Delete) File: (.+?)\s*$|^\*\*\* Move to: (.+?)\s*$", re.MULTILINE
)


def data_home() -> Path:
    """opencode's data folder. opencode uses the XDG folders on every platform."""
    xdg = os.environ.get("XDG_DATA_HOME")
    base = Path(xdg) if xdg and os.path.isabs(xdg) else Path.home() / ".local" / "share"
    return base / "opencode"


class OpencodeAdapter:
    agent = "opencode"

    def default_roots(self) -> list[Path]:
        folder = data_home()
        try:
            names = sorted(entry.name for entry in os.scandir(folder) if entry.is_file())
        except OSError:
            return []
        # opencode.db first: the database of the release channel most people run.
        names.sort(key=lambda name: name != "opencode.db")
        return [folder / name for name in names if _DB_NAME_RE.fullmatch(name)]

    def list_sessions(self, db: Path) -> dict[str, str]:
        conn = open_database(db)
        try:
            counts: dict[str, dict[str, tuple[int, int]]] = {"message": {}, "part": {}}
            for table, by_session in counts.items():
                # One pass over each table. A message or part that was added, removed or
                # updated changes the count or the latest time of its session.
                for row in conn.execute(
                    f"SELECT session_id, count(*), max(time_updated) FROM {table} "
                    "GROUP BY session_id"
                ):
                    by_session[row[0]] = (row[1], row[2] or 0)
            out: dict[str, str] = {}
            for row in conn.execute("SELECT id, time_updated FROM session"):
                session_id = row[0]
                n_messages, messages_at = counts["message"].get(session_id, (0, 0))
                n_parts, parts_at = counts["part"].get(session_id, (0, 0))
                out[session_id] = f"{row[1]}:{n_messages}:{messages_at}:{n_parts}:{parts_at}"
            return out
        finally:
            conn.close()

    def export_session(self, db: Path, session_id: str) -> bytes | None:
        conn = open_database(db)
        try:
            return _export(conn, session_id)
        finally:
            conn.close()

    def decode(self, rel_path: PurePath, data: bytes) -> bytes:
        return data

    def parse(self, rel_path: PurePath, data: bytes, path: Path | None = None) -> RawSession:
        raw = RawSession(session_id=rel_path.name)
        typed_kind = KIND_PROMPT
        roles: dict[str, str] = {}  # message id -> role
        summaries: set[str] = set()  # ids of messages that hold a compaction summary
        steps: dict[str, _Step] = {}  # by assistant message id
        directory: str | None = None
        title: str | None = None
        message_cwd: str | None = None
        assistant_agent: str | None = None

        for seq, obj in iter_records(data, raw):
            line_type = obj.get("type")
            if line_type == "session":
                session = _dict(obj.get("session"))
                raw.session_id = _str(session.get("id")) or raw.session_id
                raw.parent_session_id = _str(session.get("parent_id"))
                directory = _str(session.get("directory"))
                title = _str(session.get("title"))
                if raw.parent_session_id is not None:
                    raw.started_by = STARTED_BY_AGENT
                    typed_kind = KIND_TASK
                continue
            if line_type == "message":
                message = _dict(obj.get("data"))
                message_id = _str(obj.get("id")) or ""
                role = _str(message.get("role"))
                if role is None:
                    raw.n_unknown_records += 1
                    continue
                roles[message_id] = role
                if role == "assistant":
                    if message.get("summary") is True:
                        summaries.add(message_id)
                    if raw.model is None:
                        raw.model = _str(message.get("modelID"))
                    if assistant_agent is None:
                        assistant_agent = _str(message.get("agent"))
                    if message_cwd is None:
                        message_cwd = _str(_dict(message.get("path")).get("cwd"))
                elif role != "user":
                    raw.n_unknown_records += 1
                continue
            if line_type != "part":
                raw.n_unknown_records += 1
                continue

            part = _dict(obj.get("data"))
            message_id = _str(obj.get("message_id")) or ""
            part_type = _str(part.get("type"))
            if part_type not in _KNOWN_PARTS:
                raw.n_unknown_records += 1
                continue
            role = roles.get(message_id)
            if role == "user":
                blocks = _user_part_blocks(part, typed_kind)
                if raw.started_by is None and any(b.kind == KIND_PROMPT for b in blocks):
                    raw.started_by = STARTED_BY_USER
            elif role == "assistant":
                step = steps.setdefault(message_id, _Step(directory))
                if part_type == "patch":
                    _add_patch(part, step)
                    blocks = []
                else:
                    blocks = _assistant_part_blocks(part, summary=message_id in summaries)
                    step.add(blocks)
            else:
                blocks = []  # a part of a message the export does not hold
            if blocks:
                raw.records.append(
                    RawRecord(seq=seq, ts=epoch_ms_to_iso(obj.get("time_created")), blocks=blocks)
                )

        raw.cwd = directory or message_cwd
        if title is not None and not _DEFAULT_TITLE_RE.fullmatch(title):
            raw.title = title
        if raw.parent_session_id is not None:
            # A subagent session runs as a named agent ("general", "explore", ...).
            raw.agent_name = assistant_agent
        return raw


# --- export ------------------------------------------------------------------------------


def _export(conn: sqlite3.Connection, session_id: str) -> bytes | None:
    # An older database may lack some of the columns: take those of them it has.
    have = _columns(conn, "session")
    columns = [f"s.{c}" for c in _SESSION_COLUMNS if c in have]
    project = _columns(conn, "project")
    if "project_id" in have and {"id", "worktree", "vcs"} <= project:
        columns += ["p.worktree AS project_worktree", "p.vcs AS project_vcs"]
        join = "LEFT JOIN project p ON p.id = s.project_id"
    else:
        join = ""
    session = conn.execute(
        f"SELECT {', '.join(columns)} FROM session s {join} WHERE s.id = ?", (session_id,)
    ).fetchone()
    if session is None:
        return None
    header = {key: session[key] for key in session.keys()}  # noqa: SIM118 - a sqlite3.Row
    return jsonl([{"type": "session", "session": header}, *_message_lines(conn, session_id)])


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    """The columns of a table; none when there is no such table."""
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


def _message_lines(conn: sqlite3.Connection, session_id: str) -> Iterator[dict[str, Any]]:
    """Each message, in order, followed by its parts: the order opencode reads them in."""
    parts: dict[str, list[sqlite3.Row]] = {}
    for row in conn.execute(
        "SELECT id, message_id, time_created, time_updated, data FROM part "
        "WHERE session_id = ? ORDER BY message_id, id",
        (session_id,),
    ):
        parts.setdefault(row["message_id"], []).append(row)
    for message in conn.execute(
        "SELECT id, time_created, time_updated, data FROM message "
        "WHERE session_id = ? ORDER BY time_created, id",
        (session_id,),
    ):
        yield {
            "type": "message",
            "id": message["id"],
            "time_created": message["time_created"],
            "time_updated": message["time_updated"],
            "data": _json_value(message["data"]),
        }
        for part in parts.get(message["id"], ()):
            yield {
                "type": "part",
                "id": part["id"],
                "message_id": part["message_id"],
                "time_created": part["time_created"],
                "time_updated": part["time_updated"],
                "data": _json_value(part["data"]),
            }


def _json_value(text: object) -> Any:
    """A JSON column's value; the text itself when it is not JSON."""
    if not isinstance(text, str):
        return text
    value = parse_json(text)
    return text if value is None else value


# --- parts -------------------------------------------------------------------------------


def _user_part_blocks(part: dict[str, Any], typed_kind: str) -> list[RawBlock]:
    part_type = part.get("type")
    if part_type == "text":
        text = _str(part.get("text"))
        if text is None or not text.strip():
            return []
        # opencode marks the text it adds itself (reminders, the output of a command it
        # ran for the user, file contents it read in) as synthetic.
        if part.get("synthetic") is True or part.get("ignored") is True:
            return [RawBlock(kind=KIND_INJECTED, text=text)]
        return [RawBlock(kind=typed_text_kind(text, typed_kind), text=text)]
    if part_type == "subtask":
        # A command that runs a subagent: its brief is in the child session as its task.
        texts = [_str(part.get(key)) for key in ("description", "prompt")]
        text = "\n".join(t for t in texts if t)
        agent = _str(part.get("agent"))
        if text and agent:
            text = f"subtask for {agent}: {text}"
        return [RawBlock(kind=KIND_INJECTED, text=text)] if text else []
    return []


def _assistant_part_blocks(part: dict[str, Any], *, summary: bool) -> list[RawBlock]:
    part_type = part.get("type")
    if part_type == "text":
        text = _str(part.get("text"))
        if text is None or not text.strip():
            return []
        return [RawBlock(kind=KIND_SUMMARY if summary else KIND_ANSWER, text=text)]
    if part_type == "reasoning":
        text = _str(part.get("text"))
        return [RawBlock(kind=KIND_THINKING, text=text)] if text and text.strip() else []
    if part_type == "tool":
        return _tool_blocks(part)
    return []


@dataclass
class _Step:
    """What the tool calls of one assistant message (one step of the agent) did."""

    directory: str | None  # the session's, against which a relative path is resolved
    shell_results: list[RawBlock] = field(default_factory=list)  # of its shell commands
    paths: set[str] = field(default_factory=set)  # files its file tools named, absolute

    def add(self, blocks: list[RawBlock]) -> None:
        shell_calls = {b.tool_call_id for b in blocks if b.shell_command is not None}
        for block in blocks:
            if block.kind == KIND_TOOL_RESULT and block.tool_call_id in shell_calls:
                self.shell_results.append(block)
            self.paths.update(self.absolute(path) for path, _op in block.file_ops or ())

    def absolute(self, path: str) -> str:
        if os.path.isabs(path) or not self.directory:
            return path
        return os.path.normpath(os.path.join(self.directory, path))


def _add_patch(part: dict[str, Any], step: _Step) -> None:
    """Credit the files that changed during a step to its shell command, when it ran one.

    A ``patch`` part lists every file of the worktree that changed while the step ran,
    from a snapshot of the whole worktree: the changes of the user, of other agents and of
    the step's own file tools alike. Only a step that ran a shell command can account for
    a change its file tools do not show, so the files its file tools did not name become
    files that command changed (``shell_changes`` on its result). So a ``git checkout`` is
    told from an edit as it is for Claude Code. When the step ran several commands, the
    last one is credited: the snapshot cannot tell them apart.
    """
    if not step.shell_results:
        return
    named = step.paths
    files = [
        step.absolute(f)
        for f in part.get("files") or ()
        if isinstance(f, str) and f and step.absolute(f) not in named
    ]
    if files:
        result = step.shell_results[-1]
        result.shell_changes = [*(result.shell_changes or []), *((f, OP_EDIT) for f in files)]


def _tool_blocks(part: dict[str, Any]) -> list[RawBlock]:
    """A tool part holds the call and, once it ran, its result."""
    tool = _str(part.get("tool"))
    call_id = _str(part.get("callID"))
    state = _dict(part.get("state"))
    tool_input = _dict(state.get("input"))
    metadata = _dict(state.get("metadata"))
    call = RawBlock(
        kind=KIND_TOOL_CALL,
        text=render_tool_input(tool or "", tool_input),
        tool=tool,
        tool_call_id=call_id,
        tool_input=tool_input,
    )
    if tool == "bash":
        command = tool_input.get("command")
        call.shell_command = command if isinstance(command, str) else None
    else:
        call.file_ops = _file_ops(tool or "", tool_input, metadata)
    blocks = [call]
    status = state.get("status")
    if status == "completed":
        output = state.get("output")
        # A shell command that failed is a call that completed: its exit code tells.
        exit_code = metadata.get("exit") if tool == "bash" else None
        blocks.append(
            RawBlock(
                kind=KIND_TOOL_RESULT,
                text=output if isinstance(output, str) else _compact_json(output),
                tool_call_id=call_id,
                is_error=isinstance(exit_code, int) and exit_code != 0,
            )
        )
    elif status == "error":
        error = state.get("error")
        blocks.append(
            RawBlock(
                kind=KIND_TOOL_RESULT,
                text=error if isinstance(error, str) else _compact_json(error),
                tool_call_id=call_id,
                is_error=True,
            )
        )
    return blocks


def _file_ops(
    tool: str, tool_input: dict[str, Any], metadata: dict[str, Any]
) -> list[tuple[str, str]] | None:
    """The files a call to a file tool reads or changes; None for any other tool."""
    op = _FILE_TOOL_OPS.get(tool)
    if op is not None:
        paths = [tool_input.get("filePath")]
        edits = tool_input.get("edits")
        if tool == "multiedit" and isinstance(edits, list):
            paths += [e.get("filePath") for e in edits if isinstance(e, dict)]
        seen: dict[str, None] = {}
        for p in paths:
            if isinstance(p, str) and p:
                seen[p] = None
        return [(p, op) for p in seen]
    if tool in _PATCH_TOOLS:
        ops = _patch_metadata_ops(metadata.get("files"))
        if ops is None:
            patch = tool_input.get("patchText")
            ops = _patch_text_ops(patch) if isinstance(patch, str) else []
        return ops
    return None


def _patch_metadata_ops(files: object) -> list[tuple[str, str]] | None:
    """The changes ``apply_patch`` lists in its result metadata, when there are any."""
    if not isinstance(files, list) or not files:
        return None
    ops: list[tuple[str, str]] = []
    for item in files:
        if not isinstance(item, dict):
            continue
        file_path = _str(item.get("filePath"))
        if file_path is None:
            continue
        change = item.get("type")
        move_path = _str(item.get("movePath"))
        if change == "move" and move_path is not None:
            ops += [(file_path, OP_DELETE), (move_path, OP_WRITE)]
        else:
            ops.append((file_path, _PATCH_CHANGE_OPS.get(str(change), OP_EDIT)))
    return ops


def _patch_text_ops(patch: str) -> list[tuple[str, str]]:
    """The changes a patch text names in its ``*** Add/Update/Delete File:`` headers."""
    ops: list[tuple[str, str]] = []
    for match in _PATCH_HEADER_RE.finditer(patch):
        action, file_path, move_to = match.groups()
        if move_to is not None:
            if ops:
                ops[-1] = (ops[-1][0], OP_DELETE)
            ops.append((move_to, OP_WRITE))
        else:
            ops.append((file_path, _PATCH_CHANGE_OPS[action.lower()]))
    return ops


def render_tool_input(tool: str, tool_input: dict[str, Any]) -> str:
    """A compact text form of a tool call's input, for ``events.text``.

    ``bash`` gives the command, a file tool the path and then the text it writes, a patch
    tool the patch. Any other tool gives compact JSON.
    """
    if tool == "bash":
        command = tool_input.get("command")
        if isinstance(command, str):
            return command
    elif tool in _FILE_TOOL_OPS:
        file_path = tool_input.get("filePath")
        if isinstance(file_path, str):
            parts = [file_path]
            for key in ("newString", "content"):
                value = tool_input.get(key)
                if isinstance(value, str) and value:
                    parts.append(value)
            edits = tool_input.get("edits")
            if isinstance(edits, list):
                for edit in edits:
                    new = edit.get("newString") if isinstance(edit, dict) else None
                    if isinstance(new, str) and new:
                        parts.append(new)
            return "\n".join(parts)
    elif tool in _PATCH_TOOLS:
        patch = tool_input.get("patchText")
        if isinstance(patch, str):
            return patch
    return _compact_json(tool_input)


# --- values ------------------------------------------------------------------------------


def _str(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _dict(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _compact_json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
