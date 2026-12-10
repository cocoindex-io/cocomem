"""The Codex adapter.

A source root is the Codex home. Sessions are
``sessions/YYYY/MM/DD/rollout-<time>-<uuid>.jsonl``, compressed in place to ``.jsonl.zst``
when they are old, and the same layout under ``archived_sessions/``. All forms of one
session have the same session id, so they stay one session in one source.
"""

from __future__ import annotations

import io
import json
import os
import re
from pathlib import Path, PurePath
from typing import Any

import zstandard

from cocomem.adapters.base import (
    DecodeError,
    iter_records,
    parse_json,
    split_harness_prefix,
    typed_text_kind,
)
from cocomem.model import (
    KIND_AGENT_MESSAGE,
    KIND_ANSWER,
    KIND_COMMAND,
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
    OP_WRITE,
    STARTED_BY_AGENT,
    STARTED_BY_USER,
    RawBlock,
    RawRecord,
    RawSession,
)

_SESSION_DIRS = ("sessions", "archived_sessions")
_ROLLOUT_RE = re.compile(
    r"rollout-.*-([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})"
    r"\.jsonl(\.zst)?"
)

# Known record types that add nothing.
_KNOWN_UNUSED_TYPES = frozenset(
    {"token_usage_record", "world_state", "inter_agent_communication_metadata"}
)
_KNOWN_UNUSED_RESPONSE_ITEMS = frozenset(
    {
        "additional_tools",
        "configuration_update",
        "tool_search_call",
        "tool_search_output",
    }
)
_KNOWN_UNUSED_EVENTS = frozenset(
    {"task_started", "task_complete", "turn_aborted", "token_count", "thread_settings_applied"}
)

# Blocks the harness writes at the start of a user-role text.
_WRAPPER_TAGS = frozenset(
    {
        "environment_context",
        "recommended_plugins",
        "skill",
        "guardian_tool_descriptions",
        "turn_aborted",
        "subagent_notification",
        "user_instructions",
    }
)
# Values of `thread_source` for a thread that another agent started.
_AGENT_THREAD_SOURCES = ("subagent", "guardian_review")
_FILE_CHANGE_OPS = {"add": OP_WRITE, "update": OP_EDIT, "delete": OP_DELETE}


class CodexAdapter:
    agent = "codex"

    def default_roots(self) -> list[Path]:
        codex_home = os.environ.get("CODEX_HOME")
        home = Path(codex_home).expanduser() if codex_home else Path.home() / ".codex"
        return [home] if (home / "sessions").is_dir() else []

    def is_dir_included(self, rel_dir: PurePath) -> bool:
        parts = rel_dir.parts
        return not parts or parts[0] in _SESSION_DIRS

    def session_id(self, rel_path: PurePath) -> str | None:
        parts = rel_path.parts
        if len(parts) < 2 or parts[0] not in _SESSION_DIRS:
            return None
        match = _ROLLOUT_RE.fullmatch(parts[-1])
        return match.group(1) if match else None

    def preference(self, rel_path: PurePath) -> tuple[Any, ...]:
        parts = rel_path.parts
        compressed = rel_path.name.endswith(".zst")
        archived = bool(parts) and parts[0] != "sessions"
        return (compressed, archived, str(rel_path))

    def decode(self, rel_path: PurePath, data: bytes) -> bytes:
        if not rel_path.name.endswith(".zst"):
            return data
        # A streaming reader: a frame may not record its decompressed size. A frame that
        # is cut short (a file still being written) gives the text before the cut.
        reader = zstandard.ZstdDecompressor().stream_reader(
            io.BytesIO(data), read_across_frames=True
        )
        try:
            return bytes(reader.read())
        except zstandard.ZstdError as e:
            raise DecodeError(f"{rel_path}: not a valid zstd file: {e}") from e

    def parse(self, rel_path: PurePath, data: bytes, path: Path | None = None) -> RawSession:
        session_id = self.session_id(rel_path)
        if session_id is None:
            raise ValueError(f"not a Codex session file: {rel_path}")
        raw = RawSession(session_id=session_id)
        seen_meta = False

        for seq, obj in iter_records(self.decode(rel_path, data), raw):
            record_type = _str(obj.get("type"))
            payload = obj.get("payload")
            if not isinstance(payload, dict):
                payload = {}
            blocks: list[RawBlock] = []
            known = True

            if record_type == "session_meta":
                if not seen_meta:  # the first header is the one that describes this session
                    seen_meta = True
                    _read_session_meta(raw, payload)
            elif record_type == "turn_context":
                if raw.model is None:
                    raw.model = _str(payload.get("model"))
                if raw.cwd is None:
                    raw.cwd = _str(payload.get("cwd"))
            elif record_type == "response_item":
                # In a thread that another agent started, the user role holds its brief.
                typed_kind = KIND_TASK if raw.started_by == STARTED_BY_AGENT else KIND_PROMPT
                blocks, known = _response_item_blocks(payload, typed_kind)
            elif record_type == "event_msg":
                blocks, known = _event_blocks(payload)
            elif record_type == "compacted":
                # The summary that replaced the earlier turns in the model's context.
                message = _str(payload.get("message"))
                if message:
                    blocks = [RawBlock(kind=KIND_SUMMARY, text=message)]
            elif record_type not in _KNOWN_UNUSED_TYPES:
                known = False

            if not known:
                raw.n_unknown_records += 1
            if blocks:
                raw.records.append(RawRecord(seq=seq, ts=_str(obj.get("timestamp")), blocks=blocks))
        return raw


def _str(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _read_session_meta(raw: RawSession, payload: dict[str, Any]) -> None:
    raw.cwd = _str(payload.get("cwd"))
    raw.parent_session_id = _str(payload.get("parent_thread_id"))
    raw.agent_name = _str(payload.get("agent_nickname"))
    thread_source = payload.get("thread_source")
    if thread_source == "user":
        raw.started_by = STARTED_BY_USER
    elif raw.parent_session_id is not None or thread_source in _AGENT_THREAD_SOURCES:
        raw.started_by = STARTED_BY_AGENT
    git = payload.get("git")
    if isinstance(git, dict):
        raw.branch = _str(git.get("branch"))
        raw.repo_url = _str(git.get("repository_url"))


def _texts(content: object) -> list[str]:
    """The non-empty texts of a string or of a list of ``{type, text}`` items."""
    if isinstance(content, str):
        return [content] if content.strip() else []
    if not isinstance(content, list):
        return []
    texts: list[str] = []
    for item in content:
        text = item.get("text") if isinstance(item, dict) else None
        if isinstance(text, str) and text.strip():
            texts.append(text)
    return texts


def _user_text_blocks(text: str, typed_kind: str) -> list[RawBlock]:
    """The blocks of one text in the user role: the harness wrappers at its start are one
    ``injected`` block, and what follows them is what the sender typed."""
    _wrappers, harness_text, rest = split_harness_prefix(text, _WRAPPER_TAGS)
    blocks: list[RawBlock] = []
    if harness_text:
        blocks.append(RawBlock(kind=KIND_INJECTED, text=harness_text))
    if rest:
        blocks.append(RawBlock(kind=typed_text_kind(rest, typed_kind), text=rest))
    return blocks


def _agent_message_blocks(payload: dict[str, Any]) -> list[RawBlock]:
    """A message another agent sent to this thread. Encrypted content is dropped."""
    content = payload.get("content")
    texts = [
        item["text"]
        for item in (content if isinstance(content, list) else [])
        if isinstance(item, dict)
        and item.get("type") == "input_text"
        and isinstance(item.get("text"), str)
        and item["text"].strip()
    ]
    if not texts:
        return []
    author = _str(payload.get("author")) or "unknown"
    recipient = _str(payload.get("recipient")) or "unknown"
    text = "\n".join([f"from {author} to {recipient}", *texts])
    return [RawBlock(kind=KIND_AGENT_MESSAGE, text=text)]


def _response_item_blocks(payload: dict[str, Any], typed_kind: str) -> tuple[list[RawBlock], bool]:
    """The blocks of a ``response_item`` record, and whether its payload type is known."""
    item_type = _str(payload.get("type"))
    if item_type == "message":
        role = payload.get("role")
        texts = _texts(payload.get("content"))
        if role == "assistant":
            return [RawBlock(kind=KIND_ANSWER, text=text) for text in texts], True
        if role == "user":
            return [b for text in texts for b in _user_text_blocks(text, typed_kind)], True
        return [], True  # `developer` and other roles are harness text
    if item_type == "agent_message":
        return _agent_message_blocks(payload), True
    if item_type == "reasoning":
        # Only the summary is visible; `encrypted_content` is dropped.
        return [RawBlock(kind=KIND_THINKING, text=t) for t in _texts(payload.get("summary"))], True
    if item_type == "function_call":
        return [_function_call_block(payload)], True
    if item_type == "custom_tool_call":
        tool_input = payload.get("input")
        text = tool_input if isinstance(tool_input, str) else _compact_json(tool_input)
        return [
            RawBlock(
                kind=KIND_TOOL_CALL,
                text=text,
                tool=_tool_name(payload),
                tool_call_id=_str(payload.get("call_id")),
                tool_input={"input": tool_input},
            )
        ], True
    if item_type in ("function_call_output", "custom_tool_call_output"):
        return [
            RawBlock(
                kind=KIND_TOOL_RESULT,
                text="\n".join(_texts(payload.get("output"))),
                tool_call_id=_str(payload.get("call_id")),
            )
        ], True
    return [], item_type in _KNOWN_UNUSED_RESPONSE_ITEMS


def _tool_name(payload: dict[str, Any]) -> str | None:
    """The tool name of a call. An MCP tool is ``mcp__<server>__<tool>``, as in Claude Code."""
    name = _str(payload.get("name"))
    namespace = _str(payload.get("namespace"))
    if name is None or namespace is None or not namespace.startswith("mcp__"):
        return name
    if name.startswith(namespace):
        return name
    return f"{namespace.rstrip('_')}__{name}"


def _function_call_block(payload: dict[str, Any]) -> RawBlock:
    # The arguments are JSON inside a JSON string, so they are parsed a second time.
    arguments = payload.get("arguments")
    parsed = parse_json(arguments) if isinstance(arguments, str) else None
    if isinstance(parsed, dict):
        tool_input = parsed
        text = _render_arguments(parsed)
    else:
        tool_input = {"arguments": arguments}
        text = arguments if isinstance(arguments, str) else _compact_json(arguments)
    return RawBlock(
        kind=KIND_TOOL_CALL,
        text=text,
        tool=_tool_name(payload),
        tool_call_id=_str(payload.get("call_id")),
        tool_input=tool_input,
    )


def _render_arguments(arguments: dict[str, Any]) -> str:
    """A compact text form of a function call's arguments: the command, or compact JSON."""
    for key in ("command", "cmd"):
        command = arguments.get(key)
        if isinstance(command, str):
            return command
        if isinstance(command, list) and all(isinstance(part, str) for part in command):
            return _command_text(command)
    return _compact_json(arguments)


def _compact_json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _command_text(command: list[str]) -> str:
    """The command of an argv list: the script of ``[<shell>, -lc, <script>]``, else all words."""
    if len(command) == 3 and command[1] in ("-lc", "-c"):
        return command[2]
    return " ".join(command)


def _event_blocks(payload: dict[str, Any]) -> tuple[list[RawBlock], bool]:
    """The blocks of an ``event_msg`` record, and whether its payload type is known.

    Completion items repeat what happened in a structured form. Codex does not link them
    to tool calls by any id, so they become events of their own.
    """
    event_type = _str(payload.get("type"))
    if event_type != "item_completed":
        return [], event_type in _KNOWN_UNUSED_EVENTS
    item = payload.get("item")
    if not isinstance(item, dict):
        return [], True
    item_type = item.get("type")
    if item_type == "CommandExecution":
        command = item.get("command")
        if isinstance(command, list):
            text = _command_text([str(part) for part in command])
        elif isinstance(command, str):
            text = command
        else:
            return [], True
        exit_code = item.get("exit_code")
        if isinstance(exit_code, int):
            failed = exit_code != 0
        else:
            failed = item.get("status") == "failed"
        return [RawBlock(kind=KIND_COMMAND, text=text, is_error=failed)], True
    if item_type == "FileChange":
        changes = item.get("changes")
        if not isinstance(changes, dict) or not changes:
            return [], True
        lines: list[str] = []
        touched: list[tuple[str, str]] = []
        for path, change in changes.items():
            change_type = change.get("type") if isinstance(change, dict) else None
            label = change_type if isinstance(change_type, str) and change_type else "update"
            lines.append(f"{label} {path}")
            op = _FILE_CHANGE_OPS.get(change_type) if isinstance(change_type, str) else None
            touched.append((path, op or OP_EDIT))
        status = item.get("status")
        applied = status == "completed" if isinstance(status, str) else None
        return [
            RawBlock(kind=KIND_FILE_CHANGE, text="\n".join(lines), changes=touched, ok=applied)
        ], True
    return [], True  # other item types are not used
