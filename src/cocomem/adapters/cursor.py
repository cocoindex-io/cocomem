"""The Cursor adapter.

Cursor keeps every chat ("composer") of its agent in one SQLite database, the global
``state.vscdb`` of its user folder. A source root is that file. In its key-value table
``cursorDiskKV``, ``composerData:<composer id>`` holds one chat and
``bubbleId:<composer id>:<bubble id>`` one message of it. Chats of older versions keep
their messages inline, in the chat's ``conversation`` list.

A chat is exported as JSON Lines: line 0 is the chat record (without its bulky fields),
then one line per message in the order of the conversation. A message the chat lists and
the database lacks is a line ``{"bubbleId", "type", "missing": true}``, so that the line of
every later message stays where it is.

The chat record does not say which folder the chat worked in. A message may (its
``workspaceUris``); otherwise the folder comes from Cursor's per-workspace databases under
``workspaceStorage``, which list the chats of each workspace. That folder is put on line 0
as ``cocomemWorkspace``, so that parsing needs nothing but the exported text.
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import threading
from dataclasses import dataclass
from pathlib import Path, PurePath
from typing import Any
from urllib.parse import unquote, urlparse

from cocomem.adapters.base import epoch_ms_to_iso, iter_records, jsonl, open_database, parse_json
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
    RawBlock,
    RawRecord,
    RawSession,
)

_COMPOSER_PREFIX = "composerData:"
_BUBBLE_PREFIX = "bubbleId:"
# The key range of each prefix: every key that starts with it sorts between the two.
_COMPOSER_RANGE = (_COMPOSER_PREFIX, "composerData;")
_BUBBLE_RANGE = (_BUBBLE_PREFIX, "bubbleId;")

# Each chat with the length and update time of its record, the number of its messages
# under their own keys (read from the key index alone), and, for a chat with none, the
# number of its inline messages. Only the chat records are parsed, not the messages.
_LIST_SQL = f"""
SELECT substr(c.key, {len(_COMPOSER_PREFIX) + 1}), length(c.value), b.n,
  CASE WHEN json_valid(c.value) THEN json_extract(c.value, '$.lastUpdatedAt') END,
  CASE WHEN b.n IS NULL AND json_valid(c.value)
    THEN json_array_length(c.value, '$.conversation') END
FROM cursorDiskKV c LEFT JOIN (
  SELECT substr(key, {len(_BUBBLE_PREFIX) + 1}, 36) AS id, count(*) AS n FROM cursorDiskKV
  WHERE key >= '{_BUBBLE_RANGE[0]}' AND key < '{_BUBBLE_RANGE[1]}' GROUP BY 1
) b ON b.id = substr(c.key, {len(_COMPOSER_PREFIX) + 1})
WHERE c.key >= '{_COMPOSER_RANGE[0]}' AND c.key < '{_COMPOSER_RANGE[1]}'
  AND c.value IS NOT NULL
"""

_USER = 1
_ASSISTANT = 2

# Fields of a chat record that line 0 leaves out: the messages themselves, which get lines
# of their own, and editor state that can be large and says nothing about the conversation.
_DROPPED_COMPOSER_FIELDS = frozenset(
    {
        "conversation",
        "fullConversationHeadersOnly",
        "conversationMap",
        "conversationState",
        "codeBlockData",
        "originalFileStates",
        "originalModelLines",
        "richText",
        "context",
        "capabilities",
        "capabilityContexts",
        "allAttachedFileCodeChunksUris",
        "gitGraphFileSuggestions",
        "newlyCreatedFiles",
        "newlyCreatedFolders",
        "generatingBubbleIds",
        "usageData",
        "blobEncryptionKey",
        "speculativeSummarizationEncryptionKey",
    }
)
WORKSPACE_FIELD = "cocomemWorkspace"

_SHELL_TOOLS = frozenset({"run_terminal_cmd", "run_terminal_command_v2"})
_FILE_TOOL_OPS = {
    "read_file": OP_READ,
    "read_file_v2": OP_READ,
    "edit_file": OP_EDIT,
    "edit_file_v2": OP_EDIT,
    "edit_file_v2_apply_patch": OP_EDIT,
    "search_replace": OP_EDIT,
    "apply_patch": OP_EDIT,
    "MultiEdit": OP_EDIT,
    "write": OP_WRITE,
    "delete_file": OP_DELETE,
}
# Where a file tool's input names its file: the model's arguments first, then Cursor's own.
_PATH_KEYS = (
    "target_file",
    "file_path",
    "path",
    "relative_workspace_path",
    "targetFile",
    "relativeWorkspacePath",
    "effectiveUri",
)
# Which text of a tool's result is its output, in order.
_RESULT_TEXT_KEYS = ("output", "contents", "resultForModel", "error")


def _user_folder() -> Path:
    home = Path.home()
    if sys.platform == "darwin":
        return home / "Library" / "Application Support" / "Cursor" / "User"
    config = os.environ.get("XDG_CONFIG_HOME")
    return (Path(config) if config else home / ".config") / "Cursor" / "User"


class CursorAdapter:
    agent = "cursor"

    def default_roots(self) -> list[Path]:
        db = _user_folder() / "globalStorage" / "state.vscdb"
        return [db] if db.is_file() else []

    def list_sessions(self, db: Path) -> dict[str, str]:
        """Chats with at least one message. The version of a chat is the size and update
        time of its record, the number of its messages, and the folder of its workspace:
        Cursor rewrites the chat record as a conversation goes on, so no message needs to
        be read, and a chat that a workspace lists only later is exported again then."""
        conn = open_database(db)
        try:
            rows = conn.execute(_LIST_SQL).fetchall()
            folders = _workspace_folders(conn, db)
        finally:
            conn.close()
        out: dict[str, str] = {}
        for composer_id, size, n_bubbles, updated, n_inline in rows:
            if not n_bubbles and not n_inline:
                continue  # an empty chat
            folder = folders.get(composer_id, "")
            out[composer_id] = f"{size}:{updated}:{n_bubbles or 0}:{n_inline or 0}:{folder}"
        return out

    def export_session(self, db: Path, session_id: str) -> bytes | None:
        conn = open_database(db)
        try:
            composer = _load(conn, _COMPOSER_PREFIX + session_id)
            if not isinstance(composer, dict):
                return None
            lines: list[Any] = []
            inline = composer.get("conversation")
            headers = composer.get("fullConversationHeadersOnly")
            if isinstance(headers, list) and headers:
                for header in headers:
                    if not isinstance(header, dict):
                        continue
                    bubble_id = header.get("bubbleId")
                    if not isinstance(bubble_id, str):
                        continue
                    bubble = _load(conn, f"{_BUBBLE_PREFIX}{session_id}:{bubble_id}")
                    if not isinstance(bubble, dict):
                        bubble = {
                            "bubbleId": bubble_id,
                            "type": header.get("type"),
                            "missing": True,
                        }
                    lines.append(bubble)
            elif isinstance(inline, list):
                lines.extend(item for item in inline if isinstance(item, dict))
            head = {k: v for k, v in composer.items() if k not in _DROPPED_COMPOSER_FIELDS}
            workspace = _workspace_folders(conn, db).get(session_id)
            if workspace is not None:
                head[WORKSPACE_FIELD] = workspace
        finally:
            conn.close()
        return jsonl([head, *lines])

    def decode(self, rel_path: PurePath, data: bytes) -> bytes:
        return data

    def parse(self, rel_path: PurePath, data: bytes, path: Path | None = None) -> RawSession:
        raw = RawSession(session_id=rel_path.name)
        head: dict[str, Any] = {}
        bubble_cwd: str | None = None
        terminal_cwd: str | None = None
        summaries: set[str] = set()
        bubble_model: str | None = None

        for seq, obj in iter_records(self.decode(rel_path, data), raw):
            if seq == 0 and "bubbleId" not in obj:
                head = obj
                _read_head(raw, head)
                continue
            if obj.get("missing") is True:
                continue
            if bubble_cwd is None:
                bubble_cwd = _first_folder(obj.get("workspaceUris"))
            terminal_cwd = _str(obj.get("lastTerminalCwd")) or terminal_cwd
            model = obj.get("modelInfo")
            if isinstance(model, dict):
                bubble_model = _str(model.get("modelName")) or bubble_model
            bubble_type = obj.get("type")
            if bubble_type == _USER:
                typed = KIND_TASK if raw.started_by == STARTED_BY_AGENT else KIND_PROMPT
                text = _str(obj.get("text"))
                blocks = [RawBlock(kind=typed, text=text)] if text and text.strip() else []
            elif bubble_type == _ASSISTANT:
                blocks = _assistant_blocks(obj, summaries)
            else:
                raw.n_unknown_records += 1
                continue
            if blocks:
                raw.records.append(RawRecord(seq=seq, ts=_bubble_time(obj), blocks=blocks))

        # The chat's latest compaction summary, when no message holds it. Line 0 is the
        # only place it has.
        summary = _summary_text(head.get("latestConversationSummary"))
        if summary and summary not in summaries:
            raw.records.insert(
                0, RawRecord(seq=0, ts=None, blocks=[RawBlock(KIND_SUMMARY, summary)])
            )
        if raw.started_by is None and any(
            b.kind == KIND_PROMPT for r in raw.records for b in r.blocks
        ):
            raw.started_by = STARTED_BY_USER
        worktree = head.get("gitWorktree")
        worktree_path = _str(worktree.get("worktreePath")) if isinstance(worktree, dict) else None
        raw.cwd = worktree_path or bubble_cwd or _str(head.get(WORKSPACE_FIELD)) or terminal_cwd
        raw.model = raw.model or bubble_model
        return raw


# --- reading the database ------------------------------------------------------------------


def _load(conn: sqlite3.Connection, key: str) -> Any:
    row = conn.execute("SELECT value FROM cursorDiskKV WHERE key = ?", (key,)).fetchone()
    if row is None or row[0] is None:
        return None
    value = row[0]
    if isinstance(value, bytes):
        value = value.decode("utf-8", errors="replace")
    # Lone surrogates from a JSON escape are replaced, so that the export encodes as UTF-8.
    return parse_json(value) if isinstance(value, str) else None


def _workspace_folders(conn: sqlite3.Connection, db: Path) -> dict[str, str]:
    """The folder of the workspace of each chat that Cursor's own records place in one."""
    storage = db.parent.parent / "workspaceStorage"
    folders = dict(_WORKSPACES.folders(storage))
    # Newer versions keep a header per chat with its workspace's id; it wins.
    try:
        rows = conn.execute("SELECT composerId, workspaceId FROM composerHeaders").fetchall()
    except sqlite3.Error:
        rows = []
    for composer_id, workspace_id in rows:
        if isinstance(composer_id, str) and isinstance(workspace_id, str) and workspace_id:
            folder = _workspace_folder(storage / workspace_id)
            if folder is not None:
                folders[composer_id] = folder
    return folders


def _workspace_folder(workspace_dir: Path) -> str | None:
    """The folder of one ``workspaceStorage`` entry, from its ``workspace.json``."""
    try:
        data = json.loads((workspace_dir / "workspace.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    folder = _file_uri_path(data.get("folder"))
    if folder is not None:
        return folder
    # A multi-root workspace: its first folder, relative to the .code-workspace file.
    workspace_file = _file_uri_path(data.get("workspace"))
    if workspace_file is None:
        return None
    try:
        spec = json.loads(Path(workspace_file).read_text(encoding="utf-8"))
        first = spec["folders"][0]["path"]
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        return str(Path(workspace_file).parent)
    if not isinstance(first, str):
        return str(Path(workspace_file).parent)
    return os.path.normpath(os.path.join(os.path.dirname(workspace_file), first))


@dataclass(frozen=True)
class _Workspace:
    """What one ``workspaceStorage`` entry says, as of one state of its database."""

    stamp: tuple[tuple[int, int] | None, ...]  # time and size of its database files
    folder: str | None
    composer_ids: tuple[str, ...]


class _WorkspaceIndex:
    """Which workspace each chat belongs to, from every ``workspaceStorage`` database.

    Reading some 100 small databases for each chat would make a scan slow, so what each
    one says is kept, and read again only when the time or size of its files changed. A
    chat that a workspace lists only after it was first exported is found at the next
    listing, which then gives the chat a new version.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._by_storage: dict[Path, dict[str, _Workspace]] = {}

    def folders(self, storage: Path) -> dict[str, str]:
        with self._lock:
            known = self._by_storage.get(storage, {})
            current: dict[str, _Workspace] = {}
            try:
                names = sorted(entry.name for entry in os.scandir(storage) if entry.is_dir())
            except OSError:
                names = []
            for name in names:
                workspace_dir = storage / name
                stamp = _stamp(workspace_dir / "state.vscdb")
                cached = known.get(name)
                current[name] = (
                    cached
                    if cached is not None and cached.stamp == stamp
                    else _read_workspace(workspace_dir, stamp)
                )
            self._by_storage[storage] = current
        out: dict[str, str] = {}
        for workspace in current.values():
            if workspace.folder is not None:
                for composer_id in workspace.composer_ids:
                    out.setdefault(composer_id, workspace.folder)
        return out


_WORKSPACES = _WorkspaceIndex()


def _stamp(db: Path) -> tuple[tuple[int, int] | None, ...]:
    """The time and size of a database and its write-ahead log."""
    stamp: list[tuple[int, int] | None] = []
    for path in (db, db.with_name(db.name + "-wal")):
        try:
            st = path.stat()
        except OSError:
            stamp.append(None)
        else:
            stamp.append((st.st_mtime_ns, st.st_size))
    return tuple(stamp)


def _read_workspace(workspace_dir: Path, stamp: tuple[tuple[int, int] | None, ...]) -> _Workspace:
    """The folder of a workspace and the chats its database lists."""
    # A database that cannot be read now keeps no stamp, so the next listing reads it again.
    none = _Workspace((), None, ())
    db = workspace_dir / "state.vscdb"
    folder = _workspace_folder(workspace_dir)
    if folder is None or not db.is_file():
        return none
    try:
        conn = open_database(db, timeout_s=1.0)
        try:
            row = conn.execute(
                "SELECT value FROM ItemTable WHERE key = 'composer.composerData'"
            ).fetchone()
        finally:
            conn.close()
    except sqlite3.Error:
        return none
    if row is None or row[0] is None:
        return _Workspace(stamp, folder, ())
    value = row[0].decode("utf-8", "replace") if isinstance(row[0], bytes) else row[0]
    data = parse_json(value) if isinstance(value, str) else None
    if not isinstance(data, dict):
        return _Workspace(stamp, folder, ())
    ids: list[str] = []
    composers = data.get("allComposers")
    for item in composers if isinstance(composers, list) else []:
        composer_id = item.get("composerId") if isinstance(item, dict) else None
        if isinstance(composer_id, str):
            ids.append(composer_id)
    selected = data.get("selectedComposerId")
    if isinstance(selected, str):
        ids.append(selected)
    return _Workspace(stamp, folder, tuple(ids))


# --- parsing -------------------------------------------------------------------------------


def _str(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _read_head(raw: RawSession, head: dict[str, Any]) -> None:
    raw.title = _str(head.get("name"))
    config = head.get("modelConfig")
    if isinstance(config, dict):
        raw.model = _str(config.get("modelName"))
    subagent = head.get("subagentInfo")
    if isinstance(subagent, dict):
        raw.parent_session_id = _str(subagent.get("parentComposerId"))
        if raw.parent_session_id is not None:
            raw.started_by = STARTED_BY_AGENT
    worktree = head.get("gitWorktree")
    branch = _str(worktree.get("branchName")) if isinstance(worktree, dict) else None
    raw.branch = branch or _str(head.get("createdOnBranch"))


def _file_uri_path(value: object) -> str | None:
    """The local path of a ``file://`` URI, or None for any other value."""
    if not isinstance(value, str) or not value.startswith("file://"):
        return None
    path = unquote(urlparse(value).path)
    return path or None


def _first_folder(uris: object) -> str | None:
    if not isinstance(uris, list):
        return None
    for uri in uris:
        path = _file_uri_path(uri)
        if path is not None:
            return path
    return None


def _bubble_time(bubble: dict[str, Any]) -> str | None:
    created = bubble.get("createdAt")
    if isinstance(created, str) and created:
        return created
    if isinstance(created, int | float) and not isinstance(created, bool):
        return epoch_ms_to_iso(created)
    timing = bubble.get("timingInfo")
    if isinstance(timing, dict):
        for key in ("clientStartTime", "clientRpcSendTime", "clientEndTime"):
            value = timing.get(key)
            if isinstance(value, int | float) and not isinstance(value, bool):
                return epoch_ms_to_iso(value)
    return None


def _summary_text(value: object) -> str | None:
    if isinstance(value, str):
        return value.strip() or None
    if isinstance(value, dict):
        inner = value.get("summary")
        if isinstance(inner, dict):
            inner = inner.get("summary")
        if isinstance(inner, str):
            return inner.strip() or None
    return None


def _assistant_blocks(bubble: dict[str, Any], summaries: set[str]) -> list[RawBlock]:
    blocks: list[RawBlock] = []
    for value in (bubble.get("cachedConversationSummary"), bubble.get("conversationSummary")):
        summary = _summary_text(value)
        if summary and summary not in summaries:
            summaries.add(summary)
            blocks.append(RawBlock(kind=KIND_SUMMARY, text=summary))
    thinking = bubble.get("thinking")
    thought = _str(thinking.get("text")) if isinstance(thinking, dict) else None
    if thought and thought.strip():
        blocks.append(RawBlock(kind=KIND_THINKING, text=thought))
    text = _str(bubble.get("text"))
    if text and text.strip():
        blocks.append(RawBlock(kind=KIND_ANSWER, text=text))
    tool = bubble.get("toolFormerData")
    if isinstance(tool, dict) and _str(tool.get("name")):
        blocks.extend(_tool_blocks(tool, _str(bubble.get("bubbleId"))))
    return blocks


def _json_object(value: object) -> dict[str, Any] | None:
    if isinstance(value, dict):
        return value
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = json.loads(value)
    except (ValueError, RecursionError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _compact_json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _tool_blocks(tool: dict[str, Any], bubble_id: str | None) -> list[RawBlock]:
    """A tool call of an assistant message, and its result when the message holds one."""
    name = tool["name"]
    call_id = _str(tool.get("toolCallId")) or bubble_id
    args = _json_object(tool.get("rawArgs"))
    params = _json_object(tool.get("params"))
    tool_input = args if args is not None else (params or {})
    either = {**(params or {}), **(args or {})}

    shell_command: str | None = None
    if name in _SHELL_TOOLS:
        command = either.get("command")
        shell_command = command if isinstance(command, str) else None
    file_ops: list[tuple[str, str]] | None = None
    op = _FILE_TOOL_OPS.get(name)
    if op is not None:
        file_ops = []
        for key in _PATH_KEYS:
            value = either.get(key)
            path = _file_uri_path(value) if key == "effectiveUri" else _str(value)
            if path:
                file_ops.append((path, op))
                break
    call = RawBlock(
        kind=KIND_TOOL_CALL,
        text=shell_command if shell_command is not None else _compact_json(tool_input),
        tool=name,
        tool_call_id=call_id,
        tool_input=tool_input,
        shell_command=shell_command,
        file_ops=file_ops,
    )

    status = tool.get("status")
    raw_result = tool.get("result")
    error = _str(tool.get("error"))
    if raw_result is None and error is None and status not in ("error", "cancelled"):
        return [call]  # still running, or never ran
    result = _json_object(raw_result)
    failed = status in ("error", "cancelled") or error is not None
    text: str | None = None
    if result is not None:
        if result.get("rejected") is True:
            failed = True
        for key in ("exitCodeV2", "exitCode"):
            code = result.get(key)
            if isinstance(code, int) and not isinstance(code, bool) and code != 0:
                failed = True
        for key in _RESULT_TEXT_KEYS:
            value = result.get(key)
            if isinstance(value, str) and value:
                text = value
                break
        if text is None:
            text = _compact_json(result)
    elif isinstance(raw_result, str):
        text = raw_result
    if error is not None:
        text = f"{text}\n{error}" if text else error
    return [
        call,
        RawBlock(
            kind=KIND_TOOL_RESULT,
            text=text or "",
            tool=name,
            tool_call_id=call_id,
            is_error=failed,
        ),
    ]
