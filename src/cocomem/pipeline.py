"""The CocoIndex app that keeps ``store.db`` in step with the session files.

Run only by the daemon. One memoized component per session; each declares its rows into
six SQLite tables that the CocoIndex connector creates and maintains.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime
import hashlib
import logging
import os
from collections import deque
from collections.abc import AsyncIterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path, PurePath
from typing import Any

import cocoindex as coco
from cocoindex.connectors import localfs
from cocoindex.connectors import sqlite as coco_sqlite
from cocoindex.resources.file import FilePathMatcher

from cocomem import adapters, model, normalize, redact, schema
from cocomem.adapters import base as adapters_base
from cocomem.adapters.base import Adapter
from cocomem.identity import resolve_checkout
from cocomem.paths import Paths
from cocomem.settings import ExcludeSpec, Settings, SourceSpec

log = logging.getLogger("cocomem.pipeline")

STORE_DB = coco.ContextKey[coco_sqlite.ManagedConnection]("cocomem_store")

PHASE_SCANNING = "scanning"

# Parsing is CPU work under the GIL, so a few threads are as fast as many. A pool of its own
# keeps the default executor free for the daemon's request handlers and for file reads.
_PARSE_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="cocomem-parse")

# An active session appends a record every few seconds, sometimes several a second. A file is
# processed once it has been quiet for the debounce, and no later than the maximum wait after
# its first unprocessed change.
LIVE_DEBOUNCE = datetime.timedelta(milliseconds=300)
LIVE_DEBOUNCE_MAX_WAIT = datetime.timedelta(seconds=2)

# How many sessions are processed at once. Each holds its whole file in memory.
MAX_INFLIGHT_SESSIONS = 8
PHASE_LIVE = "live"


def ingest_fingerprint() -> str:
    """A hash of the source of every module that decides what a session's rows are.

    CocoIndex fingerprints the source of a ``@coco.fn`` function, not the plain functions
    it calls. The adapters, the normalizer and the redactor are plain functions, so their
    source is passed to every session component as an argument: a change to any of them
    runs every session again.
    """
    from cocomem.adapters import claude_code, codex

    digest = hashlib.sha256()
    for module in (model, normalize, redact, adapters_base, claude_code, codex):
        assert module.__file__ is not None
        digest.update(module.__name__.encode())
        digest.update(Path(module.__file__).read_bytes())
    return digest.hexdigest()


class _AdapterMatcher(FilePathMatcher):
    """Walk only the folders an adapter names, and admit only its session files."""

    def __init__(self, adapter: Adapter) -> None:
        self._adapter = adapter

    def is_dir_included(self, path: PurePath) -> bool:
        return self._adapter.is_dir_included(path)

    def is_file_included(self, path: PurePath) -> bool:
        return self._adapter.session_id(path) is not None


class SessionFiles:
    """The files of one source, keyed by session id instead of by path.

    A CocoIndex ``LiveMapView``. It wraps the live feed of ``walk_dir`` and gives, for each
    session id, the session's preferred file. So a session that exists in two forms (Codex
    compresses and archives old sessions) is one component, and when one form goes away the
    same component runs again with the other. No row is deleted and none changes owner.
    """

    def __init__(self, inner: Any, adapter: Adapter) -> None:
        self._inner = inner
        self._adapter = adapter
        self._groups: dict[str, dict[str, Any]] = {}

    def _session_id(self, rel: str) -> str | None:
        return self._adapter.session_id(PurePath(rel))

    def _preferred(self, session_id: str) -> Any:
        group = self._groups[session_id]
        return group[min(group, key=lambda rel: self._adapter.preference(PurePath(rel)))]

    def __aiter__(self) -> AsyncIterator[tuple[str, Any]]:
        return self._scan()

    async def _scan(self) -> AsyncIterator[tuple[str, Any]]:
        # Read the whole listing first, then give one file per session.
        groups: dict[str, dict[str, Any]] = {}
        async for rel, file in self._inner:
            session_id = self._session_id(rel)
            if session_id is not None:
                groups.setdefault(session_id, {})[rel] = file
        self._groups = groups
        for session_id in sorted(groups):
            yield session_id, self._preferred(session_id)

    async def watch(self, subscriber: Any) -> None:
        await self._inner.watch(_SessionSubscriber(subscriber, self))


class _SessionSubscriber:
    """Receives file changes from ``walk_dir`` and passes on session changes.

    ``walk_dir`` reports different files side by side, so two changes of one session (a file
    moved to the archive is a delete and a create) can arrive in either order and overlap.
    Each change first updates the session's set of files. Then, one at a time for a session,
    the session's state at that moment is passed on: its preferred file, or a delete when no
    file is left. The engine keeps the last operation it was given for a key, and the last
    one given here always reflects the newest set.
    """

    def __init__(self, subscriber: Any, view: SessionFiles) -> None:
        self._subscriber = subscriber
        self._view = view
        self._locks: dict[str, asyncio.Lock] = {}

    def __getattr__(self, name: str) -> Any:
        # update_all, mark_ready and the committed-state calls pass through unchanged.
        return getattr(self._subscriber, name)

    async def update(self, rel: str, file: Any) -> Any:
        session_id = self._view._session_id(rel)
        if session_id is None:
            return _DONE
        self._view._groups.setdefault(session_id, {})[rel] = file
        return await self._pass_on(session_id)

    async def delete(self, rel: str) -> Any:
        session_id = self._view._session_id(rel)
        if session_id is None:
            return _DONE
        group = self._view._groups.get(session_id)
        if group is not None:
            group.pop(rel, None)
            if not group:
                del self._view._groups[session_id]
        return await self._pass_on(session_id)

    async def _pass_on(self, session_id: str) -> Any:
        lock = self._locks.setdefault(session_id, asyncio.Lock())
        async with lock:
            # localfs awaits ready() on what this returns.
            if session_id in self._view._groups:
                return await self._subscriber.update(session_id, self._view._preferred(session_id))
            return await self._subscriber.delete(session_id)


class _Done:
    async def ready(self) -> None:
        return None


_DONE = _Done()


def _session_rows(
    path: Path, data: bytes, src: SourceSpec, exclude: ExcludeSpec
) -> model.SessionRows | None:
    """The rows of one session file, or None when it is excluded or holds no conversation."""
    adapter = adapters.adapter_for(src.agent)
    rel = PurePath(os.path.relpath(path, src.root))
    raw = adapter.parse(rel, data)
    checkout = resolve_checkout(raw.cwd, raw.repo_url)
    if exclude.matches(raw.session_id, raw.cwd, checkout.project_id):
        return None
    rows = normalize.normalize(raw, checkout, src, str(path), path.name.endswith(".zst"))
    if not rows.events:
        return None  # only harness records, for example
    return rows


@coco.fn(memo=True)
async def process_session(
    file: localfs.File,
    src: SourceSpec,
    exclude: ExcludeSpec,
    ingest_fp: str,
    tables: tuple[Any, ...],
) -> None:
    path = Path(file.file_path.resolve())
    data = await file.read()
    # Parsing a large session takes a while and is pure CPU. Run it off the event loop, so
    # the daemon keeps answering clients during a scan.
    loop = asyncio.get_running_loop()
    rows = await loop.run_in_executor(_PARSE_POOL, _session_rows, path, data, src, exclude)
    if rows is None:
        return  # declares nothing, so the session's rows are removed
    by_table: dict[str, list[Any]] = {
        "sessions": [rows.session],
        "events": rows.events,
        "turns": rows.turns,
        "file_touches": rows.file_touches,
        "commands": rows.commands,
        "links": rows.links,
    }
    for table_def, target in zip(schema.TABLES, tables, strict=True):
        for row in by_table[table_def.name]:
            target.declare_row(row=row)


async def _mount_tables() -> tuple[Any, ...]:
    """The six table targets, with their indexes, the full-text index and the views.

    The connector creates the tables from the row types, and owns what is derived from
    them: it creates each index and view, keeps the full-text index in step with the rows
    inside the transaction that writes them, and rebuilds one whose definition changed.
    """
    targets: list[Any] = []
    for t in schema.TABLES:
        target = await coco_sqlite.mount_table_target(
            db=STORE_DB,
            table_name=t.name,
            table_schema=await coco_sqlite.TableSchema.from_class(
                t.row, primary_key=list(t.primary_key)
            ),
        )
        for table_name, columns in schema.INDEXES:
            if table_name == t.name:
                target.declare_index(columns=list(columns))
        if t.name == schema.FTS_BASE_TABLE:
            target.declare_fts_index(
                name=schema.FTS_TABLE,
                columns=list(schema.FTS_COLUMNS),
                tokenize=schema.FTS_TOKENIZE,
            )
        if t.name == schema.VIEW_BASE_TABLE:
            for view, (select, _doc) in schema.VIEWS.items():
                target.declare_sql_command_attachment(
                    name=f"view_{view}",
                    setup_sql=f"DROP VIEW IF EXISTS {view}; CREATE VIEW {view} AS {select}",
                    teardown_sql=f"DROP VIEW IF EXISTS {view}",
                )
        targets.append(target)
    return tuple(targets)


@coco.fn
async def process_source(
    src: SourceSpec, exclude: ExcludeSpec, ingest_fp: str, tables: tuple[Any, ...]
) -> None:
    adapter = adapters.adapter_for(src.agent)
    files = localfs.walk_dir(
        Path(src.root),
        recursive=True,
        live=True,
        path_matcher=_AdapterMatcher(adapter),
        debounce=LIVE_DEBOUNCE,
        debounce_max_wait=LIVE_DEBOUNCE_MAX_WAIT,
    )
    sessions = SessionFiles(files.items(), adapter)
    await coco.mount_each(process_session, sessions, src, exclude, ingest_fp, tables)


class Pipeline:
    """Owns the CocoIndex environment and the one live update. Used by the daemon."""

    def __init__(self, paths: Paths, settings: Settings) -> None:
        self._paths = paths
        self._sources = settings.enabled_specs()
        self._exclude = settings.exclude
        self._task: asyncio.Task[None] | None = None
        self._ready = asyncio.Event()
        self._failed: BaseException | None = None
        self._errors: deque[str] = deque(maxlen=50)
        self._stats: dict[str, Any] = {}
        self._conn: coco_sqlite.ManagedConnection | None = None
        self._env: coco.Environment | None = None

    @property
    def sources(self) -> tuple[SourceSpec, ...]:
        return self._sources

    @property
    def phase(self) -> str:
        return PHASE_LIVE if self._ready.is_set() else PHASE_SCANNING

    def recent_errors(self) -> list[str]:
        return list(self._errors)

    def source_errors(self) -> dict[str, str]:
        """Current problems of sources, by name. Checked when asked."""
        out: dict[str, str] = {}
        for src in self._sources:
            if not Path(src.root).is_dir():
                out[src.name] = f"{src.root} is not a directory"
        return out

    def stats(self) -> dict[str, Any]:
        return dict(self._stats)

    async def start(self) -> None:
        """Create the environment and start the live update. Returns at once."""
        self._conn = coco_sqlite.connect(str(self._paths.store_db), load_vec=False)
        # WAL with synchronous=NORMAL cannot corrupt the database. A power loss can drop the
        # last commits, and the next scan writes them again. FULL would sync the disk on each
        # of the six commits of every session.
        with self._conn.readonly() as raw_conn:
            raw_conn.execute("PRAGMA synchronous=NORMAL")
        context = coco.ContextProvider()
        context.provide(STORE_DB, self._conn)
        env = coco.Environment(
            coco.Settings.from_env(self._paths.cocoindex_db), context_provider=context
        )
        self._env = env
        fingerprint = ingest_fingerprint()
        sources, exclude, record_error = self._sources, self._exclude, self._record_error

        @coco.fn
        async def app_main() -> None:
            tables = await _mount_tables()
            async with coco.exception_handler(record_error):
                for src in sources:
                    await coco.mount(
                        coco.component_subpath("source", src.name),
                        process_source,
                        src,
                        exclude,
                        fingerprint,
                        tables,
                    )

        self._app: coco.App[[], None] = coco.App(
            coco.AppConfig(
                name="cocomem", environment=env, max_inflight_components=MAX_INFLIGHT_SESSIONS
            ),
            app_main,
        )
        self._task = asyncio.ensure_future(self._run())

    def _record_error(self, exc: BaseException, ctx: Any) -> None:
        message = f"{getattr(ctx, 'stable_path', '?')}: {type(exc).__name__}: {exc}"
        log.error("component failed: %s", message)
        self._errors.append(message[:500])

    async def _run(self) -> None:
        try:
            handle = self._app.update(live=True)
            async for snapshot in handle.watch():
                if snapshot.status == coco.UpdateStatus.READY:
                    if not self._ready.is_set():
                        log.info("first scan done")
                    self._ready.set()
                self._stats = _stats_dict(snapshot.stats)
        except asyncio.CancelledError:
            raise
        except BaseException as e:  # noqa: BLE001 - reported through status, then re-raised
            self._failed = e
            self._errors.append(f"update stopped: {type(e).__name__}: {e}"[:500])
            log.exception("the live update stopped")
            self._ready.set()
            raise

    async def wait_ready(self, timeout_s: float) -> bool:
        """Wait until the first scan is done. False at the timeout."""
        try:
            await asyncio.wait_for(self._ready.wait(), timeout=timeout_s)
            return True
        except TimeoutError:
            return False

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(BaseException):
                await asyncio.wait_for(task, timeout=3.0)
        env, self._env = self._env, None
        if env is not None:
            with contextlib.suppress(Exception):
                await asyncio.to_thread(env.close)  # waits for writes in flight
        # The SQLite connection is not closed here. A write of the cancelled update can still
        # be running in a worker thread, and closing a connection under it crashes the
        # process. The daemon exits right after this; the connection goes with the process.
        self._conn = None


def _stats_dict(stats: Any) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for name in ("by_component",):
        value = getattr(stats, name, None)
        if isinstance(value, dict):
            for comp, s in value.items():
                out[str(comp)] = {
                    k: getattr(s, k)
                    for k in dir(s)
                    if k.startswith("num_") and isinstance(getattr(s, k), int)
                }
    return out
