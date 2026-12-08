"""The six read operations, as the CLI and the MCP server both run them.

Each returns an ``Outcome``: the text to show, an exit status, and notes for stderr.
This module is on the read path: it must not import ``cocoindex``.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from cocomem import render, store
from cocomem.daemon import protocol
from cocomem.paths import Paths, get_paths
from cocomem.settings import NotSetUpError, SettingsError, load_settings

NOT_SET_UP = "cocomem is not set up. Run: cocomem init"

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_REBUILDING = 3


@dataclass
class Outcome:
    text: str = ""
    code: int = EXIT_OK
    notes: list[str] = field(default_factory=list)  # for stderr; not part of the result
    # Advice about the result, shown after it: on stderr in the CLI, appended to the text
    # by the MCP server.
    advice: list[str] = field(default_factory=list)


def check_setup(paths: Paths) -> Outcome | None:
    """None when cocomem is set up; otherwise the outcome every command gives."""
    try:
        load_settings(paths)
    except NotSetUpError:
        return Outcome(text=NOT_SET_UP, code=EXIT_USAGE)
    except SettingsError as e:
        return Outcome(text=f"settings.yml is not valid: {e}", code=EXIT_USAGE)
    return None


def ready_notes(paths: Paths, timeout_s: float = 10.0) -> list[str]:
    """Make sure the daemon runs and has finished its first scan. Never raises.

    A read command works without the daemon: it then reads the store as it is.
    """
    if os.environ.get("COCOMEM_NO_DAEMON") == "1":
        return []
    try:
        from cocomem.daemon import client

        ready = client.ensure_ready(paths, timeout_s=timeout_s)
    except Exception as e:  # noqa: BLE001 - a read must not fail because of the daemon
        return [f"warning: the cocomem daemon is not reachable ({e}); results may be out of date"]
    notes = [f"warning: {w}" for w in ready.warnings]
    if not ready.reached:
        notes.append(
            "warning: the cocomem daemon is not reachable"
            + (f" ({ready.error})" if ready.error else "")
            + "; results may be out of date"
        )
    elif ready.phase == protocol.PHASE_FAILED:
        # The warnings above carry the failure; if they do not, say that much.
        if not ready.warnings:
            notes.append(
                "warning: indexing has stopped with an error; results are out of date. "
                "Run: cocomem status"
            )
    elif ready.phase != protocol.PHASE_LIVE:
        notes.append("note: the index is still being built; results are partial")
    return notes


def default_project(paths: Paths, cwd: str | None = None) -> str:
    """The project of the current directory."""
    from cocomem.identity import resolve_checkout

    return resolve_checkout(cwd or os.getcwd(), paths=paths).project_id


def scope_for(
    paths: Paths, project: str | None, all_projects: bool, source: str | None, cwd: str | None
) -> store.Scope:
    if all_projects:
        return store.Scope(project=None, source=source)
    return store.Scope(
        project=project or default_project(paths, cwd),
        source=source,
        project_given=project is not None,
    )


HOOK_READY_BUDGET_S = 3.0


def _ready_notes_within(paths: Paths, budget_s: float) -> list[str]:
    """``ready_notes``, but give up waiting after ``budget_s`` and read the store as it is.

    For an agent's session-start hook, which has a few seconds in all. The daemon may need
    longer than that to start or to finish a scan. The wait goes on in a thread that ends
    with the process; a daemon that was started keeps running, because it is detached.
    """
    notes: list[str] = []
    waiter = threading.Thread(target=lambda: notes.extend(ready_notes(paths)), daemon=True)
    waiter.start()
    waiter.join(budget_s)
    return [] if waiter.is_alive() else notes


def _run(
    paths: Paths | None,
    body: Callable[[Paths, store.Reader], str],
    *,
    ready_budget_s: float | None = None,
) -> Outcome:
    paths = paths or get_paths()
    not_ready = check_setup(paths)
    if not_ready is not None:
        return not_ready
    if ready_budget_s is None:
        notes = ready_notes(paths)
    else:
        notes = _ready_notes_within(paths, ready_budget_s)
    try:
        with store.open_reader(paths) as reader:
            return Outcome(text=body(paths, reader), notes=notes)
    except store.StoreUnavailable as e:
        # The text is the same for every cause; the note says which one it was.
        if e.detail:
            notes.append(f"note: {e.detail}")
        return Outcome(text=str(e), code=EXIT_REBUILDING, notes=notes)
    except (
        store.AmbiguousSession,
        store.QueryRefused,
        store.SearchWindowExceeded,
        store.SearchSyntaxError,
        store.BadArgument,
    ) as e:
        return Outcome(text=str(e), code=EXIT_USAGE, notes=notes)
    except store.StoreError as e:
        return Outcome(text=str(e), code=EXIT_ERROR, notes=notes)


def search(
    query: str,
    *,
    project: str | None = None,
    all_projects: bool = False,
    source: str | None = None,
    kinds: Sequence[str] | None = None,
    since: str | None = None,
    until: str | None = None,
    session: str | None = None,
    from_seq: int | None = None,
    to_seq: int | None = None,
    file: str | None = None,
    tool: str | None = None,
    limit: int | None = None,
    offset: int = 0,
    sort: str = store.SORT_RANK,
    count: bool = False,
    count_by: str | None = None,
    fts_syntax: bool = False,
    listing: bool = False,
    max_chars: int | None = None,
    instructions: bool = False,
    as_json: bool = False,
    cwd: str | None = None,
    paths: Paths | None = None,
) -> Outcome:
    if not instructions and not query.strip():
        return Outcome(
            text="Give words to search for, or --instructions for the user's standing "
            "instructions.",
            code=EXIT_USAGE,
        )

    def body(p: Paths, reader: store.Reader) -> str:
        scope = scope_for(p, project, all_projects or session is not None, source, cwd)
        result = store.search(
            reader,
            query,
            scope=scope,
            kinds=kinds,
            since=since,
            until=until,
            session=session,
            from_seq=from_seq,
            to_seq=to_seq,
            file=file,
            tool=tool,
            limit=limit,
            offset=offset,
            sort=sort,
            count=count,
            count_by=count_by,
            fts_syntax=fts_syntax,
            listing=listing,
            max_chars=max_chars,
            instructions=instructions,
        )
        return render.render_search(result, as_json=as_json)

    return _run(paths, body)


def read(
    session: str,
    *,
    source: str | None = None,
    around: int | None = None,
    turn: int | None = None,
    from_seq: int | None = None,
    to_seq: int | None = None,
    turns_from: int | None = None,
    kinds: Sequence[str] | None = None,
    max_chars: int = store.DEFAULT_MAX_CHARS,
    event_chars: int = store.DEFAULT_EVENT_CHARS,
    raw: bool = False,
    as_json: bool = False,
    paths: Paths | None = None,
) -> Outcome:
    def body(_p: Paths, reader: store.Reader) -> str:
        result = store.read(
            reader,
            session,
            scope_source=source,
            around=around,
            turn=turn,
            from_seq=from_seq,
            to_seq=to_seq,
            turns_from=turns_from,
            kinds=kinds,
            max_chars=max_chars,
            event_chars=event_chars,
            raw=raw,
        )
        return render.render_read(result, as_json=as_json)

    return _run(paths, body)


def sessions(
    *,
    project: str | None = None,
    all_projects: bool = False,
    source: str | None = None,
    since: str | None = None,
    until: str | None = None,
    branch: str | None = None,
    file: str | None = None,
    agent: str | None = None,
    started_by: str | None = None,
    include_subagents: bool = False,
    limit: int = 20,
    as_json: bool = False,
    cwd: str | None = None,
    paths: Paths | None = None,
) -> Outcome:
    def body(p: Paths, reader: store.Reader) -> str:
        result = store.list_sessions(
            reader,
            scope=scope_for(p, project, all_projects, source, cwd),
            since=since,
            until=until,
            branch=branch,
            file=file,
            agent=agent,
            started_by=started_by,
            include_subagents=include_subagents,
            limit=limit,
        )
        return render.render_sessions(result, as_json=as_json)

    return _run(paths, body)


def query(
    sql: str, *, limit: int = 200, as_json: bool = False, paths: Paths | None = None
) -> Outcome:
    advice: list[str] = []

    def body(_p: Paths, reader: store.Reader) -> str:
        result = store.run_query(reader, sql, limit=limit)
        # JSON output carries the notes itself.
        if not as_json:
            advice.extend(result.notes)
        return render.render_query(result, as_json=as_json)

    outcome = _run(paths, body)
    outcome.advice = advice
    return outcome


def describe() -> Outcome:
    return Outcome(text=store.describe())


def brief(
    *,
    project: str | None = None,
    hook: bool = False,
    as_json: bool = False,
    cwd: str | None = None,
    paths: Paths | None = None,
) -> Outcome:
    def body(p: Paths, reader: store.Reader) -> str:
        result = store.brief(
            reader,
            project=project or default_project(p, cwd),
            project_given=project is not None,
            hook=hook,
        )
        return render.render_brief(result, as_json=as_json)

    return _run(paths, body, ready_budget_s=HOOK_READY_BUDGET_S if hook else None)
