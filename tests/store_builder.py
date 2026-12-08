"""Build a ``store.db`` by hand, for tests of the read side.

The rows go in with plain ``sqlite3``, not through the pipeline, so a test can also build
states the pipeline only passes through: a session with no ``sessions`` row, stale counts.

Typical use::

    conn = create_store(paths)
    add_session(conn, "3f9a1c2b-0000", events=[Ev("prompt", "fix the test"), Ev("answer", "done")])
    conn.close()
"""

from __future__ import annotations

import asyncio
import dataclasses
import sqlite3
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from cocomem import model, schema
from cocomem.paths import Paths

DEFAULT_SOURCE = "claude"
DEFAULT_PROJECT_ID = "github.com/acme/app"
DEFAULT_START = "2026-11-28T14:00:00Z"

_TABLE_OF_ROW: dict[type, str] = {t.row: t.name for t in schema.TABLES}


def create_store(paths: Paths) -> sqlite3.Connection:
    """Create ``store.db`` as the daemon does, with no sessions. Returns a write connection.

    The tables come from ``schema``; the full-text index, the indexes and the views come from
    the CocoIndex connector, so the pipeline runs once with no source.
    """
    from cocomem import pipeline
    from cocomem.settings import Settings

    async def build() -> None:
        state = schema.ensure_store(paths)
        runner = pipeline.Pipeline(paths, Settings())
        await runner.start()
        try:
            schema.finish_store(paths, state)
            assert await runner.wait_ready(60), runner.recent_errors()
        finally:
            await runner.stop()

    asyncio.run(build())
    return sqlite3.connect(paths.store_db, isolation_level=None)


def insert_rows(conn: sqlite3.Connection, table_name: str, rows: Iterable[Any]) -> None:
    """Insert row dataclasses of ``model`` into one table."""
    for row in rows:
        values = dataclasses.asdict(row)
        columns = ", ".join(values)
        marks = ", ".join("?" for _ in values)
        conn.execute(
            f"INSERT INTO {table_name} ({columns}) VALUES ({marks})", tuple(values.values())
        )


def insert_session_rows(conn: sqlite3.Connection, rows: model.SessionRows) -> None:
    """Insert everything one session contributes, one table after the other."""
    insert_rows(conn, "sessions", [rows.session])
    for group in (rows.events, rows.turns, rows.file_touches, rows.commands, rows.links):
        if group:
            insert_rows(conn, _TABLE_OF_ROW[type(group[0])], group)


def iso(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def minutes_after(start: str, minutes: float) -> str:
    """The time ``minutes`` after an ISO time, as the store writes times."""
    return iso(datetime.fromisoformat(start) + timedelta(minutes=minutes))


@dataclass
class Ev:
    """One event of a session being built. Fields left as None are filled in by position."""

    kind: str
    text: str
    tool: str | None = None
    seq: int | None = None  # default: one more than the event before, from 0
    block: int = 0
    ts: str | None = None  # default: one minute after the event before
    is_error: bool = False
    truncated: bool = False
    call_seq: int | None = None  # on a tool_result: the record of its tool_call
    call_block: int | None = None  # default: 0 when call_seq is given


@dataclass
class Touch:
    seq: int
    path: str
    op: str = model.OP_EDIT
    abs_path: str | None = None  # default: /repo/<path>
    block: int = 0
    ok: bool | None = True
    via: str = model.VIA_TOOL


@dataclass
class Cmd:
    seq: int
    command: str
    ok: bool | None = True
    program: str | None = None  # default: the first word of the command
    block: int = 0


@dataclass
class Link:
    ref: str
    kind: str = model.LINK_PR
    seq: int = 0


def build_session(
    session_id: str,
    events: Sequence[Ev] = (),
    *,
    source: str = DEFAULT_SOURCE,
    agent: str = "claude-code",
    project_id: str = DEFAULT_PROJECT_ID,
    project_name: str | None = None,
    parent_session_id: str | None = None,
    agent_name: str | None = None,
    started_by: str | None = None,
    cwd: str | None = "/repo",
    branch: str | None = "main",
    title: str | None = None,
    model_name: str | None = None,
    started_at: str = DEFAULT_START,
    raw_path: str | None = None,
    raw_compressed: bool = False,
    touches: Sequence[Touch] = (),
    commands: Sequence[Cmd] = (),
    links: Sequence[Link] = (),
) -> model.SessionRows:
    """The rows of one session, with turns and counts derived from the events.

    A ``prompt`` or ``task`` event at block 0 starts a turn, as in normalization. Touches,
    commands and links take the turn and the time of the event at their ``seq``.
    """
    event_rows: list[model.EventRow] = []
    turn_rows: list[model.TurnRow] = []
    turn: int | None = None
    seq = -1
    ts = started_at
    for i, ev in enumerate(events):
        if ev.seq is not None:
            seq = ev.seq
        elif ev.block == 0:
            seq += 1
        if ev.ts is not None:
            ts = ev.ts
        elif i > 0:
            ts = minutes_after(ts, 1)
        starts_turn = ev.kind in (model.KIND_PROMPT, model.KIND_TASK)
        if starts_turn and not (turn_rows and turn_rows[-1].first_seq == seq):
            turn = 0 if turn is None else turn + 1
            turn_rows.append(
                model.TurnRow(
                    source=source,
                    session_id=session_id,
                    turn=turn,
                    first_seq=seq,
                    last_seq=seq,
                    started_at=ts,
                    ended_at=ts,
                    prompt=ev.text,
                    answer=None,
                    n_tool_calls=0,
                    n_files_edited=0,
                )
            )
        elif starts_turn:
            turn_rows[-1].prompt += "\n\n" + ev.text
        if turn_rows:
            current = turn_rows[-1]
            current.last_seq = seq
            current.ended_at = ts
            if ev.kind == model.KIND_ANSWER:
                current.answer = ev.text
            if ev.kind == model.KIND_TOOL_CALL:
                current.n_tool_calls += 1
        event_rows.append(
            model.EventRow(
                source=source,
                session_id=session_id,
                seq=seq,
                block=ev.block,
                turn=turn,
                ts=ts,
                kind=ev.kind,
                tool=ev.tool,
                text=ev.text,
                truncated=int(ev.truncated),
                is_error=int(ev.is_error),
                call_seq=ev.call_seq,
                call_block=(
                    ev.call_block if ev.call_block is not None or ev.call_seq is None else 0
                ),
            )
        )

    at_seq = {e.seq: e for e in reversed(event_rows)}

    def place(seq_: int) -> tuple[int | None, str | None]:
        event = at_seq.get(seq_)
        return (event.turn, event.ts) if event else (None, started_at)

    touch_rows = []
    for touch in touches:
        touch_turn, touch_ts = place(touch.seq)
        touch_rows.append(
            model.FileTouchRow(
                source=source,
                session_id=session_id,
                seq=touch.seq,
                block=touch.block,
                abs_path=touch.abs_path or f"/repo/{touch.path}",
                turn=touch_turn,
                ts=touch_ts,
                path=touch.path,
                op=touch.op,
                ok=None if touch.ok is None else int(touch.ok),
                via=touch.via,
            )
        )
    for turn_row in turn_rows:
        turn_row.n_files_edited = len(
            {
                t.abs_path
                for t in touch_rows
                if t.turn == turn_row.turn and t.op in (model.OP_EDIT, model.OP_WRITE)
            }
        )

    command_rows = []
    for cmd in commands:
        cmd_turn, cmd_ts = place(cmd.seq)
        command_rows.append(
            model.CommandRow(
                source=source,
                session_id=session_id,
                seq=cmd.seq,
                block=cmd.block,
                turn=cmd_turn,
                ts=cmd_ts,
                command=cmd.command,
                program=cmd.program or cmd.command.split()[0],
                ok=None if cmd.ok is None else int(cmd.ok),
            )
        )

    link_rows = [
        model.LinkRow(
            source=source,
            session_id=session_id,
            kind=link.kind,
            ref=link.ref,
            seq=link.seq,
            ts=place(link.seq)[1],
        )
        for link in links
    ]

    is_main = parent_session_id is None
    session = model.SessionRow(
        source=source,
        session_id=session_id,
        agent=agent,
        parent_session_id=parent_session_id,
        agent_name=agent_name,
        started_by=started_by,
        project_id=project_id,
        project_name=project_name or project_id.rsplit("/", 1)[-1],
        cwd=cwd,
        branch=branch,
        title=title,
        model=model_name,
        started_at=event_rows[0].ts if event_rows else started_at,
        last_event_at=event_rows[-1].ts if event_rows else started_at,
        n_records=len({e.seq for e in event_rows}),
        n_events=len(event_rows),
        n_prompts=len(turn_rows) if is_main else 0,
        n_tool_calls=sum(1 for e in event_rows if e.kind == model.KIND_TOOL_CALL),
        n_unknown_records=0,
        n_bad_lines=0,
        raw_path=raw_path or f"/nonexistent/{session_id}.jsonl",
        raw_compressed=int(raw_compressed),
    )
    return model.SessionRows(
        session=session,
        events=event_rows,
        turns=turn_rows,
        file_touches=touch_rows,
        commands=command_rows,
        links=link_rows,
    )


def add_session(
    conn: sqlite3.Connection, session_id: str, events: Sequence[Ev] = (), **fields: Any
) -> model.SessionRows:
    """Build a session with :func:`build_session` and insert all its rows."""
    rows = build_session(session_id, events, **fields)
    insert_session_rows(conn, rows)
    return rows
