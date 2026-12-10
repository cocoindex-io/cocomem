"""The adapter of GitHub Copilot Chat in VS Code (the editor's own chat sessions).

A source root is a VS Code user folder (``.../Code/User``). Chat sessions are in
``workspaceStorage/<hash>/chatSessions/<session id>.jsonl``, and those of a window with no
folder in ``globalStorage/emptyWindowChatSessions/``. Older versions wrote ``<id>.json``,
one JSON document per session, in the same folders.

A ``.jsonl`` file is a mutation log, not a list of records: its first line is the whole
session ``{kind: 0, v: <state>}``, and each later line changes the state: ``kind`` 1 sets
the value at the path ``k``, 2 pushes the items ``v`` onto the array at ``k`` after cutting
it to ``i`` items when ``i`` is given, and 3 deletes the value at ``k``. ``decode`` replays
the log, and writes the session out as JSON Lines: line 0 is the session without its
requests, and line ``n`` is request ``n - 1`` with its response. So a request is one
record, and ``read --raw`` shows it whole.
"""

from __future__ import annotations

import json
import os
import re
import sys
from datetime import UTC, datetime
from pathlib import Path, PurePath
from typing import Any
from urllib.parse import unquote, urlparse

from cocomem.adapters.base import (
    DecodeError,
    iter_records,
    jsonl,
    parse_json,
    typed_text_kind,
)
from cocomem.model import (
    KIND_ANSWER,
    KIND_FILE_CHANGE,
    KIND_INJECTED,
    KIND_PROMPT,
    KIND_THINKING,
    KIND_TOOL_CALL,
    KIND_TOOL_RESULT,
    OP_DELETE,
    OP_EDIT,
    OP_READ,
    OP_WRITE,
    STARTED_BY_USER,
    RawBlock,
    RawRecord,
    RawSession,
)

_WORKSPACES = "workspaceStorage"
_CHAT_SESSIONS = "chatSessions"
_GLOBAL = "globalStorage"
_EMPTY_WINDOW = "emptyWindowChatSessions"
_SESSION_FILE_RE = re.compile(r"(?P<id>[^/\\]+)\.(?P<ext>jsonl|json)")

# Mutation log entry kinds.
_INITIAL, _SET, _PUSH, _DELETE = 0, 1, 2, 3

# Response parts that carry nothing to index: UI state, progress, buttons.
_KNOWN_UNUSED_PARTS = frozenset(
    {
        "autoModeResolution",
        "clearToPreviousToolInvocation",
        "codeblockUri",
        "command",
        "confirmation",
        "disabledClaudeHooks",
        "elicitationSerialized",
        "extensions",
        "hook",
        "info",
        "inlineReference",
        "markdownVuln",
        "mcpServersStarting",
        "multiDiffData",
        "planReview",
        "progressMessage",
        "progressTaskSerialized",
        "pullRequest",
        "questionCarousel",
        "systemNotification",
        "treeData",
        "undoStop",
        "warning",
        "externalEdit",
        "workspaceEdit",
    }
)

# Tools that read or change one file named in their input, by the input key of the path.
# Both names of a Copilot tool occur: the name the model sees and the id of the tool.
_READ_TOOLS = frozenset({"read_file", "copilot_readFile"})
_WRITE_TOOLS = frozenset({"create_file", "copilot_createFile"})
_EDIT_TOOLS = frozenset(
    {
        "replace_string_in_file",
        "copilot_replaceString",
        "insert_edit_into_file",
        "copilot_insertEdit",
        "edit_notebook_file",
        "copilot_editNotebook",
    }
)
_MULTI_EDIT_TOOLS = frozenset({"multi_replace_string_in_file", "copilot_multiReplaceString"})
_PATCH_TOOLS = frozenset({"apply_patch", "copilot_applyPatch"})
_TERMINAL_TOOLS = frozenset({"run_in_terminal"})
_PATCH_FILE_RE = re.compile(r"^\*\*\* (Add|Update|Delete) File: (.+?)\s*$", re.MULTILINE)
_PATCH_OPS = {"Add": OP_WRITE, "Update": OP_EDIT, "Delete": OP_DELETE}
_MCP_NAME_RE = re.compile(r"[^a-z0-9_.-]+")


def _user_folders() -> list[Path]:
    """The user folders of VS Code and VS Code Insiders on this platform."""
    home = Path.home()
    if sys.platform == "darwin":
        base = home / "Library" / "Application Support"
    elif sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or home / "AppData" / "Roaming")
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config")
    return [base / "Code" / "User", base / "Code - Insiders" / "User"]


def _has_chat_sessions(user: Path) -> bool:
    if (user / _GLOBAL / _EMPTY_WINDOW).is_dir():
        return True
    try:
        return any((d / _CHAT_SESSIONS).is_dir() for d in (user / _WORKSPACES).iterdir())
    except OSError:
        return False


class CopilotChatAdapter:
    agent = "copilot-chat"

    def default_roots(self) -> list[Path]:
        return [user for user in _user_folders() if _has_chat_sessions(user)]

    def is_dir_included(self, rel_dir: PurePath) -> bool:
        parts = rel_dir.parts
        if not parts:
            return True
        if parts[0] == _WORKSPACES:
            return len(parts) <= 2 or (len(parts) == 3 and parts[2] == _CHAT_SESSIONS)
        if parts[0] == _GLOBAL:
            return len(parts) == 1 or (len(parts) == 2 and parts[1] == _EMPTY_WINDOW)
        return False

    def session_id(self, rel_path: PurePath) -> str | None:
        parts = rel_path.parts
        in_workspace = len(parts) == 4 and parts[0] == _WORKSPACES and parts[2] == _CHAT_SESSIONS
        in_empty_window = len(parts) == 3 and parts[0] == _GLOBAL and parts[1] == _EMPTY_WINDOW
        if not (in_workspace or in_empty_window):
            return None
        match = _SESSION_FILE_RE.fullmatch(parts[-1])
        return match.group("id") if match else None

    def preference(self, rel_path: PurePath) -> tuple[Any, ...]:
        # The mutation log is the newer form; a .json next to it is what it replaced.
        return (not rel_path.name.endswith(".jsonl"), str(rel_path))

    def decode(self, rel_path: PurePath, data: bytes) -> bytes:
        if rel_path.name.endswith(".jsonl"):
            state = _replay(data)
        else:
            if not data.strip():
                return b""  # a file still being written
            state = parse_json(data.decode("utf-8", errors="replace"))
            if not isinstance(state, dict):
                raise DecodeError(f"{rel_path}: not a JSON object")
        if state is None:
            return b""
        requests = state.get("requests")
        header = {key: value for key, value in state.items() if key != "requests"}
        items = requests if isinstance(requests, list) else []
        return jsonl([header, *items])

    def parse(self, rel_path: PurePath, data: bytes, path: Path | None = None) -> RawSession:
        session_id = self.session_id(rel_path)
        if session_id is None:
            raise ValueError(f"not a Copilot Chat session file: {rel_path}")
        raw = RawSession(session_id=session_id)
        for seq, obj in iter_records(self.decode(rel_path, data), raw):
            if seq == 0:
                _read_header(raw, obj, path)
                continue
            blocks, known = _request_blocks(obj)
            if raw.started_by is None and any(b.kind == KIND_PROMPT for b in blocks):
                raw.started_by = STARTED_BY_USER
            if raw.model is None:
                raw.model = _str(obj.get("modelId"))
            if not known:
                raw.n_unknown_records += 1
            if blocks:
                ts = _time(obj.get("timestamp"))
                raw.records.append(RawRecord(seq=seq, ts=ts, blocks=blocks))
        return raw


# --- the mutation log -------------------------------------------------------------------


def _replay(data: bytes) -> dict[str, Any] | None:
    """The session state a mutation log ends with; None before its first entry is written.

    Only complete lines count. An entry that does not parse, or whose path is not in the
    state, is skipped: the rest of the log still applies.
    """
    end = data.rfind(b"\n")
    lines = data[:end].split(b"\n") if end >= 0 else []
    state: dict[str, Any] | None = None
    for line in lines:
        entry = parse_json(line.decode("utf-8", errors="replace")) if line.strip() else None
        if not isinstance(entry, dict):
            continue
        kind = entry.get("kind")
        if kind == _INITIAL:
            value = entry.get("v")
            state = value if isinstance(value, dict) else None
            continue
        if state is None:
            continue
        key = entry.get("k")
        if not isinstance(key, list) or not key:
            continue
        if kind == _SET:
            _set(state, key, entry.get("v"), delete=False)
        elif kind == _DELETE:
            _set(state, key, None, delete=True)
        elif kind == _PUSH:
            _push(state, key, entry.get("v"), entry.get("i"))
    return state


def _parent(state: Any, path: list[Any]) -> Any:
    """The container that holds the last element of ``path``, or None when it is missing."""
    current = state
    for step in path[:-1]:
        if isinstance(current, dict) and isinstance(step, str):
            current = current.get(step)
        elif isinstance(current, list) and isinstance(step, int) and 0 <= step < len(current):
            current = current[step]
        else:
            return None
    return current


def _set(state: Any, path: list[Any], value: Any, *, delete: bool) -> None:
    parent = _parent(state, path)
    last = path[-1]
    if isinstance(parent, dict) and isinstance(last, str):
        if delete:
            parent.pop(last, None)
        else:
            parent[last] = value
    elif isinstance(parent, list) and isinstance(last, int) and last >= 0:
        # As in JavaScript: setting past the end extends the array, with holes as null.
        if last >= len(parent):
            parent.extend([None] * (last + 1 - len(parent)))
        parent[last] = None if delete else value


def _push(state: Any, path: list[Any], values: Any, start: Any) -> None:
    parent = _parent(state, path)
    last = path[-1]
    if isinstance(parent, dict) and isinstance(last, str):
        target = parent.get(last)
        if not isinstance(target, list):
            target = []
            parent[last] = target
    elif isinstance(parent, list) and isinstance(last, int) and 0 <= last < len(parent):
        target = parent[last]
        if not isinstance(target, list):
            target = []
            parent[last] = target
    else:
        return
    if isinstance(start, int) and start >= 0:
        del target[start:]
    if isinstance(values, list):
        target.extend(values)


# --- the session ------------------------------------------------------------------------


def _read_header(raw: RawSession, header: dict[str, Any], path: Path | None) -> None:
    raw.title = _str(header.get("customTitle"))
    raw.cwd = _uri_path(header.get("workingDirectory")) or _workspace_folder(path)


def _workspace_folder(path: Path | None) -> str | None:
    """The folder of the window a session belongs to, from ``workspace.json`` next to its
    ``chatSessions`` folder. A multi-root workspace gives its first folder."""
    if path is None or path.parent.name != _CHAT_SESSIONS:
        return None
    try:
        data = json.loads((path.parent.parent / "workspace.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    folder = _uri_path(data.get("folder"))
    if folder is not None:
        return folder
    workspace_file = _uri_path(data.get("workspace") or data.get("configuration"))
    if workspace_file is None:
        return None
    try:
        workspace = json.loads(Path(workspace_file).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    folders = workspace.get("folders") if isinstance(workspace, dict) else None
    first = folders[0] if isinstance(folders, list) and folders else None
    if not isinstance(first, dict):
        return None
    if isinstance(first.get("path"), str) and first["path"]:
        base = os.path.dirname(workspace_file)
        return os.path.normpath(os.path.join(base, first["path"]))
    return _uri_path(first.get("uri"))


def _request_blocks(request: dict[str, Any]) -> tuple[list[RawBlock], bool]:
    """The blocks of one request and its response, and whether every part kind is known."""
    blocks: list[RawBlock] = []
    harness = _harness_text(request.get("variableData"))
    if harness:
        blocks.append(RawBlock(kind=KIND_INJECTED, text=harness))
    message = request.get("message")
    text = _str(message.get("text")) if isinstance(message, dict) else _str(message)
    if text and text.strip():
        if request.get("isSystemInitiated") is True:
            blocks.append(RawBlock(kind=KIND_INJECTED, text=text))
        else:
            blocks.append(RawBlock(kind=typed_text_kind(text, KIND_PROMPT), text=text))
    response = request.get("response")
    known = True
    answer: list[str] = []

    def flush() -> None:
        joined = "".join(answer).strip()
        if joined:
            blocks.append(RawBlock(kind=KIND_ANSWER, text=joined))
        answer.clear()

    for part in response if isinstance(response, list) else []:
        if not isinstance(part, dict):
            continue
        kind = part.get("kind")
        if kind is None or kind == "markdownContent":
            markdown = part.get("content") if kind == "markdownContent" else part
            value = markdown.get("value") if isinstance(markdown, dict) else None
            if isinstance(value, str):
                answer.append(value)
            continue
        flush()
        if kind == "thinking":
            value = part.get("value")
            thought = "".join(value) if isinstance(value, list) else value
            if isinstance(thought, str) and thought.strip():
                blocks.append(RawBlock(kind=KIND_THINKING, text=thought.strip()))
        elif kind == "toolInvocationSerialized":
            blocks.extend(_tool_blocks(part))
        elif kind in ("textEditGroup", "notebookEditGroup"):
            file_path = _uri_path(part.get("uri"))
            if file_path is not None:
                done = part.get("done")
                blocks.append(
                    RawBlock(
                        kind=KIND_FILE_CHANGE,
                        text=f"edit {file_path}",
                        changes=[(file_path, OP_EDIT)],
                        ok=done if isinstance(done, bool) else None,
                    )
                )
        elif kind not in _KNOWN_UNUSED_PARTS:
            known = False
    flush()
    return blocks, known


def _harness_text(variable_data: Any) -> str:
    """Instructions the editor attached to a request: instruction text, and the names of
    prompt and instruction files. Attached files and selections are context, not text."""
    variables = variable_data.get("variables") if isinstance(variable_data, dict) else None
    texts: list[str] = []
    for variable in variables if isinstance(variables, list) else []:
        if not isinstance(variable, dict):
            continue
        kind = variable.get("kind")
        if kind == "promptText":
            value = _str(variable.get("value"))
            if value and value.strip():
                texts.append(value.strip())
        elif kind == "promptFile":
            file_path = _uri_path(variable.get("value"))
            if file_path is not None:
                texts.append(f"instructions file {file_path}")
    return "\n\n".join(texts)


def _tool_blocks(part: dict[str, Any]) -> list[RawBlock]:
    """A tool call and, when the log has one, its result."""
    tool = _tool_name(part)
    call_id = _str(part.get("toolCallId"))
    data = part.get("toolSpecificData")
    data = data if isinstance(data, dict) else {}
    details = part.get("resultDetails")
    tool_input = _tool_input(data, details)
    shell_command: str | None = None
    result_text = ""
    is_error = False

    if data.get("kind") == "terminal":
        line = data.get("commandLine")
        if isinstance(line, dict):
            shell_command = next(
                (
                    line[key]
                    for key in ("toolEdited", "userEdited", "original")
                    if isinstance(line.get(key), str) and line[key]
                ),
                None,
            )
        output = data.get("terminalCommandOutput")
        if isinstance(output, dict) and isinstance(output.get("text"), str):
            result_text = output["text"]
        state = data.get("terminalCommandState")
        exit_code = state.get("exitCode") if isinstance(state, dict) else None
        is_error = isinstance(exit_code, int) and exit_code != 0
    elif tool in _TERMINAL_TOOLS:
        command = tool_input.get("command") if tool_input else None
        shell_command = command if isinstance(command, str) else None

    if isinstance(details, dict):
        outputs = details.get("output")
        texts = [
            item["value"]
            for item in (outputs if isinstance(outputs, list) else [])
            if isinstance(item, dict)
            and item.get("type") == "embed"
            and item.get("isText") is True
            and isinstance(item.get("value"), str)
        ]
        result_text = result_text or "\n".join(texts)
        is_error = is_error or details.get("isError") is True
    error = part.get("resultError")
    if error:
        is_error = True
        result_text = result_text or (error if isinstance(error, str) else _compact(error))
    if not result_text:
        result_text = _markdown_text(part.get("pastTenseMessage"))

    if shell_command is not None:
        text = shell_command
    elif tool_input:
        text = _compact(tool_input)
    else:
        text = _markdown_text(part.get("invocationMessage")) or (tool or "")
    call = RawBlock(
        kind=KIND_TOOL_CALL,
        text=text,
        tool=tool,
        tool_call_id=call_id,
        tool_input=tool_input,
        shell_command=shell_command,
        file_ops=_file_ops(tool, tool_input, details),
    )
    blocks = [call]
    if result_text or part.get("isComplete") is True:
        blocks.append(
            RawBlock(
                kind=KIND_TOOL_RESULT,
                text=result_text,
                tool=tool,
                tool_call_id=call_id,
                is_error=is_error,
            )
        )
    return blocks


def _tool_name(part: dict[str, Any]) -> str | None:
    """The tool's id. An MCP tool, which VS Code names ``mcp_<server>_<tool>``, is
    ``mcp__<server>__<tool>`` as in Claude Code."""
    tool_id = _str(part.get("toolId"))
    source = part.get("source")
    if tool_id is None or not isinstance(source, dict) or source.get("type") != "mcp":
        return tool_id
    label = _str(source.get("serverLabel")) or _str(source.get("label"))
    if label is None:
        return tool_id
    server = _MCP_NAME_RE.sub("_", label.lower())
    prefix = f"mcp_{server}_"
    if tool_id.startswith(prefix) and len(tool_id) > len(prefix):
        return f"mcp__{server}__{tool_id[len(prefix) :]}"
    return tool_id


def _tool_input(data: dict[str, Any], details: Any) -> dict[str, Any] | None:
    """The input of a tool call, when the log keeps it: the input the user confirmed, or
    the input shown with the result."""
    if data.get("kind") == "input":
        raw_input = data.get("rawInput")
        if isinstance(raw_input, dict):
            return raw_input
        if raw_input is not None:
            return {"input": raw_input}
    if isinstance(details, dict) and isinstance(details.get("input"), str):
        parsed = parse_json(details["input"])
        return parsed if isinstance(parsed, dict) else {"input": details["input"]}
    return None


def _file_ops(
    tool: str | None, tool_input: dict[str, Any] | None, details: Any
) -> list[tuple[str, str]] | None:
    """The files a call to a file tool read or changed. None for any other tool."""
    if tool is None:
        return None
    given = tool_input or {}

    def path_of(item: Any) -> str | None:
        if not isinstance(item, dict):
            return None
        value = item.get("filePath", item.get("path"))
        return value if isinstance(value, str) and value else _uri_path(value)

    if tool in _READ_TOOLS:
        paths = [path_of(given)]
        if isinstance(details, list):  # the files the result points to
            paths += [_uri_path(item) for item in details]
        return [(p, OP_READ) for p in dict.fromkeys(paths) if p]
    if tool in _WRITE_TOOLS or tool in _EDIT_TOOLS:
        p = path_of(given)
        return [(p, OP_WRITE if tool in _WRITE_TOOLS else OP_EDIT)] if p else []
    if tool in _MULTI_EDIT_TOOLS:
        items = given.get("replacements")
        paths = [path_of(item) for item in (items if isinstance(items, list) else [])]
        return [(p, OP_EDIT) for p in dict.fromkeys(paths) if p]
    if tool in _PATCH_TOOLS:
        patch = given.get("input")
        if not isinstance(patch, str):
            return []
        return [(p, _PATCH_OPS[op]) for op, p in _PATCH_FILE_RE.findall(patch)]
    return None


# --- values -----------------------------------------------------------------------------


def _str(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _compact(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _markdown_text(value: object) -> str:
    """The text of a string or of a markdown string ``{value, ...}``."""
    if isinstance(value, str):
        return value
    if isinstance(value, dict) and isinstance(value.get("value"), str):
        return str(value["value"])
    return ""


def _time(value: object) -> str | None:
    """An epoch time in milliseconds as ISO 8601 UTC with milliseconds."""
    if not isinstance(value, int | float) or isinstance(value, bool) or value <= 0:
        return None
    try:
        moment = datetime.fromtimestamp(value / 1000, tz=UTC)
    except (OverflowError, OSError, ValueError):
        return None
    return moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z"


def _uri_path(value: object) -> str | None:
    """The file system path of a URI: a ``file:`` or ``vscode-remote:`` URI string, a
    serialized URI ``{scheme, path, fsPath}``, or a location ``{uri, range}``."""
    if isinstance(value, dict):
        if "uri" in value and "scheme" not in value:
            return _uri_path(value.get("uri"))
        scheme = value.get("scheme")
        if scheme not in ("file", "vscode-remote"):
            return None
        for key in ("fsPath", "path"):
            text = value.get(key)
            if isinstance(text, str) and text:
                return text
        return None
    if not isinstance(value, str) or not value:
        return None
    parsed = urlparse(value)
    if parsed.scheme not in ("file", "vscode-remote") or not parsed.path:
        return None
    return unquote(parsed.path)
