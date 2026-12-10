"""The Gemini CLI adapter.

A source root is ``<Gemini home>/tmp``, one folder per project under it. A main session is
``<project>/chats/session-<YYYY-MM-DDTHH-MM>-<short id>.jsonl``; a subagent's session is
``<project>/chats/<parent session id>/<session id>.jsonl``. Older versions wrote one JSON
document per session, ``session-....json``; Gemini CLI turns such a file into a ``.jsonl``
file next to it when the session is resumed. The project folder is named after the project
(with a ``.project_root`` file that holds its path) or, in older versions, after the
SHA-256 of the project path. After a migration the same session can be in both folders.

``decode`` turns either form into JSON Lines of one record per message: line 0 is the
session header (the document's fields but ``messages``), and each later line is one
message as it is at the end of the log. The ``.jsonl`` form is a log: a message is written
again each time it changes, and ``$set``, ``$patch`` and ``$rewindTo`` records change the
header and the messages. ``decode`` replays it the way Gemini CLI does when it loads it.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path, PurePath
from typing import Any

from cocomem.adapters.base import (
    DecodeError,
    iter_lines,
    iter_records,
    jsonl,
    parse_json,
    typed_text_kind,
)
from cocomem.model import (
    KIND_ANSWER,
    KIND_INJECTED,
    KIND_PROMPT,
    KIND_TASK,
    KIND_THINKING,
    KIND_TOOL_CALL,
    KIND_TOOL_RESULT,
    OP_EDIT,
    OP_READ,
    OP_WRITE,
    STARTED_BY_AGENT,
    STARTED_BY_USER,
    RawBlock,
    RawRecord,
    RawSession,
)

_CHATS = "chats"
_MAIN_RE = re.compile(r"(session-.+)\.jsonl?")
_SUBAGENT_RE = re.compile(r"(.+)\.jsonl")
_HASH_RE = re.compile(r"[0-9a-f]{64}")
_PROJECT_ROOT_FILE = ".project_root"
_PROJECTS_FILE = "projects.json"

# Messages the UI wrote: notes, warnings and errors it showed. Known, not used.
_UI_MESSAGE_TYPES = frozenset({"info", "error", "warning"})
# Tool call states that mean the call did not do what it was asked.
_FAILED_STATUSES = frozenset({"error", "cancelled"})
_SHELL_TOOLS = frozenset({"run_shell_command"})
# Built-in file tools: the op, and the input keys that name the file (older versions used
# `absolute_path` and `path`).
_FILE_TOOL_OPS = {"read_file": OP_READ, "write_file": OP_WRITE, "replace": OP_EDIT}
_PATH_KEYS = ("file_path", "absolute_path", "path")
_GLOB_CHARS = frozenset("*?[{")


def gemini_home() -> Path:
    """``<GEMINI_CLI_HOME or the home directory>/.gemini``."""
    base = os.environ.get("GEMINI_CLI_HOME")
    return (Path(base).expanduser() if base else Path.home()) / ".gemini"


class GeminiCliAdapter:
    agent = "gemini-cli"

    def default_roots(self) -> list[Path]:
        root = gemini_home() / "tmp"
        return [root] if root.is_dir() else []

    def is_dir_included(self, rel_dir: PurePath) -> bool:
        parts = rel_dir.parts
        if len(parts) <= 1:
            return not parts or parts[0] != "bin"
        return parts[1] == _CHATS and len(parts) <= 3

    def session_id(self, rel_path: PurePath) -> str | None:
        """The file name without its extension: the same in both project folders and in
        both forms of a session. The session id in the log is longer; see ``parse``."""
        parts = rel_path.parts
        if len(parts) == 3 and parts[1] == _CHATS:
            match = _MAIN_RE.fullmatch(parts[2])
            return match.group(1) if match else None
        if len(parts) == 4 and parts[1] == _CHATS:
            match = _SUBAGENT_RE.fullmatch(parts[3])
            return match.group(1) if match else None
        return None

    def preference(self, rel_path: PurePath) -> tuple[Any, ...]:
        # The log form over the older document, and the named project folder over the
        # hashed one that it replaced.
        legacy = rel_path.name.endswith(".json")
        hashed = bool(rel_path.parts) and _HASH_RE.fullmatch(rel_path.parts[0]) is not None
        return (legacy, hashed, str(rel_path))

    def decode(self, rel_path: PurePath, data: bytes) -> bytes:
        return _read(rel_path, data).text()

    def parse(self, rel_path: PurePath, data: bytes, path: Path | None = None) -> RawSession:
        key = self.session_id(rel_path)
        if key is None:
            raise ValueError(f"not a Gemini CLI session file: {rel_path}")
        subagent_parent = rel_path.parts[2] if len(rel_path.parts) == 4 else None
        raw = RawSession(session_id=key)
        session = _read(rel_path, data)
        # What the replay of a log skipped is not in the decoded text; doctor counts it.
        raw.n_bad_lines += session.n_bad_lines
        raw.n_unknown_records += session.n_unknown_records
        for seq, obj in iter_records(session.text(), raw):
            if seq == 0:
                _read_header(raw, obj, key, subagent_parent)
                raw.cwd = _project_path(rel_path, path, obj) or _first_directory(obj)
                continue
            typed_kind = KIND_TASK if raw.started_by == STARTED_BY_AGENT else KIND_PROMPT
            blocks, known = _message_blocks(obj, typed_kind)
            if not known:
                raw.n_unknown_records += 1
            if raw.model is None and obj.get("type") == "gemini":
                raw.model = _str(obj.get("model"))
            if blocks:
                raw.records.append(RawRecord(seq=seq, ts=_str(obj.get("timestamp")), blocks=blocks))
        return raw


# --- the two forms of a session --------------------------------------------------------


@dataclass
class _Session:
    """A session as Gemini CLI loads it, and what its file held that loading skips."""

    header: dict[str, Any]
    messages: list[Any]
    n_bad_lines: int = 0  # lines of a log that are not JSON objects
    n_unknown_records: int = 0  # records of a log of no kind Gemini CLI writes

    def text(self) -> bytes:
        """JSON Lines: the header, then one line per message."""
        return jsonl([self.header, *self.messages])


def _read(rel_path: PurePath, data: bytes) -> _Session:
    if rel_path.name.endswith(".json"):
        return _Session(*_read_document(rel_path, data))
    return _replay_log(data)


def _read_document(rel_path: PurePath, data: bytes) -> tuple[dict[str, Any], list[Any]]:
    """The header and messages of an older session file: one JSON document."""
    doc = parse_json(data.decode("utf-8", errors="replace"))
    if not isinstance(doc, dict):
        # The file is rewritten in place, so it may be read in the middle of a write.
        raise DecodeError(f"{rel_path}: not a JSON object; it may be being written")
    messages = doc.get("messages")
    header = {k: v for k, v in doc.items() if k != "messages"}
    return header, messages if isinstance(messages, list) else []


def _replay_log(data: bytes) -> _Session:
    """The header and messages of a session log, as Gemini CLI loads it.

    A message is a record with an ``id`` and a ``type``; writing one again replaces it in
    its place. ``$set`` changes header fields (and with ``messages`` replaces them all),
    ``$patch`` changes the content or tool results of messages, removes or reorders them,
    and ``$rewindTo`` removes a message and everything after it.
    """
    header: dict[str, Any] = {}
    messages: dict[str, dict[str, Any]] = {}
    n_bad_lines = n_unknown = 0
    for line in iter_lines(data):
        record = line.obj
        if record is None:
            n_bad_lines += not line.blank
            continue
        if "$rewindTo" in record:
            _rewind(messages, record["$rewindTo"])
        elif "$patch" in record:
            if isinstance(record["$patch"], dict):
                _apply_patch_record(messages, record["$patch"])
        elif "$set" in record:
            updates = record["$set"]
            if isinstance(updates, dict):
                new_messages = updates.get("messages")
                if isinstance(new_messages, list):
                    messages = {
                        m["id"]: m for m in new_messages if isinstance(m, dict) and _is_message(m)
                    }
                header.update({k: v for k, v in updates.items() if k != "messages"})
        elif _is_message(record):
            messages[record["id"]] = record
        elif isinstance(record.get("sessionId"), str):
            header.update(record)  # the header line
        else:
            n_unknown += 1
    return _Session(header, list(messages.values()), n_bad_lines, n_unknown)


def _is_message(record: dict[str, Any]) -> bool:
    return isinstance(record.get("id"), str) and isinstance(record.get("type"), str)


def _rewind(messages: dict[str, dict[str, Any]], message_id: object) -> None:
    ids = list(messages)
    if message_id in messages:
        for removed in ids[ids.index(message_id) :]:
            del messages[removed]
    else:
        messages.clear()


def _apply_patch_record(messages: dict[str, dict[str, Any]], patch: dict[str, Any]) -> None:
    if isinstance(patch.get("id"), str):
        _apply_patch(messages, patch)
    updates = patch.get("updates")
    for update in updates if isinstance(updates, list) else []:
        if isinstance(update, dict) and isinstance(update.get("id"), str):
            _apply_patch(messages, update)
    remove_ids = patch.get("removeIds")
    for removed in remove_ids if isinstance(remove_ids, list) else []:
        if isinstance(removed, str):
            messages.pop(removed, None)
    order = patch.get("orderIds")
    if isinstance(order, list):
        ordered = [i for i in order if isinstance(i, str) and i in messages]
        chosen = set(ordered)
        rest = [i for i in messages if i not in chosen]
        reordered = {i: messages[i] for i in [*rest, *ordered]}
        messages.clear()
        messages.update(reordered)


def _apply_patch(messages: dict[str, dict[str, Any]], patch: dict[str, Any]) -> None:
    message = messages.get(patch["id"])
    if message is None:
        return
    # A changed message is a new object: the same object may be in an earlier line's
    # message too (a `$set` list), and nothing read is changed in place.
    message = dict(message)
    if patch.get("content") is not None:
        message["content"] = patch["content"]
    calls = message.get("toolCalls")
    tool_patches = patch.get("toolCalls")
    if isinstance(calls, list) and isinstance(tool_patches, list):
        results = {
            p["id"]: p["result"]
            for p in tool_patches
            if isinstance(p, dict) and isinstance(p.get("id"), str) and "result" in p
        }
        message["toolCalls"] = [
            {**call, "result": results[call["id"]]}
            if isinstance(call, dict) and call.get("id") in results
            else call
            for call in calls
        ]
    messages[patch["id"]] = message


# --- the header ----------------------------------------------------------------------------


def _read_header(
    raw: RawSession, header: dict[str, Any], key: str, subagent_parent: str | None
) -> None:
    session_id = _str(header.get("sessionId"))
    # The log's id, when it is the session the file name says. The file name holds only
    # the first eight characters of it (all of it for a subagent).
    if session_id is not None and (session_id == key or key.endswith("-" + session_id[:8])):
        raw.session_id = session_id
    raw.title = _str(header.get("summary"))
    if header.get("kind") == "subagent" or subagent_parent is not None:
        raw.started_by = STARTED_BY_AGENT
        raw.parent_session_id = subagent_parent
    elif header.get("kind") == "main":
        raw.started_by = STARTED_BY_USER


def _project_path(rel_path: PurePath, path: Path | None, header: dict[str, Any]) -> str | None:
    """The project folder a session ran in.

    The log does not hold it. A named project folder has a ``.project_root`` file with it;
    a hashed one is the SHA-256 of it, and ``projects.json`` in the Gemini home lists the
    projects Gemini CLI knows.
    """
    if path is None or len(path.parts) < len(rel_path.parts) + 1:
        return None
    root = path.parents[len(rel_path.parts) - 1]
    project_dir = root / rel_path.parts[0]
    try:
        text = (project_dir / _PROJECT_ROOT_FILE).read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        text = ""
    if text:
        return text
    wanted = _str(header.get("projectHash"))
    if wanted is None and _HASH_RE.fullmatch(rel_path.parts[0]):
        wanted = rel_path.parts[0]
    if wanted is None:
        return None
    for candidate in _known_projects(root.parent / _PROJECTS_FILE):
        if hashlib.sha256(candidate.encode("utf-8")).hexdigest() == wanted:
            return candidate
    return None


def _known_projects(projects_file: Path) -> list[str]:
    try:
        data = json.loads(projects_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    projects = data.get("projects") if isinstance(data, dict) else None
    return [p for p in projects if isinstance(p, str)] if isinstance(projects, dict) else []


def _first_directory(header: dict[str, Any]) -> str | None:
    directories = header.get("directories")
    if isinstance(directories, list) and directories and isinstance(directories[0], str):
        return directories[0] or None
    return None


# --- messages ------------------------------------------------------------------------------


def _message_blocks(message: dict[str, Any], typed_kind: str) -> tuple[list[RawBlock], bool]:
    """The blocks of one message, and whether its type is known."""
    message_type = message.get("type")
    if message_type == "user":
        return _user_blocks(message, typed_kind), True
    if message_type == "gemini":
        return _gemini_blocks(message), True
    return [], message_type in _UI_MESSAGE_TYPES


def _user_blocks(message: dict[str, Any], typed_kind: str) -> list[RawBlock]:
    """What the user typed, and the text Gemini CLI sent in its place.

    When the CLI expands what was typed (a custom slash command becomes its prompt, for
    example), ``displayContent`` holds what was typed and ``content`` what was sent.
    """
    content = _text(message.get("content"))
    display = _text(message.get("displayContent"))
    blocks: list[RawBlock] = []
    if display:
        blocks.append(RawBlock(kind=typed_text_kind(display, typed_kind), text=display))
        if content and content.strip() != display.strip():
            blocks.append(RawBlock(kind=KIND_INJECTED, text=content))
    elif content:
        blocks.append(RawBlock(kind=typed_text_kind(content, typed_kind), text=content))
    return blocks


def _gemini_blocks(message: dict[str, Any]) -> list[RawBlock]:
    blocks: list[RawBlock] = []
    thoughts = message.get("thoughts")
    for thought in thoughts if isinstance(thoughts, list) else []:
        if not isinstance(thought, dict):
            continue
        subject, description = _str(thought.get("subject")), _str(thought.get("description"))
        text = "\n".join(t for t in (subject, description) if t)
        if text.strip():
            blocks.append(RawBlock(kind=KIND_THINKING, text=text))
    answer = _text(message.get("content"))
    if answer.strip():
        blocks.append(RawBlock(kind=KIND_ANSWER, text=answer))
    calls = message.get("toolCalls")
    for call in calls if isinstance(calls, list) else []:
        if isinstance(call, dict):
            blocks.extend(_tool_call_blocks(call))
    return blocks


def _tool_call_blocks(call: dict[str, Any]) -> list[RawBlock]:
    """A tool call, and its result when the log has one."""
    name = _str(call.get("name"))
    call_id = _str(call.get("id"))
    args = call.get("args")
    tool_input = args if isinstance(args, dict) else {}
    command = tool_input.get("command")
    shell_command = command if name in _SHELL_TOOLS and isinstance(command, str) else None
    blocks = [
        RawBlock(
            kind=KIND_TOOL_CALL,
            text=shell_command if shell_command is not None else _compact_json(tool_input),
            tool=name,
            tool_call_id=call_id,
            tool_input=tool_input,
            shell_command=shell_command,
            file_ops=_file_ops(name, tool_input),
        )
    ]
    status = call.get("status")
    result_text, result_error = _result(call.get("result"))
    if not result_text:
        display = call.get("resultDisplay")
        result_text = display if isinstance(display, str) else ""
    if call.get("result") is not None or status in ("success", *_FAILED_STATUSES):
        blocks.append(
            RawBlock(
                kind=KIND_TOOL_RESULT,
                text=result_text,
                tool=name,
                tool_call_id=call_id,
                is_error=result_error or status in _FAILED_STATUSES,
            )
        )
    return blocks


def _file_ops(name: str | None, tool_input: dict[str, Any]) -> list[tuple[str, str]] | None:
    """The files a built-in file tool read or changed. None for any other tool."""
    op = _FILE_TOOL_OPS.get(name or "")
    if op is not None:
        for key in _PATH_KEYS:
            value = tool_input.get(key)
            if isinstance(value, str) and value:
                return [(value, op)]
        return []
    if name == "read_many_files":
        # Paths or globs; only the ones that name a file are a read of it.
        include = tool_input.get("include", tool_input.get("paths"))
        items = include if isinstance(include, list) else []
        return [
            (item, OP_READ)
            for item in items
            if isinstance(item, str) and item and not _GLOB_CHARS & set(item)
        ]
    return None


def _result(result: object) -> tuple[str, bool]:
    """The text of a tool result, and whether it holds an error.

    A result is a list of parts; a ``functionResponse`` part holds ``output`` or ``error``.
    """
    if isinstance(result, str):
        return result, False
    texts: list[str] = []
    failed = False
    for part in result if isinstance(result, list) else [result]:
        if not isinstance(part, dict):
            continue
        response = part.get("functionResponse")
        if isinstance(response, dict):
            body = response.get("response")
            if isinstance(body, dict):
                error = body.get("error")
                if isinstance(error, str) and error:
                    failed = True
                    texts.append(error)
                output = body.get("output")
                if isinstance(output, str):
                    texts.append(output)
                elif error is None and body:
                    texts.append(_compact_json(body))
        elif isinstance(part.get("text"), str):
            texts.append(part["text"])
    return "\n".join(t for t in texts if t), failed


def _text(content: object) -> str:
    """The text of a part list: a string, a part, or a list of parts. Other parts (images,
    function calls) have no text."""
    if isinstance(content, str):
        return content
    parts = content if isinstance(content, list) else [content]
    texts: list[str] = []
    for part in parts:
        if isinstance(part, str):
            texts.append(part)
        elif isinstance(part, dict) and isinstance(part.get("text"), str):
            texts.append(part["text"])
    return "".join(texts)


def _str(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _compact_json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
