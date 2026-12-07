"""The Claude Code adapter.

A source root is a profile's ``projects`` folder. Under it:

- ``<cwd-slug>/<session-uuid>.jsonl`` is a main session.
- ``<cwd-slug>/<session-uuid>/subagents/**/agent-<agent-id>.jsonl`` is a subagent transcript.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path, PurePath
from typing import Any

from cocomem.adapters.base import iter_lines
from cocomem.model import (
    KIND_ANSWER,
    KIND_INJECTED,
    KIND_LINK,
    KIND_PROMPT,
    KIND_SUMMARY,
    KIND_TASK,
    KIND_THINKING,
    KIND_TOOL_CALL,
    KIND_TOOL_RESULT,
    LINK_PR,
    RawBlock,
    RawRecord,
    RawSession,
)

_UUID_RE = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)
_AGENT_FILE_RE = re.compile(r"agent-(.+)\.jsonl")
_PR_URL_RE = re.compile(r"https?://[^/\s]+/([^/\s]+/[^/\s]+)/pull/(\d+)")

# Record types that are known and add nothing. `api-request*` records repeat the content
# of `user` and `assistant` records, so they must never produce events.
_KNOWN_UNUSED_TYPES = frozenset(
    {
        "system",
        "attachment",
        "api-request",
        "api-request-blob",
        "api-request-shape",
        "last-prompt",
        "queue-operation",
        "mode",
        "permission-mode",
        "atis-latch",
        "bridge-session",
        "session-owner",
        "frame-link",
        "tools-used",
        "file-history-snapshot",
        "file-history-delta",
        "cost-state",
        "data-flow-records",
        "data-flow-incomplete",
        "artifact-comment-monitor",
        "artifact-autoreact-ledger",
        "started",
        "result",
        "derived-from",
        "summary",
    }
)

# Tools whose input is a file path plus, for some, one main content field.
_FILE_TOOL_CONTENT: dict[str, str | None] = {
    "Read": None,
    "Edit": "new_string",
    "MultiEdit": None,
    "Write": "content",
    "NotebookEdit": "new_source",
}


class ClaudeCodeAdapter:
    agent = "claude-code"

    def default_roots(self) -> list[Path]:
        home = Path.home()
        candidates: list[Path] = []
        config_dir = os.environ.get("CLAUDE_CONFIG_DIR")
        if config_dir:
            candidates.append(Path(config_dir).expanduser() / "projects")
        candidates.append(home / ".claude" / "projects")
        candidates.extend(profile / "projects" for profile in sorted(home.glob(".claude-*")))

        roots: list[Path] = []
        seen: set[str] = set()
        for candidate in candidates:
            if not candidate.is_dir():
                continue
            real = os.path.realpath(candidate)
            if real not in seen:
                seen.add(real)
                roots.append(candidate)
        return roots

    def is_dir_included(self, rel_dir: PurePath) -> bool:
        # <cwd-slug>/<session-uuid>/subagents/...; a session folder holds other folders
        # too (saved tool results), which are not walked.
        parts = rel_dir.parts
        return len(parts) <= 2 or parts[2] == "subagents"

    def session_id(self, rel_path: PurePath) -> str | None:
        parts = rel_path.parts
        if not parts or not parts[-1].endswith(".jsonl"):
            return None
        if len(parts) == 2:
            stem = parts[-1][: -len(".jsonl")]
            return stem if _UUID_RE.fullmatch(stem) else None
        parent = _subagent_parent(parts)
        if parent is None:
            return None
        match = _AGENT_FILE_RE.fullmatch(parts[-1])
        # Agent ids alone repeat across parents, so the parent is part of the id.
        return f"{match.group(1)}.{parent}" if match else None

    def preference(self, rel_path: PurePath) -> tuple[Any, ...]:
        return (str(rel_path),)

    def decode(self, rel_path: PurePath, data: bytes) -> bytes:
        return data

    def parse(self, rel_path: PurePath, data: bytes) -> RawSession:
        session_id = self.session_id(rel_path)
        if session_id is None:
            raise ValueError(f"not a Claude Code session file: {rel_path}")
        parent = _subagent_parent(rel_path.parts)
        raw = RawSession(session_id=session_id, parent_session_id=parent)
        text_kind = KIND_PROMPT if parent is None else KIND_TASK
        custom_title: str | None = None
        ai_title: str | None = None

        for line in iter_lines(self.decode(rel_path, data)):
            obj = line.obj
            if obj is None:
                if not line.blank:
                    raw.n_bad_lines += 1
                continue
            raw.n_records += 1
            record_type = obj.get("type")
            blocks: list[RawBlock] = []

            if record_type == "user" or record_type == "assistant":
                if raw.cwd is None:
                    raw.cwd = _str(obj.get("cwd"))
                if raw.branch is None:
                    raw.branch = _str(obj.get("gitBranch"))
                message = obj.get("message")
                if isinstance(message, dict):
                    if record_type == "user":
                        blocks = _user_blocks(obj, message, text_kind)
                    else:
                        if raw.model is None:
                            model = _str(message.get("model"))
                            if model and not model.startswith("<"):  # not "<synthetic>"
                                raw.model = model
                        blocks = _assistant_blocks(message)
            elif record_type == "custom-title":
                custom_title = _str(obj.get("customTitle")) or custom_title
            elif record_type == "ai-title":
                ai_title = _str(obj.get("aiTitle")) or ai_title
            elif record_type == "agent-name":
                raw.agent_name = _str(obj.get("agentName")) or raw.agent_name
            elif record_type == "pr-link":
                link = _pr_link_block(obj)
                if link is not None:
                    blocks = [link]
            elif not _is_known_unused(record_type):
                raw.n_unknown_records += 1

            if blocks:
                raw.records.append(
                    RawRecord(seq=line.seq, ts=_str(obj.get("timestamp")), blocks=blocks)
                )

        raw.title = custom_title or ai_title
        return raw


def render_tool_input(tool: str, tool_input: dict[str, Any]) -> str:
    """A compact text form of a tool call's input, for ``events.text``.

    ``Bash`` gives the command. A file tool gives the path, then its main content field.
    Any other tool gives compact JSON.
    """
    if tool == "Bash":
        command = tool_input.get("command")
        if isinstance(command, str):
            return command
    elif tool in _FILE_TOOL_CONTENT:
        path = tool_input.get("file_path", tool_input.get("notebook_path"))
        if isinstance(path, str):
            parts = [path]
            content_field = _FILE_TOOL_CONTENT[tool]
            if content_field is not None:
                content = tool_input.get(content_field)
                if isinstance(content, str) and content:
                    parts.append(content)
            edits = tool_input.get("edits")
            if tool == "MultiEdit" and isinstance(edits, list):
                for edit in edits:
                    new = edit.get("new_string") if isinstance(edit, dict) else None
                    if isinstance(new, str) and new:
                        parts.append(new)
            return "\n".join(parts)
    return json.dumps(tool_input, ensure_ascii=False, separators=(",", ":"))


def _subagent_parent(parts: tuple[str, ...]) -> str | None:
    """The parent session id, when the path is that of a subagent transcript."""
    if len(parts) >= 4 and parts[2] == "subagents" and _UUID_RE.fullmatch(parts[1]):
        return parts[1]
    return None


def _is_known_unused(record_type: object) -> bool:
    return isinstance(record_type, str) and (
        record_type in _KNOWN_UNUSED_TYPES or record_type.startswith("reduce-")
    )


def _str(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _user_text_kind(obj: dict[str, Any], text: str, text_kind: str) -> str:
    """The kind of a text in the user role. The first rule that applies decides."""
    origin = obj.get("origin")
    kind: str
    if obj.get("isCompactSummary"):
        kind = KIND_SUMMARY
    elif obj.get("isMeta"):
        kind = KIND_INJECTED
    elif isinstance(origin, dict) and origin.get("kind") not in (None, "human"):
        kind = KIND_INJECTED
    elif text.lstrip()[:1] in ("<", "["):
        kind = KIND_INJECTED
    else:
        kind = text_kind
    return kind


def _user_blocks(obj: dict[str, Any], message: dict[str, Any], text_kind: str) -> list[RawBlock]:
    content = message.get("content")
    if isinstance(content, str):
        content = [{"type": "text", "text": content}]
    if not isinstance(content, list):
        return []
    blocks: list[RawBlock] = []
    for item in content:
        if not isinstance(item, dict):
            continue
        item_type = item.get("type")
        if item_type == "text":
            text = item.get("text")
            if isinstance(text, str) and text.strip():
                blocks.append(RawBlock(kind=_user_text_kind(obj, text, text_kind), text=text))
        elif item_type == "tool_result":
            blocks.append(
                RawBlock(
                    kind=KIND_TOOL_RESULT,
                    text=_result_text(item.get("content")),
                    tool_call_id=_str(item.get("tool_use_id")),
                    is_error=bool(item.get("is_error")),
                )
            )
    return blocks


def _result_text(content: object) -> str:
    """The text of a tool result: a string, or the text blocks of a list. Images are skipped."""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    texts: list[str] = []
    for item in content:
        if isinstance(item, dict) and item.get("type") == "text":
            text = item.get("text")
            if isinstance(text, str):
                texts.append(text)
    return "\n".join(texts)


def _assistant_blocks(message: dict[str, Any]) -> list[RawBlock]:
    content = message.get("content")
    if isinstance(content, str):
        content = [{"type": "text", "text": content}]
    if not isinstance(content, list):
        return []
    blocks: list[RawBlock] = []
    for item in content:
        if not isinstance(item, dict):
            continue
        item_type = item.get("type")
        if item_type == "text":
            text = item.get("text")
            if isinstance(text, str) and text.strip():
                blocks.append(RawBlock(kind=KIND_ANSWER, text=text))
        elif item_type == "thinking":
            # The signature is opaque and is dropped; so is a block with no visible text.
            text = item.get("thinking")
            if isinstance(text, str) and text.strip():
                blocks.append(RawBlock(kind=KIND_THINKING, text=text))
        elif item_type == "tool_use":
            name = _str(item.get("name")) or ""
            tool_input = item.get("input")
            if not isinstance(tool_input, dict):
                tool_input = {}
            blocks.append(
                RawBlock(
                    kind=KIND_TOOL_CALL,
                    text=render_tool_input(name, tool_input),
                    tool=name or None,
                    tool_call_id=_str(item.get("id")),
                    tool_input=tool_input,
                )
            )
    return blocks


def _pr_link_block(obj: dict[str, Any]) -> RawBlock | None:
    url = _str(obj.get("prUrl"))
    repo = _str(obj.get("prRepository"))
    number = obj.get("prNumber")
    if repo is not None and isinstance(number, int):
        ref = f"{repo}#{number}"
    elif url is not None and (match := _PR_URL_RE.search(url)):
        ref = f"{match.group(1)}#{match.group(2)}"
    else:
        return None
    return RawBlock(kind=KIND_LINK, text=f"{ref} {url}" if url else ref, link=(LINK_PR, ref))
