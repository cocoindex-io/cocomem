"""The CocoIndex app, run in process against generated session files."""

from __future__ import annotations

import asyncio
import os
import shutil
import sqlite3
from collections.abc import Iterator
from pathlib import Path, PurePath
from typing import Any

import pytest

import builders
import cocomem
from cocomem import ingest, pipeline, schema, settings
from cocomem.adapters import adapter_for
from cocomem.paths import Paths
from cocomem.settings import ExcludeSpec, Settings, Source


def _settings(*roots: tuple[str, str, Path], exclude: ExcludeSpec | None = None) -> Settings:
    return Settings(
        sources=[Source(name=name, agent=agent, root=str(root)) for name, agent, root in roots],
        exclude=exclude or ExcludeSpec(),
    )


class Runner:
    """Starts a pipeline the way the daemon does, and stops it."""

    def __init__(self, paths: Paths, settings: Settings) -> None:
        self.paths, self.settings = paths, settings
        self.pipeline: pipeline.Pipeline | None = None

    async def __aenter__(self) -> Runner:
        state = schema.ensure_store(self.paths)
        self.pipeline = pipeline.Pipeline(self.paths, self.settings)
        await self.pipeline.start()
        schema.finish_store(self.paths, state)
        assert await self.pipeline.wait_ready(60), self.pipeline.recent_errors()
        return self

    async def __aexit__(self, *exc: object) -> None:
        assert self.pipeline is not None
        await self.pipeline.stop()

    def q(self, sql: str, *args: object) -> list[tuple]:
        conn = sqlite3.connect(f"file:{self.paths.store_db}?mode=ro", uri=True)
        try:
            return conn.execute(sql, args).fetchall()
        finally:
            conn.close()

    async def until(self, sql: str, expect: object, timeout: float = 5.0) -> None:
        deadline = asyncio.get_running_loop().time() + timeout
        got: object = None
        while asyncio.get_running_loop().time() < deadline:
            got = self.q(sql)[0][0]
            if got == expect:
                return
            await asyncio.sleep(0.05)
        errors = self.pipeline.recent_errors() if self.pipeline else []
        raise AssertionError(f"{sql!r} gave {got!r}, wanted {expect!r}; {errors}")


def _claude_session(
    root: Path, session_id: str, words: list[str], cwd: str = builders.DEFAULT_CWD
) -> Path:
    path = root / "-repo" / f"{session_id}.jsonl"
    clock = builders.Clock()
    records = []
    for word in words:
        records.append(
            builders.claude_user(
                f"please look at {word}", session_id=session_id, ts=clock(), cwd=cwd
            )
        )
        records.append(
            builders.claude_assistant(
                f"done with {word}", session_id=session_id, ts=clock(), cwd=cwd
            )
        )
    builders.write_jsonl(path, records)
    return path


UUID_A = "11111111-1111-4111-8111-111111111111"
UUID_B = "22222222-2222-4222-8222-222222222222"
UUID_C = "33333333-3333-4333-8333-333333333333"


async def test_build_append_delete_live(cocomem_home: Paths, tmp_path: Path) -> None:
    root = tmp_path / "claude" / "projects"
    a = _claude_session(root, UUID_A, ["alphaword"])
    _claude_session(root, UUID_B, ["betaword"])
    async with Runner(cocomem_home, _settings(("claude", "claude-code", root))) as r:
        assert r.q("select count(*) from sessions")[0][0] == 2
        assert r.q("select count(*) from events_fts where events_fts match 'alphaword'")[0][0] == 2
        rowids = r.q("select rowid from events where session_id = ? order by seq", UUID_B)

        builders.append_jsonl(a, [builders.claude_user("now gammaword", session_id=UUID_A)])
        await r.until("select count(*) from events_fts where events_fts match 'gammaword'", 1)
        await r.until(f"select n_prompts from sessions where session_id = '{UUID_A}'", 2)
        assert r.q("select rowid from events where session_id = ? order by seq", UUID_B) == rowids

        _claude_session(root, UUID_C, ["deltaword"])
        await r.until("select count(*) from sessions", 3)

        os.remove(a)
        await r.until(f"select count(*) from events where session_id = '{UUID_A}'", 0)
        assert r.q("select count(*) from events_fts where events_fts match 'alphaword'")[0][0] == 0
        for table in ("sessions", "turns"):
            assert r.q(f"select count(*) from {table} where session_id = ?", UUID_A)[0][0] == 0
        conn = sqlite3.connect(cocomem_home.store_db)
        conn.execute("INSERT INTO events_fts(events_fts) VALUES('integrity-check')")
        conn.close()


async def test_no_change_run_processes_nothing(
    cocomem_home: Paths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "claude" / "projects"
    _claude_session(root, UUID_A, ["alphaword"])
    settings = _settings(("claude", "claude-code", root))
    async with Runner(cocomem_home, settings) as r:
        before = r.q("select rowid, text from events order by rowid")
    runs: list[str] = []
    original = ingest.normalize.normalize

    def counting(raw, *args, **kwargs):  # type: ignore[no-untyped-def]
        runs.append(raw.session_id)
        return original(raw, *args, **kwargs)

    monkeypatch.setattr(ingest.normalize, "normalize", counting)
    async with Runner(cocomem_home, settings) as r:
        assert r.q("select rowid, text from events order by rowid") == before
    assert runs == []


async def test_codex_compression_and_archive_keep_rows(cocomem_home: Paths, tmp_path: Path) -> None:
    home = tmp_path / "codex"
    plain = builders.codex_session_path(home)
    builders.write_jsonl(plain, builders.sample_codex())
    codex = _settings(("codex", "codex", home))
    async with Runner(cocomem_home, codex) as r:
        full = r.q("select seq, block, kind, text from events order by seq, block")
        assert full

    zst = builders.compress_file(plain)
    async with Runner(cocomem_home, codex) as r:

        async def same(raw_compressed: int, where: str) -> None:
            await r.until("select raw_compressed from sessions", raw_compressed)
            await r.until(f"select count(*) from sessions where raw_path like '%{where}%'", 1)
            assert r.q("select seq, block, kind, text from events order by seq, block") == full
            assert Path(r.q("select raw_path from sessions")[0][0]).exists()

        # A scan that finds both forms takes the plain one. (What a live change does while
        # both exist is in the tests of the subscriber below, where nothing depends on time.)
        assert r.q("select raw_compressed, raw_path from sessions") == [(0, str(plain))]
        os.remove(plain)  # the file that declared the rows goes; the other form survives
        await same(1, ".jsonl.zst")
        archived = builders.codex_session_path(home, archived=True, compressed=True)
        archived.parent.mkdir(parents=True)
        os.rename(zst, archived)
        await same(1, "archived_sessions")
        assert r.q("select count(*) from sessions")[0][0] == 1


async def test_source_root_behind_a_symbolic_link(cocomem_home: Paths, tmp_path: Path) -> None:
    real = tmp_path / "real" / "projects"
    _claude_session(real, UUID_A, ["alphaword"])
    (tmp_path / "profile").symlink_to(tmp_path / "real")
    linked = tmp_path / "profile" / "projects"
    async with Runner(cocomem_home, _settings(("claude", "claude-code", linked))) as r:
        assert r.pipeline is not None and r.pipeline.recent_errors() == []
        assert r.q("select session_id from sessions") == [(UUID_A,)]
        assert Path(r.q("select raw_path from sessions")[0][0]).exists()
        _claude_session(real, UUID_B, ["betaword"])  # and a live change under the link
        await r.until("select count(*) from sessions", 2)


async def test_missing_source_root_keeps_rows(cocomem_home: Paths, tmp_path: Path) -> None:
    root_a = tmp_path / "a" / "projects"
    root_b = tmp_path / "b" / "projects"
    _claude_session(root_a, UUID_A, ["alphaword"])
    _claude_session(root_b, UUID_B, ["betaword"])
    settings = _settings(("a", "claude-code", root_a), ("b", "claude-code", root_b))
    async with Runner(cocomem_home, settings) as r:
        assert r.q("select count(*) from sessions")[0][0] == 2
    root_b.rename(tmp_path / "b" / "away")
    async with Runner(cocomem_home, settings) as r:
        assert r.q("select count(*) from sessions")[0][0] == 2
        assert "b" in r.pipeline.source_errors()  # type: ignore[union-attr]
    (tmp_path / "b" / "away").rename(root_b)
    async with Runner(cocomem_home, settings) as r:
        assert r.q("select count(*) from sessions")[0][0] == 2
        assert r.pipeline.source_errors() == {}  # type: ignore[union-attr]


async def test_same_session_in_two_sources(cocomem_home: Paths, tmp_path: Path) -> None:
    root_a = tmp_path / "a" / "projects"
    root_b = tmp_path / "b" / "projects"
    _claude_session(root_a, UUID_A, ["alphaword"])
    _claude_session(root_b, UUID_A, ["betaword", "gammaword"])
    settings = _settings(("a", "claude-code", root_a), ("b", "claude-code", root_b))
    async with Runner(cocomem_home, settings) as r:
        assert r.q("select source, n_prompts from sessions order by source") == [("a", 1), ("b", 2)]
        assert r.q("select distinct source from events where text like '%alphaword%'") == [("a",)]
        assert r.q("select distinct source from events where text like '%gammaword%'") == [("b",)]


async def test_exclusions_remove_and_restore(cocomem_home: Paths, tmp_path: Path) -> None:
    root = tmp_path / "claude" / "projects"
    _claude_session(root, UUID_A, ["alphaword"])
    _claude_session(root, UUID_B, ["betaword"])
    source = ("claude", "claude-code", root)
    async with Runner(cocomem_home, _settings(source)) as r:
        assert r.q("select count(*) from sessions")[0][0] == 2
    async with Runner(
        cocomem_home, _settings(source, exclude=ExcludeSpec(sessions=(UUID_A,)))
    ) as r:
        assert r.q("select session_id from sessions") == [(UUID_B,)]
        assert r.q("select count(*) from events where session_id = ?", UUID_A)[0][0] == 0
    async with Runner(cocomem_home, _settings(source)) as r:
        assert r.q("select count(*) from sessions")[0][0] == 2


async def test_excluded_paths_are_not_indexed(cocomem_home: Paths, tmp_path: Path) -> None:
    root = tmp_path / "claude" / "projects"
    _claude_session(root, UUID_A, ["alphaword"], cwd="/work/private/app")
    _claude_session(root, UUID_B, ["betaword"], cwd="/work/private-notes")
    _claude_session(root, UUID_C, ["gammaword"], cwd="/work/open/app")
    source = ("claude", "claude-code", root)

    async def indexed(*patterns: str) -> list[str]:
        exclude = ExcludeSpec(paths=tuple(settings.exclude_path(p) for p in patterns))
        async with Runner(cocomem_home, _settings(source, exclude=exclude)) as r:
            return [row[0] for row in r.q("select session_id from sessions order by 1")]

    assert await indexed() == [UUID_A, UUID_B, UUID_C]
    # A directory covers what is under it, and not a sibling whose name starts the same.
    assert await indexed("/work/private/") == [UUID_B, UUID_C]
    assert await indexed("/work/*/app") == [UUID_B]
    assert await indexed("/work/private*") == [UUID_C]
    assert await indexed() == [UUID_A, UUID_B, UUID_C]


def test_exclude_path_must_be_absolute(cocomem_home: Paths) -> None:
    home = os.environ["HOME"]
    assert settings.exclude_path("~/private/") == f"{home}/private"
    assert settings.exclude_path("/") == "/"
    with pytest.raises(settings.SettingsError, match="not absolute"):
        settings.exclude_path("private")


async def test_ingest_fingerprint_reruns_every_session(
    cocomem_home: Paths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "claude" / "projects"
    _claude_session(root, UUID_A, ["alphaword"])
    settings = _settings(("claude", "claude-code", root))
    async with Runner(cocomem_home, settings) as r:
        assert r.q("select count(*) from events where text like '%alphaword%'")[0][0] == 2
    original = ingest.normalize.redact
    monkeypatch.setattr(
        ingest.normalize, "redact", lambda text: original(text).replace("alphaword", "[x]")
    )
    monkeypatch.setattr(ingest, "fingerprint", lambda: "another-fingerprint")
    async with Runner(cocomem_home, settings) as r:
        assert r.q("select count(*) from events where text like '%alphaword%'")[0][0] == 0


def test_ingest_fingerprint_covers_the_code_that_decides_rows(tmp_path: Path) -> None:
    package = tmp_path / "cocomem"
    shutil.copytree(
        Path(cocomem.__file__).parent, package, ignore=shutil.ignore_patterns("__pycache__")
    )
    before = ingest.fingerprint(package)
    assert before == ingest.fingerprint()  # the default is the installed package

    def changed_by(rel: str, text: str | None = None) -> bool:
        """Whether one more line in a file (or a new file) gives another fingerprint."""
        file = package / rel
        original = file.read_bytes() if file.exists() else None
        file.write_bytes((original or b"") + (text or "# one more line\n").encode())
        try:
            return ingest.fingerprint(package) != before
        finally:
            if original is None:
                file.unlink()
            else:
                file.write_bytes(original)
            assert ingest.fingerprint(package) == before

    covered = ["model.py", "normalize.py", "redact.py", "identity.py", "ingest.py"]
    covered += [f"adapters/{f.name}" for f in (package / "adapters").glob("*.py")]
    assert {"adapters/__init__.py", "adapters/base.py", "adapters/codex.py"} <= set(covered)
    assert [rel for rel in covered if not changed_by(rel)] == []
    assert changed_by("adapters/another_agent.py")  # found by listing, not from a list

    not_covered = ["settings.py", "pipeline.py", "store.py", "render.py", "adapters/notes.txt"]
    assert [rel for rel in not_covered if changed_by(rel)] == []


# --- the live update's own state ------------------------------------------------------------


async def test_a_failed_update_is_a_phase_of_its_own(
    cocomem_home: Paths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "claude" / "projects"
    _claude_session(root, UUID_A, ["alphaword"])

    async def broken() -> None:
        raise RuntimeError("the tables cannot be mounted")

    monkeypatch.setattr(pipeline, "_mount_tables", broken)
    state = schema.ensure_store(cocomem_home)
    runner = pipeline.Pipeline(cocomem_home, _settings(("claude", "claude-code", root)))
    assert runner.phase == pipeline.PHASE_SCANNING and runner.failure() is None
    await runner.start()
    schema.finish_store(cocomem_home, state)
    try:
        assert await runner.wait_ready(60) is False  # long before the timeout
        assert runner.phase == pipeline.PHASE_FAILED
        assert "RuntimeError: the tables cannot be mounted" in (runner.failure() or "")
        assert await runner.wait_ready(60) is False
    finally:
        await runner.stop()
    assert runner.phase == pipeline.PHASE_FAILED


async def test_stop_lets_a_cancellation_from_outside_pass(cocomem_home: Paths) -> None:
    runner = pipeline.Pipeline(cocomem_home, Settings())
    cancelled, may_end = asyncio.Event(), asyncio.Event()

    async def slow_to_end() -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            await may_end.wait()
            raise

    runner._task = asyncio.ensure_future(slow_to_end())
    await asyncio.sleep(0)  # the task is inside its wait
    stopping = asyncio.ensure_future(runner.stop())
    await cancelled.wait()  # stop() has cancelled the task and waits for it
    stopping.cancel()
    may_end.set()
    with pytest.raises(asyncio.CancelledError):
        await stopping


def test_check_cocoindex_names_what_is_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    pipeline.check_cocoindex()  # the installed one has everything

    def walk_dir_without_debounce(path: Path, *, live: bool = False) -> None:
        return None

    monkeypatch.setattr(pipeline.localfs, "walk_dir", walk_dir_without_debounce)
    monkeypatch.delattr(pipeline.coco_sqlite.TableTarget, "declare_fts_index")
    with pytest.raises(pipeline.CocoIndexTooOldError) as failure:
        pipeline.check_cocoindex()
    assert "declare_fts_index" in str(failure.value) and "debounce" in str(failure.value)


# --- sessions from files: the subscriber, driven by hand ----------------------------------

CODEX_ID = builders.CODEX_SESSION_ID
PLAIN = builders.codex_session_path(Path()).as_posix()
ARCHIVED = builders.codex_session_path(Path(), archived=True, compressed=True).as_posix()


class Handle:
    async def ready(self) -> None:
        return None


class FakeSubscriber:
    """Stands in for CocoIndex's subscriber: records what it is given, one call at a time.

    A call ends only when the test lets it, so calls of one session can pile up behind it.
    """

    def __init__(self) -> None:
        self.given: list[tuple[str, str, Any]] = []
        self.inside = 0
        self.entered = asyncio.Event()
        self.may_end = asyncio.Event()

    async def _call(self, operation: tuple[str, str, Any]) -> Handle:
        self.inside += 1
        assert self.inside == 1, "two operations of one session overlap"
        self.given.append(operation)
        self.entered.set()
        await self.may_end.wait()
        self.inside -= 1
        return Handle()

    async def update(self, key: str, value: Any) -> Handle:
        return await self._call(("update", key, value))

    async def delete(self, key: str) -> Handle:
        return await self._call(("delete", key, None))


class NoFiles:
    def __aiter__(self) -> Iterator[Any]:
        raise AssertionError("not scanned in these tests")


def _subscriber(*files: str) -> tuple[pipeline._SessionSubscriber, FakeSubscriber, Any]:
    view = pipeline.SessionFiles(NoFiles(), adapter_for("codex"))  # type: ignore[arg-type]
    if files:
        view._sessions[CODEX_ID] = pipeline._Session(files={rel: rel for rel in files})  # type: ignore[misc]
    fake = FakeSubscriber()
    return pipeline._SessionSubscriber(fake, view), fake, view  # type: ignore[arg-type]


@pytest.mark.parametrize("delete_first", [True, False])
async def test_a_move_ends_with_the_file_that_is_left(delete_first: bool) -> None:
    """A session file moves to the archive while an earlier change of it is still applied.

    The move is a delete and a create that arrive in either order. Whatever the order, the
    last thing passed on is an update with the archived file, and nothing overlaps.
    """
    subscriber, fake, view = _subscriber(PLAIN)
    first = asyncio.ensure_future(subscriber.update(PLAIN, "plain, appended"))
    await fake.entered.wait()  # the engine is busy with the first change

    gone = subscriber.delete(PLAIN)
    created = subscriber.update(ARCHIVED, "archived")
    changes = [gone, created] if delete_first else [created, gone]
    moved = [asyncio.ensure_future(change) for change in changes]
    await asyncio.sleep(0)  # both have changed the set of files and wait their turn
    fake.may_end.set()
    await asyncio.gather(first, *moved)

    assert fake.given[0] == ("update", CODEX_ID, "plain, appended")
    assert fake.given[-1] == ("update", CODEX_ID, "archived")
    assert ("delete", CODEX_ID, None) not in fake.given
    assert list(view._sessions[CODEX_ID].files) == [ARCHIVED]


@pytest.mark.parametrize("delete_first", [True, False])
async def test_a_session_with_two_forms_keeps_the_preferred_one(delete_first: bool) -> None:
    subscriber, fake, view = _subscriber(PLAIN)
    fake.may_end.set()
    # The compressed copy appears next to the plain file: the plain one stays.
    await subscriber.update(ARCHIVED, "archived")
    assert fake.given[-1] == ("update", CODEX_ID, PLAIN)
    # Then one of the two goes, and the other is what the session is read from.
    if delete_first:
        await subscriber.delete(PLAIN)
        assert fake.given[-1] == ("update", CODEX_ID, "archived")
    else:
        await subscriber.delete(ARCHIVED)
        assert fake.given[-1] == ("update", CODEX_ID, PLAIN)
    assert len(view._sessions[CODEX_ID].files) == 1


async def test_a_deleted_session_leaves_nothing_behind() -> None:
    subscriber, fake, view = _subscriber(PLAIN)
    fake.may_end.set()
    await subscriber.delete(PLAIN)
    assert fake.given == [("delete", CODEX_ID, None)]
    assert view._sessions == {}  # the files and the lock of the session are gone

    # A file that was never seen (made and removed between two looks) is a delete too.
    await subscriber.delete(ARCHIVED)
    assert fake.given[-1] == ("delete", CODEX_ID, None) and view._sessions == {}


async def test_a_file_that_comes_back_during_its_delete_wins() -> None:
    subscriber, fake, view = _subscriber(PLAIN)
    deleting = asyncio.ensure_future(subscriber.delete(PLAIN))
    await fake.entered.wait()  # the delete is with the engine
    lock = view._sessions[CODEX_ID].lock  # the session is kept while a change is on its way
    back = asyncio.ensure_future(subscriber.update(PLAIN, "written again"))
    await asyncio.sleep(0)
    assert view._sessions[CODEX_ID].lock is lock and len(fake.given) == 1
    fake.may_end.set()
    await asyncio.gather(deleting, back)
    assert fake.given == [("delete", CODEX_ID, None), ("update", CODEX_ID, "written again")]
    assert list(view._sessions[CODEX_ID].files) == [PLAIN]


async def test_scan_gives_one_preferred_file_for_each_session() -> None:
    other = builders.codex_session_path(Path(), UUID_A).as_posix()

    class Files:
        async def __aiter__(self):  # type: ignore[no-untyped-def]
            for rel in (ARCHIVED, other, PLAIN):
                yield rel, rel

    view = pipeline.SessionFiles(Files(), adapter_for("codex"))  # type: ignore[arg-type]
    assert [item async for item in view] == sorted([(CODEX_ID, PLAIN), (UUID_A, other)])
    assert adapter_for("codex").session_id(PurePath(PLAIN)) == CODEX_ID


# --- the store file at daemon start ---------------------------------------------------------


@pytest.fixture
def statements(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every SQL statement that ``schema`` runs, on any connection it opens."""
    seen: list[str] = []
    connect = sqlite3.connect

    def traced(*args: Any, **kwargs: Any) -> sqlite3.Connection:
        conn = connect(*args, **kwargs)
        conn.set_trace_callback(seen.append)
        return conn

    monkeypatch.setattr(schema.sqlite3, "connect", traced)
    return seen


def _new_store(paths: Paths) -> schema.StoreState:
    state = schema.ensure_store(paths)
    schema.finish_store(paths, state)
    return state


def test_a_sound_store_is_checked_with_one_small_query(
    cocomem_home: Paths, statements: list[str]
) -> None:
    state = _new_store(cocomem_home)
    statements.clear()
    again = schema.ensure_store(cocomem_home)
    assert again == schema.StoreState(store_id=state.store_id, rebuilt=False)
    assert statements == ["SELECT key, value FROM meta"]


def test_a_store_without_meta_is_checked_and_emptied_in_place(
    cocomem_home: Paths, statements: list[str]
) -> None:
    conn = sqlite3.connect(cocomem_home.store_db)
    conn.execute("CREATE TABLE unrelated (x)")
    conn.close()
    inode = cocomem_home.store_db.stat().st_ino
    statements.clear()
    assert schema.ensure_store(cocomem_home).rebuilt
    assert "PRAGMA quick_check" in statements
    assert cocomem_home.store_db.stat().st_ino == inode
    conn = sqlite3.connect(cocomem_home.store_db)
    assert [row[0] for row in conn.execute("SELECT name FROM sqlite_master")] == [
        "meta",
        "sqlite_autoindex_meta_1",
    ]
    conn.close()


def _not_a_database(paths: Paths) -> None:
    paths.store_db.write_bytes(b"this is not a database file" * 100)


def _malformed(paths: Paths) -> None:
    _new_store(paths)
    conn = sqlite3.connect(paths.store_db)
    conn.execute("PRAGMA journal_mode=DELETE")
    conn.execute("CREATE TABLE filler (x)")
    conn.executemany("INSERT INTO filler VALUES (?)", [("y" * 500,) for _ in range(500)])
    conn.commit()
    conn.close()
    data = paths.store_db.read_bytes()
    paths.store_db.write_bytes(data[: len(data) // 2])


def _fails_quick_check(paths: Paths) -> None:
    # No meta table, so SQLite does not say what is wrong, and pages that are damaged.
    conn = sqlite3.connect(paths.store_db)
    conn.execute("CREATE TABLE filler (x)")
    conn.execute("CREATE INDEX filler_x ON filler (x)")
    conn.executemany(
        "INSERT INTO filler VALUES (?)", [(f"{i:06d}" + "y" * 300,) for i in range(3000)]
    )
    conn.commit()
    (page_size,) = conn.execute("PRAGMA page_size").fetchone()
    conn.close()
    data = bytearray(paths.store_db.read_bytes())
    data[5 * page_size : 40 * page_size] = b"\xff" * (35 * page_size)
    paths.store_db.write_bytes(bytes(data))


@pytest.mark.parametrize("damage", [_not_a_database, _malformed, _fails_quick_check])
def test_a_damaged_store_is_deleted_and_built_again(cocomem_home: Paths, damage: Any) -> None:
    damage(cocomem_home)
    inode = cocomem_home.store_db.stat().st_ino
    assert schema.needs_rebuild(cocomem_home) == "the store cannot be read"
    state = schema.ensure_store(cocomem_home)
    assert state.rebuilt and cocomem_home.rebuild_marker.exists()
    assert cocomem_home.store_db.stat().st_ino != inode  # a new file, not the old one emptied
    schema.finish_store(cocomem_home, state)
    assert schema.needs_rebuild(cocomem_home) is None


def test_a_locked_store_is_not_deleted(
    cocomem_home: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(schema, "_BUSY_TIMEOUT_S", 0.05)
    _new_store(cocomem_home)
    holder = sqlite3.connect(cocomem_home.store_db, isolation_level=None)
    holder.execute("PRAGMA journal_mode=DELETE")  # so that a writer keeps readers out
    holder.execute("BEGIN EXCLUSIVE")
    inode = cocomem_home.store_db.stat().st_ino
    try:
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            schema.ensure_store(cocomem_home)
    finally:
        holder.execute("ROLLBACK")
        holder.close()
    assert cocomem_home.store_db.stat().st_ino == inode
    assert not cocomem_home.rebuild_marker.exists()
    assert schema.needs_rebuild(cocomem_home) is None  # as good as before


def test_a_store_that_cannot_be_opened_is_an_error(cocomem_home: Paths) -> None:
    cocomem_home.store_db.mkdir()
    with pytest.raises(sqlite3.OperationalError, match="unable to open"):
        schema.ensure_store(cocomem_home)
    assert cocomem_home.store_db.is_dir() and not cocomem_home.rebuild_marker.exists()


def test_cocoindex_state_that_cannot_be_removed_stops_the_rebuild(
    cocomem_home: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = _new_store(cocomem_home)
    cocomem_home.cocoindex_store_id.write_text("another-store\n")

    def refuse(path: Path) -> None:
        raise PermissionError(13, "Permission denied", str(path))

    monkeypatch.setattr(schema.shutil, "rmtree", refuse)
    with pytest.raises(PermissionError):
        schema.ensure_store(cocomem_home)
    # The old state was not bound to an emptied store, and the next start tries again.
    conn = sqlite3.connect(cocomem_home.store_db)
    assert schema.read_meta(conn)["store_id"] == state.store_id
    conn.close()
    assert cocomem_home.rebuild_marker.exists()


async def test_rebuild_when_stores_do_not_match(cocomem_home: Paths, tmp_path: Path) -> None:
    root = tmp_path / "claude" / "projects"
    _claude_session(root, UUID_A, ["alphaword"])
    settings = _settings(("claude", "claude-code", root))
    async with Runner(cocomem_home, settings) as r:
        count = r.q("select count(*) from events")[0][0]
    inode = cocomem_home.store_db.stat().st_ino
    cocomem_home.cocoindex_store_id.write_text("something-else\n")
    assert schema.needs_rebuild(cocomem_home)
    async with Runner(cocomem_home, settings) as r:
        assert r.q("select count(*) from events")[0][0] == count
    assert cocomem_home.store_db.stat().st_ino == inode  # reset in place, not deleted
    assert schema.needs_rebuild(cocomem_home) is None
