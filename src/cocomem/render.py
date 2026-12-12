"""Text and JSON output of the read commands.

The text goes to an agent. Everything that was written in an earlier session (titles,
prompts, commands, tool output) is shown as data: quoted or indented, under a line that
names its kind, so it cannot be read as the words of the current user.

A header or list line starts at column 0 with an address; text of a session never does.
So every field that a session supplied and that goes on such a line (a tool name, a branch,
a project name, a link) passes through ``_label`` first: one line, capped. Without that, a
tool name with a newline in it could add a line that looks like another hit.
"""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from cocomem.store import (
    BRIEF_NOTICE,
    INSTRUCTION_MARKERS,
    INSTRUCTION_SNIPPET_CHARS,
    LIST_SNIPPET_CHARS,
    NEXT_REST,
    SEARCH_WINDOW,
    SORT_NEWEST,
    SORT_RANK,
    BriefResult,
    BriefSession,
    QueryResult,
    ReadEvent,
    ReadResult,
    SearchGroup,
    SearchHit,
    SearchResult,
    SessionSummary,
    one_line,
    read_command,
)

HOOK_MAX_CHARS = 1500
# A session with more turns than this is long: its list of turns runs to several pages of
# ``cocomem read`` and says little about what is in it. The brief offers its latest turns.
LONG_SESSION_TURNS = 200
LATEST_TURNS = 20
# Said when a search is cut: the hits left out matter to an answer that needs them all.
EVERY_MATCH = "An answer that depends on every match"
SEARCH_FURTHER = "To look further: cocomem search <words>. To read an item: cocomem read <address>."

_TITLE_CHARS = 80
_TOOL_CHARS = 60
_BRANCH_CHARS = 80
_PROJECT_CHARS = 60
_REF_CHARS = 120
_NAME_CHARS = 60  # agent, source, kind: short names
_ID_CHARS = 120
_CELL_CHARS = 2000
_COLUMN_WIDTH = 40


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2)


def format_time(ts: str | None) -> str:
    """``2026-11-28 14:02`` in UTC, or ``-`` when there is no time.

    The time is a field of a session file too. One that is not a time, or is outside the
    years the calendar has, is shown as it is: as a label, so on one line.
    """
    if not ts:
        return "-"
    try:
        moment = datetime.fromisoformat(ts)
        if moment.tzinfo is not None:
            moment = moment.astimezone(UTC)
        return moment.strftime("%Y-%m-%d %H:%M")
    except (ValueError, OverflowError):
        return one_line(ts[:16].replace("T", " "), 16) or "-"


def _label(text: str | None, limit: int) -> str:
    """A field a session supplied, made safe for a header or list line."""
    return one_line(text, limit)


def _quoted(text: str | None, limit: int = _TITLE_CHARS) -> str:
    return '"' + _label(text, limit) + '"'


def _kind(kind: str, tool: str | None) -> str:
    kind = _label(kind, _NAME_CHARS)
    return f"{kind}({_label(tool, _TOOL_CHARS)})" if tool else kind


def _address(short_id: str, seq: int | None = None) -> str:
    short_id = _label(short_id, _ID_CHARS)
    return short_id if seq is None else f"{short_id}:{seq}"


def _count(n: int, singular: str, plural: str | None = None) -> str:
    return f"{n:,} {singular if n == 1 else plural or singular + 's'}"


# --- search ------------------------------------------------------------------------------


def _other_projects(result: SearchResult) -> str:
    n = result.other_projects_hits or 0
    more = "+" if n >= SEARCH_WINDOW else ""
    return f"Other projects have {n:,}{more}: search again with --all."


def _group_line(result: SearchResult, group: SearchGroup) -> str:
    # The count comes first: a key is text of a session, and must not start a line.
    if result.count_by != "session":
        key = _label(group.key, _ID_CHARS) if group.key else "(no time)"
        return f"{group.count:,}  {key}"
    parts = [
        f"{group.count:,}",
        _address(group.short_id or group.key or ""),
        f"latest {format_time(group.latest_ts)}",
        _label(group.project_name, _PROJECT_CHARS),
    ]
    if group.title:
        parts.append(_quoted(group.title))
    return "  ".join(parts)


def _render_count(result: SearchResult) -> str:
    total = result.total or 0
    if not total:
        if result.other_projects_hits:
            return f"No events match in this project. {_other_projects(result)}"
        return "No events match."
    matched = f"{total:,} event matches" if total == 1 else f"{total:,} events match"
    if result.groups is None or result.count_by is None:
        return matched + "."
    n_groups = result.n_groups or 0
    lines = [f"{matched}, in {_count(n_groups, result.count_by)}."]
    lines.extend(_group_line(result, group) for group in result.groups)
    if n_groups > len(result.groups):
        which = "newest" if result.count_by == "day" else "largest"
        lines.append(
            f"These are the {len(result.groups):,} {which} of "
            f"{_count(n_groups, result.count_by)}. Raise -n to see more."
        )
    return "\n".join(lines)


def render_search(result: SearchResult, as_json: bool = False) -> str:
    if as_json:
        if result.counted:
            counted: dict[str, Any] = {"count": result.total or 0}
            if result.groups is not None:
                counted["count_by"] = result.count_by
                counted["n_groups"] = result.n_groups
                counted["groups"] = [dataclasses.asdict(group) for group in result.groups]
            counted["other_projects_hits"] = result.other_projects_hits
            return _json(counted)
        return _json(
            {
                "hits": [
                    {"address": hit.address, **dataclasses.asdict(hit)} for hit in result.hits
                ],
                "widened": result.widened,
                "other_projects_hits": result.other_projects_hits,
                "sort": result.sort,
                "total": result.total,
                "total_in_window": result.total_in_window,
                "offset": result.offset,
                "listing": result.listing,
                "instructions": result.instructions,
                "topic": result.topic,
                "n_topical": result.n_topical,
                "continuation": result.continuation,
                "continuation_kind": result.continuation_kind,
            }
        )
    if result.counted:
        return _render_count(result)
    # Sorted by time, the number of matches is exact. Ranked, it is counted up to the window.
    ranked = result.sort == SORT_RANK
    n_matches = result.total_in_window if result.total is None else result.total
    lines: list[str] = []
    if result.instructions and n_matches:
        lines.append(_instructions_head(result, n_matches))
    if not result.hits:
        if n_matches:
            lines.append(
                f"No more hits: the query has {n_matches:,}, and --offset is {result.offset:,}."
            )
        elif result.instructions:
            lines.append(
                "No prompt of the user here has a marker of a standing instruction or "
                f"preference ({', '.join(INSTRUCTION_MARKERS)})."
                + (f" {_other_projects(result)}" if result.other_projects_hits else "")
            )
        elif result.other_projects_hits:
            lines.append(f"No hits in this project. {_other_projects(result)}")
        else:
            lines.append("No hits.")
        return "\n".join(lines)
    if result.widened:
        lines.append("No event has all the words. The search was widened to events with any.")
    if result.instructions:
        lines.extend(_instruction_line(hit) for hit in result.hits)
        lines.append(_list_end(result, n_matches))
        return "\n".join(lines)
    if result.listing:
        lines.extend(_listed_line(hit) for hit in result.hits)
        lines.append(_list_end(result, n_matches))
        return "\n".join(lines)
    for hit in result.hits:
        head = [
            _address(hit.short_id, hit.seq),
            _kind(hit.kind, hit.tool),
            format_time(hit.ts),
            _label(hit.project_name, _PROJECT_CHARS),
        ]
        if hit.title:
            head.append(_quoted(hit.title))
        lines.append("  ".join(head))
        lines.append(f"    {_label(hit.snippet, len(hit.snippet))}")
    if result.continuation:
        # The last line, so that a cut list cannot pass for a whole one.
        shown_to = result.offset + len(result.hits)
        more = ranked and n_matches >= SEARCH_WINDOW
        total = f"{n_matches:,}" + ("+" if more else "")
        order = "best matches first" if ranked else f"{result.sort} first"
        if result.continuation_kind == NEXT_REST:
            needs = f"the other {n_matches - shown_to:,}"
        else:
            listed = "newest" if result.sort == SORT_NEWEST else "oldest"
            which = "all of them" if more else f"all {total}"
            needs = f"{which}, one line each, {listed} first"
        lines.append(
            f"Hits {result.offset + 1:,}-{shown_to:,} of {total}, {order}. "
            f"{EVERY_MATCH} needs {needs}: {result.continuation}"
        )
    return "\n".join(lines)


def _listed_line(hit: SearchHit) -> str:
    return "  ".join(
        [
            _address(hit.short_id, hit.seq),
            format_time(hit.ts),
            _kind(hit.kind, hit.tool),
            _label(hit.snippet, LIST_SNIPPET_CHARS),
        ]
    )


def _instruction_line(hit: SearchHit) -> str:
    """A line of ``search --instructions``: every hit is a prompt, so it has no kind."""
    return "  ".join(
        [
            _address(hit.short_id, hit.seq),
            format_time(hit.ts),
            _label(hit.snippet, INSTRUCTION_SNIPPET_CHARS),
        ]
    )


def _instructions_head(result: SearchResult, n_matches: int) -> str:
    """The first line of ``search --instructions``: what is listed, and in what order."""
    head = (
        "What the user typed with a marker of a standing instruction or preference "
        f"({', '.join(INSTRUCTION_MARKERS)}): {_count(n_matches, 'prompt')}"
    )
    if not result.topic:
        order = f", {result.sort} first"
    else:
        order = (
            f"; the {result.n_topical:,} with a topic word first, the best matches first, "
            f"then the other {n_matches - result.n_topical:,}, {result.sort} first"
        )
    return (
        f"{head}{order}. The latest that bears on the request wins. "
        "Read an address for the whole prompt."
    )


def _list_end(result: SearchResult, n_matches: int) -> str:
    """The last line of a list: which matches it has, of how many, and the command for the
    next ones. Those of --instructions are the marked prompts."""
    first, last = result.offset + 1, result.offset + len(result.hits)
    order = f"{result.sort} first"
    if result.instructions and result.topic:
        order = f"best topic matches first, then the rest {order}"
    which = "Marked prompts" if result.instructions else "Matches"
    if result.continuation:
        return (
            f"{which} {first:,}-{last:,} of {n_matches:,}, {order}. "
            f"Next page: {result.continuation}"
        )
    if result.offset == 0:
        if result.instructions:
            return f"All {_count(n_matches, 'marked prompt')}, {order}."
        return f"All {_count(n_matches, 'match', 'matches')}, {order}."
    return f"{which} {first:,}-{last:,} of {n_matches:,}, {order}. No more."


# --- read --------------------------------------------------------------------------------


def _event_lines(result: ReadResult, event: ReadEvent, shown_seqs: set[int]) -> list[str]:
    short_id = result.session.short_id
    head = [_address(short_id, event.seq), _kind(event.kind, event.tool), format_time(event.ts)]
    if event.turn is not None:
        head.append(f"turn {event.turn}")
    if event.is_error:
        head.append("error")
    if event.call_seq is not None and event.call_seq not in shown_seqs:
        # The call is not in this output: say where it is.
        head.append(f"call {_address(short_id, event.call_seq)}")
    lines = ["  ".join(head)]
    lines.extend(f"  {line}" for line in event.text.splitlines())
    if event.omitted_chars:
        lines.append(
            f"  [{event.omitted_chars:,} more characters not shown; "
            "raise --event-chars to see them]"
        )
    if event.truncated:
        whole = read_command(
            short_id, seq=event.seq, around=0, source=result.scope_source, raw=True
        )
        lines.append(f"  [the stored text was capped; the whole record: {whole}]")
    return lines


def render_read(result: ReadResult, as_json: bool = False) -> str:
    if as_json:
        return _json(dataclasses.asdict(result))
    session = result.session
    head = [
        "Session",
        _address(session.short_id),
        _label(session.agent, _NAME_CHARS),
        _label(session.project_name, _PROJECT_CHARS),
    ]
    if session.branch:
        head.append(f"branch {_label(session.branch, _BRANCH_CHARS)}")
    if session.title:
        head.append(_quoted(session.title))
    lines = ["  ".join(head)]

    if result.turns is not None:
        lines.append(
            f"  id {_label(session.session_id, _ID_CHARS)}  "
            f"source {_label(session.source, _NAME_CHARS)}"
        )
        if session.parent_session_id:
            name = f" {_quoted(session.agent_name)}" if session.agent_name else ""
            parent = _label(session.parent_session_id, _ID_CHARS)
            lines.append(f"  subagent{name} of session {parent}")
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
                f"  {turn.turn}  {_address(session.short_id, turn.first_seq)}  "
                f"{format_time(turn.started_at)}  {_quoted(turn.prompt, 120)}"
            )
        # Real commands, not patterns: each can be run as it is, and changed from there.
        source = result.scope_source
        if result.turns:
            first = result.turns[0]
            lines.append(
                "Read a turn, for example: "
                + read_command(session.short_id, turn=first.turn, source=source)
            )
            lines.append(
                "Read around a record, for example: "
                + read_command(session.short_id, seq=first.first_seq, source=source)
            )
        else:
            lines.append(
                "Read its records: " + read_command(session.short_id, from_seq=0, source=source)
            )
        if result.continuation:
            # The list stopped at --max-chars. The last line says so, as for search hits.
            listed = f"{result.turns[0].turn:,}-{result.turns[-1].turn:,}"
            lines.append(
                f"Turns {listed} of {result.n_turns or 0:,}. Next page: {result.continuation}"
            )
        return "\n".join(lines)

    span = f"records {result.first_seq}-{result.last_seq}"
    if result.raw:
        lines.append(
            f"Raw lines of {span}, as the agent wrote them but redacted (line number, tab, line):"
        )
        if not result.raw_lines:
            lines.append("The file has no line in this range.")
        lines.extend(f"{line.seq}\t{line.text}" for line in result.raw_lines)
    else:
        if not result.events:
            lines.append(f"No events in {span}.")
        shown_seqs = {event.seq for event in result.events}
        for event in result.events:
            lines.append("")
            lines.extend(_event_lines(result, event, shown_seqs))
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
        parts = [
            _address(s.short_id),
            format_time(s.last_event_at),
            _label(s.agent, _NAME_CHARS),
        ]
        if several_projects:
            parts.append(_label(s.project_name, _PROJECT_CHARS))
        parts.append(_label(s.branch, _BRANCH_CHARS) or "-")
        parts.append(_count(s.n_prompts, "prompt"))
        parts.append(_count(s.n_tool_calls, "tool call"))
        if s.parent_session_id:
            parts.append("subagent" + (f" {_quoted(s.agent_name)}" if s.agent_name else ""))
        parts.extend(_label(ref, _REF_CHARS) for ref in s.pr_refs)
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
    text = str(value)
    if len(text) <= _CELL_CHARS:
        return one_line(text, _CELL_CHARS)
    left_out = len(text) - _CELL_CHARS
    return one_line(text[:_CELL_CHARS], _CELL_CHARS) + f"… [+{left_out:,} characters]"


def _json_cell(value: Any) -> Any:
    return f"<{len(value)} bytes>" if isinstance(value, bytes) else value


def render_query(result: QueryResult, as_json: bool = False) -> str:
    if as_json:
        return _json(
            {
                "columns": result.columns,
                "rows": [[_json_cell(v) for v in row] for row in result.rows],
                "truncated": result.truncated,
                "notes": result.notes,
            }
        )
    if not result.columns:
        return "The statement returns no columns."
    names = [_label(name, _TITLE_CHARS) for name in result.columns]
    table = [names] + [[_cell(v) for v in row] for row in result.rows]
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


def _is_long(session: BriefSession) -> bool:
    return session.n_turns > LONG_SESSION_TURNS and session.last_turn is not None


def _latest_turns(session: BriefSession) -> str:
    """How many turns a long session has, and the command that lists its latest ones."""
    first = max(0, (session.last_turn or 0) - LATEST_TURNS + 1)
    command = read_command(_label(session.address, _ID_CHARS), turns_from=first)
    return f"{_count(session.n_turns, 'turn')}, the latest: {command}"


def _brief_sections(result: BriefResult) -> list[tuple[str, list[str]]]:
    sections: list[tuple[str, list[str]]] = []

    recent = []
    for s in result.recent_sessions:
        parts = [_label(s.address, _ID_CHARS), format_time(s.last_event_at)]
        if s.branch:
            parts.append(_label(s.branch, _BRANCH_CHARS))
        parts.append(_quoted(s.title, 120) if s.title else "(no title)")
        parts.extend(_label(ref, _REF_CHARS) for ref in s.pr_refs)
        if _is_long(s):
            parts.append(_latest_turns(s))
        recent.append("  ".join(parts))
    if result.recent_sessions and all(_is_long(s) for s in result.recent_sessions):
        # One or a few huge sessions: the first page of a list of thousands of turns is not
        # the way in. Search them, as the head of the brief says, or read their latest turns.
        recent_title = "Recent sessions, too long to read from the start: search them"
    else:
        recent_title = "Recent sessions (read one: cocomem read <id>)"
    sections.append((recent_title, recent))

    sections.append(
        (
            "Unfinished work: the last prompt of the session has no answer",
            [
                f"{_label(u.address, _ID_CHARS)}  {format_time(u.started_at)}  "
                f"{_quoted(u.prompt, 120)}"
                for u in result.unfinished
            ],
        )
    )
    sections.append(
        (
            "Most-edited files, last 30 days",
            [
                f"{_quoted(f.path, 120)}  {_count(f.n_edits, 'edit')} in "
                f"{_count(f.n_sessions, 'session')}  latest {_label(f.address, _ID_CHARS)}"
                for f in result.edited_files
            ],
        )
    )
    sections.append(
        (
            "Commands that worked, last 30 days",
            [
                f"{_quoted(c.command, 120)}  ok {c.n_ok:,}, failed {c.n_failed:,}  "
                f"latest ok {_label(c.address, _ID_CHARS)}"
                for c in result.working_commands
            ],
        )
    )
    sections.append(
        (
            "Commands that failed more than once, last 30 days",
            [
                f"{_quoted(c.command, 120)}  failed {c.n_failed:,}, ok {c.n_ok:,}  "
                f"latest failure {_label(c.address, _ID_CHARS)}"
                for c in result.failing_commands
            ],
        )
    )
    return [(title, items) for title, items in sections if items]


def render_brief(result: BriefResult, as_json: bool = False) -> str:
    """The brief of a project. For a hook: at most ``HOOK_MAX_CHARS``, and nothing when empty."""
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
