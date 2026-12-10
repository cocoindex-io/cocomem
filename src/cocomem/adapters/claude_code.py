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

from cocomem.adapters.base import Wrapper, iter_records, split_harness_prefix, typed_text_kind
from cocomem.model import (
    KIND_AGENT_MESSAGE,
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
    OP_EDIT,
    STARTED_BY_AGENT,
    STARTED_BY_USER,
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

# Blocks the harness writes at the start of a user-role text.
_WRAPPER_TAGS = frozenset(
    {
        "bash-input",
        "bash-stdout",
        "bash-stderr",
        "system-reminder",
        "ide_opened_file",
        "ide_selection",
        "command-name",
        "command-message",
        "command-args",
        "local-command-stdout",
        "local-command-stderr",
        "local-command-caveat",
        "task-notification",
        "side-sessions-event",
        "ci-monitor-event",
        "create-pr-command",
    }
)
# The wrappers of a slash command the user typed.
_COMMAND_TAGS = frozenset({"command-name", "command-message", "command-args"})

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

    def parse(self, rel_path: PurePath, data: bytes, path: Path | None = None) -> RawSession:
        session_id = self.session_id(rel_path)
        if session_id is None:
            raise ValueError(f"not a Claude Code session file: {rel_path}")
        parent = _subagent_parent(rel_path.parts)
        raw = RawSession(session_id=session_id, parent_session_id=parent)
        text_kind = KIND_PROMPT if parent is None else KIND_TASK
        if parent is not None:
            raw.started_by = STARTED_BY_AGENT
        seen_prompt = False
        seen_links: set[tuple[str, str] | None] = set()
        custom_title: str | None = None
        ai_title: str | None = None

        for seq, obj in iter_records(self.decode(rel_path, data), raw):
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
                        if not seen_prompt and any(b.kind == KIND_PROMPT for b in blocks):
                            # The first prompt says who started the session, when the
                            # record says who sent it.
                            seen_prompt = True
                            if _is_typed(obj):
                                raw.started_by = STARTED_BY_USER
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
                # The same link is written again and again; the first one is the event.
                link = _pr_link_block(obj)
                if link is not None and link.link not in seen_links:
                    seen_links.add(link.link)
                    blocks = [link]
            elif not _is_known_unused(record_type):
                raw.n_unknown_records += 1

            if blocks:
                raw.records.append(RawRecord(seq=seq, ts=_str(obj.get("timestamp")), blocks=blocks))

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


def _origin_kind(obj: dict[str, Any]) -> object:
    origin = obj.get("origin")
    return origin.get("kind") if isinstance(origin, dict) else None


def _is_typed(obj: dict[str, Any]) -> bool:
    """Whether a user record says that a person typed it."""
    return _origin_kind(obj) == "human" or obj.get("promptSource") == "typed"


def _record_text_kind(obj: dict[str, Any]) -> str | None:
    """The kind the fields of a user record give all its texts, or None when they give none.

    The first rule that applies decides.
    """
    origin_kind = _origin_kind(obj)
    if obj.get("isCompactSummary"):
        return KIND_SUMMARY
    if origin_kind == "peer":
        return KIND_AGENT_MESSAGE
    if obj.get("isMeta") or origin_kind not in (None, "human"):
        return KIND_INJECTED
    if obj.get("promptSource") == "system":
        return KIND_INJECTED
    return None


def _slash_command(wrappers: list[Wrapper]) -> str | None:
    """The slash command the wrappers record, as the user typed it: ``/name args``."""
    name = _wrapper_content(wrappers, "command-name")
    if not name:
        return None
    args = _wrapper_content(wrappers, "command-args")
    return f"{name} {args}" if args else name


def _wrapper_content(wrappers: list[Wrapper], tag: str) -> str | None:
    return next((w.content.strip() for w in wrappers if w.tag == tag), None)


def _user_text_blocks(obj: dict[str, Any], text: str, text_kind: str) -> list[RawBlock]:
    """The blocks of one text in the user role.

    The fields of the record decide first. Otherwise the harness wrappers at the start of
    the text are one ``injected`` block, and what follows them is what the user typed.
    """
    record_kind = _record_text_kind(obj)
    if record_kind is not None:
        return [RawBlock(kind=record_kind, text=text)]
    wrappers, harness_text, rest = split_harness_prefix(text, _WRAPPER_TAGS)
    blocks: list[RawBlock] = []
    command = None if rest else _slash_command(wrappers)
    if command is not None:
        # The user typed the command; its wrappers are the form the harness stores it in.
        harness_text = "\n".join(w.raw for w in wrappers if w.tag not in _COMMAND_TAGS)
    if harness_text:
        blocks.append(RawBlock(kind=KIND_INJECTED, text=harness_text))
    if command is not None:
        blocks.append(RawBlock(kind=text_kind, text=command))
    elif rest:
        blocks.append(RawBlock(kind=typed_text_kind(rest, text_kind), text=rest))
    return blocks


def _shell_changes(obj: dict[str, Any]) -> list[tuple[str, str]] | None:
    """The files a shell command changed, when the record of its result lists them."""
    result = obj.get("toolUseResult")
    diff = result.get("bashEditDiff") if isinstance(result, dict) else None
    if not isinstance(diff, dict):
        return None
    paths: list[object] = []
    files = diff.get("files")
    if isinstance(files, list):
        paths += [item.get("filePath") for item in files if isinstance(item, dict)]
    changed = diff.get("changedFiles")
    if isinstance(changed, list):
        paths += changed
    unique = dict.fromkeys(path for path in paths if isinstance(path, str) and path)
    return [(path, OP_EDIT) for path in unique] or None


def _user_blocks(obj: dict[str, Any], message: dict[str, Any], text_kind: str) -> list[RawBlock]:
    content = message.get("content")
    if isinstance(content, str):
        content = [{"type": "text", "text": content}]
    if not isinstance(content, list):
        return []
    shell_changes = _shell_changes(obj)
    blocks: list[RawBlock] = []
    for item in content:
        if not isinstance(item, dict):
            continue
        item_type = item.get("type")
        if item_type == "text":
            text = item.get("text")
            if isinstance(text, str) and text.strip():
                blocks += _user_text_blocks(obj, text, text_kind)
        elif item_type == "tool_result":
            blocks.append(
                RawBlock(
                    kind=KIND_TOOL_RESULT,
                    text=_result_text(item.get("content")),
                    tool_call_id=_str(item.get("tool_use_id")),
                    is_error=bool(item.get("is_error")),
                    # The record describes one result, so the first result block is it.
                    shell_changes=shell_changes,
                )
            )
            shell_changes = None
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
