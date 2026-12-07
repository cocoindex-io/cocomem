"""Turn a ``RawSession`` into the rows one session contributes to the store.

Shared by all adapters. A pure function of its arguments: it reads no file and no clock.
The rules, in order: turns, tool pairing, file touches, commands, links, echo removal,
redaction, caps. Redaction runs on the full text and caps come last, so a cap cannot cut
a secret in a way that hides it from the patterns.

Every string a row takes from the log is redacted, once, and what is derived from it
(a turn's prompt, a command's program) is derived from the redacted form. A time is not
redacted: it is stored only when it has the form of a time.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from cocomem.model import (
    KIND_ANSWER,
    KIND_COMMAND,
    KIND_FILE_CHANGE,
    KIND_LINK,
    KIND_PROMPT,
    KIND_TASK,
    KIND_TOOL_CALL,
    KIND_TOOL_RESULT,
    LINK_COMMIT,
    LINK_PR,
    OP_EDIT,
    OP_READ,
    OP_WRITE,
    Checkout,
    CommandRow,
    EventRow,
    FileTouchRow,
    LinkRow,
    RawBlock,
    RawSession,
    SessionRow,
    SessionRows,
    TurnRow,
)
from cocomem.redact import redact

if TYPE_CHECKING:
    from cocomem.settings import SourceSpec

TOOL_TEXT_CAP = 4_000  # tool_call and tool_result
TEXT_CAP = 16_000  # every other kind
ECHO_PLACEHOLDER = "[cocomem output omitted]"

_TURN_START_KINDS = (KIND_PROMPT, KIND_TASK)

# A cocomem read command in the text of a tool call's input. It is matched on the text,
# not on a parsed command, so it also finds a command inside a quoted string of a script.
_ECHO_RE = re.compile(r"(?<![\w.-])cocomem\s+(search|read|sessions|query|brief|describe)\b")
_ECHO_TOOL_PREFIX = "mcp__cocomem__"

_FILE_TOOL_OPS = {
    "Read": OP_READ,
    "Edit": OP_EDIT,
    "MultiEdit": OP_EDIT,
    "NotebookEdit": OP_EDIT,
    "Write": OP_WRITE,
}

_PR_URL_RE = re.compile(r"https://github\.com/([\w.-]+)/([\w.-]+)/pull/(\d+)")
# The first line `git commit` prints: "[<branch> <hash>] <subject>".
_COMMIT_RE = re.compile(
    r"^\[(?:detached HEAD|[^\]\s]+)(?: \(root-commit\))? ([0-9a-f]{7,40})\]", re.MULTILINE
)
_GIT_RE = re.compile(r"\bgit\b")

_CD_PREFIX_RE = re.compile(r"""cd\s+(?:"[^"]*"|'[^']*'|[^\s;&|]+)\s*(?:&&|;)\s*""")
# A `NAME=value` assignment and what separates it from the next word. It is matched at the
# end of the command too, so that an assignment is never taken for the program.
_ENV_PREFIX_RE = re.compile(
    r"""[A-Za-z_][A-Za-z0-9_]*=(?:"[^"]*"|'[^']*'|\$\([^)]*\)|[^\s;&|"'])*"""
    r"""(?:\s*(?:&&|;)\s*|\s+|$)"""
)
_ASSIGNMENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
_FIRST_WORD_RE = re.compile(r"""(?:"([^"]*)"|'([^']*)'|([^\s;&|()<>]+))""")

# An ISO 8601 date and time, as both agents write it.
_TIMESTAMP_RE = re.compile(
    r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?"
)


@dataclass
class _Turn:
    """What is known of one turn while its records are read."""

    turn: int
    first_seq: int
    last_seq: int
    started_at: str | None
    ended_at: str | None
    prompt_parts: list[str] = field(default_factory=list)  # redacted
    answer: str | None = None
    n_tool_calls: int = 0
    edited: set[str] = field(default_factory=set)


def normalize(
    raw: RawSession, checkout: Checkout, src: SourceSpec, raw_path: str, raw_compressed: bool
) -> SessionRows:
    source = src.name
    session_id = raw.session_id

    # Tool pairing: a result finds its call, and a call its result, by the call id.
    calls: dict[str, RawBlock] = {}
    result_failed: dict[str, bool] = {}
    for record in raw.records:
        for block in record.blocks:
            if block.tool_call_id is None:
                continue
            if block.kind == KIND_TOOL_CALL:
                calls.setdefault(block.tool_call_id, block)
            elif block.kind == KIND_TOOL_RESULT:
                result_failed.setdefault(block.tool_call_id, block.is_error)
    echo_call_ids = {call_id for call_id, call in calls.items() if is_cocomem_call(call)}

    events: list[EventRow] = []
    turns: list[_Turn] = []
    file_touches: list[FileTouchRow] = []
    commands: list[CommandRow] = []
    links: dict[tuple[str, str], LinkRow] = {}
    current: _Turn | None = None
    n_tool_calls = 0
    started_at: str | None = None
    last_event_at: str | None = None

    for record in raw.records:
        if not record.blocks:
            continue
        seq, ts = record.seq, _timestamp(record.ts)
        if ts is not None:
            started_at = started_at or ts
            last_event_at = ts

        # A record with a prompt or task block starts a turn; all its blocks belong to it.
        if any(b.kind in _TURN_START_KINDS for b in record.blocks):
            current = _Turn(
                turn=len(turns), first_seq=seq, last_seq=seq, started_at=ts, ended_at=ts
            )
            turns.append(current)
        elif current is not None:
            current.last_seq = seq
            current.ended_at = ts or current.ended_at
        turn = current.turn if current is not None else None

        for index, block in enumerate(record.blocks):
            kind = block.kind
            text = block.text
            tool = block.tool
            call = calls.get(block.tool_call_id) if block.tool_call_id is not None else None
            found: list[tuple[str, str]] = []

            if kind == KIND_TOOL_RESULT:
                if tool is None and call is not None:
                    tool = call.tool
                if block.tool_call_id in echo_call_ids:
                    # Output of cocomem itself holds text of older sessions. Stored, it
                    # would be found again by every later search, and its links would be
                    # taken for this session's.
                    text = ECHO_PLACEHOLDER
                else:
                    found = list(_result_links(text, call))
            elif kind == KIND_LINK and block.link is not None:
                found = [block.link]
            for link_kind, ref in found:
                ref = redact(ref)
                links.setdefault(
                    (link_kind, ref), LinkRow(source, session_id, link_kind, ref, seq, ts)
                )

            redacted = redact(text)
            stored, truncated = _capped(redacted, kind)
            events.append(
                EventRow(
                    source=source,
                    session_id=session_id,
                    seq=seq,
                    block=index,
                    turn=turn,
                    ts=ts,
                    kind=kind,
                    tool=_redacted(tool),
                    text=stored,
                    truncated=int(truncated),
                    is_error=int(block.is_error),
                )
            )

            touched: list[tuple[str, str]] = []
            if kind == KIND_TOOL_CALL:
                n_tool_calls += 1
                if current is not None:
                    current.n_tool_calls += 1
                tool_input = block.tool_input or {}
                op = _FILE_TOOL_OPS.get(tool or "")
                if op is not None:
                    path = tool_input.get("file_path", tool_input.get("notebook_path"))
                    if isinstance(path, str) and path:
                        touched.append((path, op))
                command = tool_input.get("command")
                if tool == "Bash" and isinstance(command, str):
                    failed = (
                        result_failed.get(block.tool_call_id)
                        if block.tool_call_id is not None
                        else None
                    )
                    # The event text of a Bash call is its command, already redacted.
                    safe_command = redacted if command == text else redact(command)
                    commands.append(
                        CommandRow(
                            source=source,
                            session_id=session_id,
                            seq=seq,
                            block=index,
                            turn=turn,
                            ts=ts,
                            command=_capped(safe_command, kind)[0],
                            program=command_program(safe_command),
                            ok=None if failed is None else int(not failed),
                        )
                    )
            elif kind == KIND_COMMAND:
                commands.append(
                    CommandRow(
                        source=source,
                        session_id=session_id,
                        seq=seq,
                        block=index,
                        turn=turn,
                        ts=ts,
                        command=stored,
                        program=command_program(redacted),
                        ok=int(not block.is_error),
                    )
                )
            elif kind == KIND_FILE_CHANGE:
                touched.extend(block.changes or [])
            elif kind == KIND_ANSWER and current is not None:
                current.answer = stored
            elif kind in _TURN_START_KINDS and current is not None:
                current.prompt_parts.append(redacted)

            seen_paths: set[str] = set()
            for path, op in touched:
                abs_path = _absolute_path(path, raw.cwd)
                safe_abs_path = redact(abs_path)
                if safe_abs_path in seen_paths:
                    continue
                seen_paths.add(safe_abs_path)
                file_touches.append(
                    FileTouchRow(
                        source=source,
                        session_id=session_id,
                        seq=seq,
                        block=index,
                        abs_path=safe_abs_path,
                        turn=turn,
                        ts=ts,
                        path=redact(relative_path(abs_path, checkout.checkout_root)),
                        op=op,
                    )
                )
                if current is not None and op in (OP_EDIT, OP_WRITE):
                    current.edited.add(safe_abs_path)

    turn_rows = [
        TurnRow(
            source=source,
            session_id=session_id,
            turn=t.turn,
            first_seq=t.first_seq,
            last_seq=t.last_seq,
            started_at=t.started_at,
            ended_at=t.ended_at,
            prompt=_capped("\n\n".join(t.prompt_parts), KIND_PROMPT)[0],
            answer=t.answer,
            n_tool_calls=t.n_tool_calls,
            n_files_edited=len(t.edited),
        )
        for t in turns
    ]
    session = SessionRow(
        source=source,
        session_id=session_id,
        agent=src.agent,
        parent_session_id=_redacted(raw.parent_session_id),
        agent_name=_redacted(raw.agent_name),
        project_id=checkout.project_id,
        project_name=checkout.project_name,
        cwd=_redacted(raw.cwd),
        branch=_redacted(raw.branch),
        title=_redacted(raw.title),
        model=_redacted(raw.model),
        started_at=started_at,
        last_event_at=last_event_at,
        n_records=raw.n_records,
        n_events=len(events),
        # A subagent transcript holds no text the user typed.
        n_prompts=len(turns) if raw.parent_session_id is None else 0,
        n_tool_calls=n_tool_calls,
        n_unknown_records=raw.n_unknown_records,
        n_bad_lines=raw.n_bad_lines,
        raw_path=raw_path,
        raw_compressed=int(raw_compressed),
    )
    return SessionRows(
        session=session,
        events=events,
        turns=turn_rows,
        file_touches=file_touches,
        commands=commands,
        links=list(links.values()),
    )


def is_cocomem_call(call: RawBlock) -> bool:
    """Whether a tool call is to cocomem itself: its MCP tools, or a cocomem read command."""
    if call.tool is not None and call.tool.startswith(_ECHO_TOOL_PREFIX):
        return True
    return any("cocomem" in text and _ECHO_RE.search(text) for text in _input_texts(call))


def command_program(command: str) -> str:
    """The program a shell command runs: its first word, after any leading ``cd <dir> &&``
    and ``NAME=value`` assignments. A path gives its last component.

    The caller passes the redacted command, so the program cannot hold a secret. A command
    that is only assignments has no program.
    """
    rest = command.lstrip(" \t\n(")  # also the opening of a subshell
    while True:
        match = _CD_PREFIX_RE.match(rest) or _ENV_PREFIX_RE.match(rest)
        if match is None:
            break
        rest = rest[match.end() :]
    word = _FIRST_WORD_RE.match(rest)
    if word is None:
        return ""
    program = next(group for group in word.groups() if group is not None)
    if _ASSIGNMENT_RE.match(program):
        return ""  # an assignment in a form the prefix rule does not know
    return program.rstrip("/").rsplit("/", 1)[-1]


def relative_path(abs_path: str, checkout_root: str | None) -> str:
    """``abs_path`` relative to the checkout root when it is under it, else unchanged."""
    if not checkout_root:
        return abs_path
    root = os.path.normpath(checkout_root)
    path = os.path.normpath(abs_path)
    prefix = root if root.endswith(os.sep) else root + os.sep
    if path.startswith(prefix) and len(path) > len(prefix):
        return path[len(prefix) :]
    return abs_path


def _absolute_path(path: str, cwd: str | None) -> str:
    """The path as the agent used it; a relative one is resolved against the session's cwd."""
    if os.path.isabs(path) or not cwd:
        return path
    return os.path.normpath(os.path.join(cwd, path))


def _redacted(value: str | None) -> str | None:
    return None if value is None else redact(value)


def _timestamp(value: str | None) -> str | None:
    """The time of a record when it has the form of a time, else None."""
    return value if value is not None and _TIMESTAMP_RE.fullmatch(value) else None


def _capped(text: str, kind: str) -> tuple[str, bool]:
    """A redacted text cut to the cap of its kind, and whether the cap cut it."""
    cap = TOOL_TEXT_CAP if kind in (KIND_TOOL_CALL, KIND_TOOL_RESULT) else TEXT_CAP
    if len(text) > cap:
        return text[:cap], True
    return text, False


def _input_texts(call: RawBlock) -> Iterator[str]:
    """Every text of a tool call's input: its rendered form and each string value in it."""
    yield call.text
    if call.tool_input is not None:
        yield from _strings(call.tool_input)


def _strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def _result_links(text: str, call: RawBlock | None) -> Iterator[tuple[str, str]]:
    """The links a tool result mentions, as (kind, ref).

    A pull-request URL counts anywhere. A commit hash counts only in the form `git commit`
    prints, and only in the result of a call that names git, because other tools print
    "[word number]" too.
    """
    if "https://github.com/" in text:
        for owner, repo, number in _PR_URL_RE.findall(text):
            yield LINK_PR, f"{owner}/{repo}#{number}"
    if call is not None and "[" in text and _mentions_git(call):
        for commit in _COMMIT_RE.findall(text):
            yield LINK_COMMIT, commit


def _mentions_git(call: RawBlock) -> bool:
    return any("git" in text and _GIT_RE.search(text) for text in _input_texts(call))
