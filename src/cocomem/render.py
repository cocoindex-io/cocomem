"""Text and JSON output of the read commands.

The text goes to an agent. Everything that was written in an earlier session (titles,
prompts, commands, tool output) is shown as data: quoted or indented, under a line that
names its kind, so it cannot be read as the words of the current user.
"""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from cocomem.store import (
    BRIEF_NOTICE,
    SEARCH_WINDOW,
    BriefResult,
    QueryResult,
    ReadEvent,
    ReadResult,
    SearchResult,
    SessionSummary,
)

HOOK_MAX_CHARS = 1500
SEARCH_FURTHER = "To look further: cocomem search <words>. To read an item: cocomem read <address>."

_TITLE_CHARS = 80
_CELL_CHARS = 200
_COLUMN_WIDTH = 40


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2)


def format_time(ts: str | None) -> str:
    """``2026-11-28 14:02`` in UTC, or ``-`` when there is no time."""
    if not ts:
        return "-"
    try:
        moment = datetime.fromisoformat(ts)
    except ValueError:
        return ts[:16].replace("T", " ")
    if moment.tzinfo is not None:
        moment = moment.astimezone(UTC)
    return moment.strftime("%Y-%m-%d %H:%M")


def _one_line(text: str | None, limit: int) -> str:
    flat = " ".join((text or "").split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


def _quoted(text: str | None, limit: int = _TITLE_CHARS) -> str:
    return '"' + _one_line(text, limit) + '"'


def _kind(kind: str, tool: str | None) -> str:
    return f"{kind}({tool})" if tool else kind


def _count(n: int, singular: str, plural: str | None = None) -> str:
    return f"{n:,} {singular if n == 1 else plural or singular + 's'}"


# --- search ------------------------------------------------------------------------------


def render_search(result: SearchResult, as_json: bool = False) -> str:
    if as_json:
        return _json(
            {
                "hits": [
                    {"address": hit.address, **dataclasses.asdict(hit)} for hit in result.hits
                ],
                "widened": result.widened,
                "other_projects_hits": result.other_projects_hits,
                "total_in_window": result.total_in_window,
                "offset": result.offset,
            }
        )
    lines: list[str] = []
    if not result.hits:
        if result.total_in_window:
            lines.append(
                f"No more hits: the query has {result.total_in_window:,}, "
                f"and --offset is {result.offset:,}."
            )
        elif result.other_projects_hits:
            n = result.other_projects_hits
            more = "+" if n >= SEARCH_WINDOW else ""
            lines.append(
                f"No hits in this project. Other projects have {n:,}{more}: "
                "search again with --all."
            )
        else:
            lines.append("No hits.")
        return "\n".join(lines)
    if result.widened:
        lines.append("No event has all the words. The search was widened to events with any.")
    for hit in result.hits:
        head = [hit.address, _kind(hit.kind, hit.tool), format_time(hit.ts), hit.project_name]
        if hit.title:
            head.append(_quoted(hit.title))
        lines.append("  ".join(head))
        lines.append(f"    {hit.snippet}")
    shown_to = result.offset + len(result.hits)
    if result.total_in_window > shown_to:
        total = f"{result.total_in_window:,}" + (
            "+" if result.total_in_window >= SEARCH_WINDOW else ""
        )
        lines.append(
            f"Hits {result.offset + 1}-{shown_to} of {total}. Next page: --offset {shown_to}"
        )
    return "\n".join(lines)


# --- read --------------------------------------------------------------------------------


def _event_lines(short_id: str, event: ReadEvent) -> list[str]:
    head = [f"{short_id}:{event.seq}", _kind(event.kind, event.tool), format_time(event.ts)]
    if event.turn is not None:
        head.append(f"turn {event.turn}")
    if event.is_error:
        head.append("error")
    lines = ["  ".join(head)]
    lines.extend(f"  {line}" for line in event.text.splitlines())
    if event.omitted_chars:
        lines.append(
            f"  [{event.omitted_chars:,} more characters not shown; "
            "raise --event-chars to see them]"
        )
    if event.truncated:
        lines.append(
            "  [the stored text was capped; the whole record: "
            f"cocomem read {short_id}:{event.seq} --around 0 --raw]"
        )
    return lines


def render_read(result: ReadResult, as_json: bool = False) -> str:
    if as_json:
        return _json(dataclasses.asdict(result))
    session = result.session
    head = ["Session", session.short_id, session.agent, session.project_name]
    if session.branch:
        head.append(f"branch {session.branch}")
    if session.title:
        head.append(_quoted(session.title))
    lines = ["  ".join(head)]

    if result.turns is not None:
        lines.append(f"  id {session.session_id}  source {session.source}")
        if session.parent_session_id:
            name = f" {_quoted(session.agent_name)}" if session.agent_name else ""
            lines.append(f"  subagent{name} of session {session.parent_session_id}")
        lines.append(
            f"  {format_time(session.started_at)} to {format_time(session.last_event_at)}  "
            f"{_count(session.n_prompts, 'prompt')}  "
            f"{_count(session.n_tool_calls, 'tool call')}  {_count(session.n_events, 'event')}"
        )
        if not result.turns:
            lines.append("No turns.")
        else:
            lines.append("Turns (turn, first record, time, first line of the prompt):")
        for turn in result.turns:
            lines.append(
                f"  {turn.turn}  {session.short_id}:{turn.first_seq}  "
                f"{format_time(turn.started_at)}  {_quoted(turn.prompt, 120)}"
            )
        lines.append(
            f"Read a turn: cocomem read {session.short_id} --turn <turn>. "
            f"Read around a record: cocomem read {session.short_id}:<seq>"
        )
        return "\n".join(lines)

    span = f"records {result.first_seq}-{result.last_seq}"
    if result.raw:
        lines.append(f"Raw lines of {span}, as the agent wrote them (line number, tab, line):")
        if not result.raw_lines:
            lines.append("The file has no line in this range.")
        lines.extend(f"{line.seq}\t{line.text}" for line in result.raw_lines)
    else:
        if not result.events:
            lines.append(f"No events in {span}.")
        for event in result.events:
            lines.append("")
            lines.extend(_event_lines(session.short_id, event))
    if result.continuation:
        lines.append("")
        lines.append(f"More in this range. Continue with: {result.continuation}")
    return "\n".join(lines)


# --- sessions ----------------------------------------------------------------------------


def render_sessions(sessions: Sequence[SessionSummary], as_json: bool = False) -> str:
    if as_json:
        return _json([dataclasses.asdict(s) for s in sessions])
    if not sessions:
        return "No sessions."
    several_projects = len({s.project_id for s in sessions}) > 1
    lines: list[str] = []
    for s in sessions:
        parts = [s.short_id, format_time(s.last_event_at), s.agent]
        if several_projects:
            parts.append(s.project_name)
        parts.append(s.branch or "-")
        parts.append(_count(s.n_prompts, "prompt"))
        parts.append(_count(s.n_tool_calls, "tool call"))
        if s.parent_session_id:
            parts.append("subagent" + (f" {_quoted(s.agent_name)}" if s.agent_name else ""))
        parts.extend(s.pr_refs)
        if s.title:
            parts.append(_quoted(s.title))
        lines.append("  ".join(parts))
    return "\n".join(lines)


# --- query -------------------------------------------------------------------------------


def _cell(value: Any) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, bytes):
        return f"<{len(value)} bytes>"
    return _one_line(str(value), _CELL_CHARS)


def _json_cell(value: Any) -> Any:
    return f"<{len(value)} bytes>" if isinstance(value, bytes) else value


def render_query(result: QueryResult, as_json: bool = False) -> str:
    if as_json:
        return _json(
            {
                "columns": result.columns,
                "rows": [[_json_cell(v) for v in row] for row in result.rows],
                "truncated": result.truncated,
            }
        )
    if not result.columns:
        return "The statement returns no columns."
    table = [result.columns] + [[_cell(v) for v in row] for row in result.rows]
    widths = [
        min(_COLUMN_WIDTH, max(len(row[i]) for row in table)) for i in range(len(result.columns))
    ]
    lines = []
    for n, row in enumerate(table):
        lines.append(" | ".join(c.ljust(w) for c, w in zip(row, widths, strict=True)).rstrip())
        if n == 0:
            lines.append("-+-".join("-" * w for w in widths))
    if not result.rows:
        lines.append("(no rows)")
    if result.truncated:
        lines.append(
            f"(first {result.limit:,} rows; there are more. Narrow the query, or raise --limit.)"
        )
    return "\n".join(lines)


# --- brief -------------------------------------------------------------------------------


def _brief_sections(result: BriefResult) -> list[tuple[str, list[str]]]:
    sections: list[tuple[str, list[str]]] = []

    recent = []
    for s in result.recent_sessions:
        parts = [s.address, format_time(s.last_event_at)]
        if s.branch:
            parts.append(s.branch)
        parts.append(_quoted(s.title, 120) if s.title else "(no title)")
        parts.extend(s.pr_refs)
        recent.append("  ".join(parts))
    sections.append(("Recent sessions (read one: cocomem read <id>)", recent))

    sections.append(
        (
            "Unfinished work: the last prompt of the session has no answer",
            [
                f"{u.address}  {format_time(u.started_at)}  {_quoted(u.prompt, 120)}"
                for u in result.unfinished
            ],
        )
    )
    sections.append(
        (
            "Most-edited files, last 30 days",
            [
                f"{_quoted(f.path, 120)}  {_count(f.n_edits, 'edit')} in "
                f"{_count(f.n_sessions, 'session')}  latest {f.address}"
                for f in result.edited_files
            ],
        )
    )
    sections.append(
        (
            "Commands that worked, last 30 days",
            [
                f"{_quoted(c.command, 120)}  ok {c.n_ok:,}, failed {c.n_failed:,}  "
                f"latest ok {c.address}"
                for c in result.working_commands
            ],
        )
    )
    sections.append(
        (
            "Commands that failed more than once, last 30 days",
            [
                f"{_quoted(c.command, 120)}  failed {c.n_failed:,}, ok {c.n_ok:,}  "
                f"latest failure {c.address}"
                for c in result.failing_commands
            ],
        )
    )
    return [(title, items) for title, items in sections if items]


def render_brief(result: BriefResult, as_json: bool = False) -> str:
    """The brief of a project. For a hook: at most 1,500 characters, and nothing when empty."""
    if as_json:
        return _json(dataclasses.asdict(result))
    sections = _brief_sections(result)
    if not sections:
        if result.hook:
            return ""
        return f"{BRIEF_NOTICE}\n\nNo earlier sessions of this project are indexed."
    if not result.hook:
        lines = [BRIEF_NOTICE]
        for title, items in sections:
            lines.append("")
            lines.append(title)
            lines.extend(f"  {item}" for item in items)
        lines.extend(["", SEARCH_FURTHER])
        return "\n".join(lines)

    # A hook's output goes into every new session, so it has a hard budget. Items are whole
    # lines. Each round adds one more item to every section that still has one and room for
    # it, so no section takes the budget from the others.
    budget = HOOK_MAX_CHARS - len(BRIEF_NOTICE) - len(SEARCH_FURTHER) - 1
    taken: list[list[str]] = [[] for _ in sections]
    open_sections = set(range(len(sections)))
    depth = 0
    while open_sections:
        for i, (title, items) in enumerate(sections):
            if i not in open_sections:
                continue
            if depth >= len(items):
                open_sections.discard(i)
                continue
            cost = len(items[depth]) + 3 + (len(title) + 1 if depth == 0 else 0)
            if cost > budget:
                open_sections.discard(i)
                continue
            taken[i].append(items[depth])
            budget -= cost
        depth += 1
    lines = [BRIEF_NOTICE]
    for (title, _items), chosen in zip(sections, taken, strict=True):
        if chosen:
            lines.append(title)
            lines.extend(f"  {item}" for item in chosen)
    lines.append(SEARCH_FURTHER)
    return "\n".join(lines)
