"""A source that is an agent's database: polled, versioned per session, read back raw.

A small fake agent keeps its sessions in SQLite, so these tests depend on no real agent's
schema. The adapters of real database agents have tests of their own.
"""

from __future__ import annotations

import datetime
import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path, PurePath

import pytest

from cocomem import adapters, discovery, ingest, pipeline
from cocomem.adapters.base import DatabaseAdapter, iter_records, jsonl, open_database
from cocomem.model import KIND_ANSWER, KIND_PROMPT, RawBlock, RawRecord, RawSession
from cocomem.paths import Paths
from cocomem.settings import ExcludeSpec, Settings, Source
from test_pipeline import Runner

AGENT = "fake-db"


class FakeDatabaseAdapter:
    """Sessions in two tables: ``session(id, cwd, updated)`` and
    ``message(session_id, n, role, text)``."""

    agent = AGENT

    def default_roots(self) -> list[Path]:
        return []

    def list_sessions(self, db: Path) -> dict[str, str]:
        with open_database(db) as conn:
            rows = conn.execute(
                "SELECT s.id, s.updated, count(m.n) FROM session s "
                "LEFT JOIN message m ON m.session_id = s.id GROUP BY s.id"
            ).fetchall()
        return {row[0]: f"{row[1]}:{row[2]}" for row in rows}

    def export_session(self, db: Path, session_id: str) -> bytes | None:
        with open_database(db) as conn:
            head = conn.execute("SELECT id, cwd FROM session WHERE id = ?", (session_id,))
            session = head.fetchone()
            if session is None:
                return None
            messages = conn.execute(
                "SELECT role, text FROM message WHERE session_id = ? ORDER BY n", (session_id,)
            ).fetchall()
        return jsonl(
            [
                {"type": "session", "id": session["id"], "cwd": session["cwd"]},
                *({"type": m["role"], "text": m["text"]} for m in messages),
            ]
        )

    def decode(self, rel_path: PurePath, data: bytes) -> bytes:
        return data

    def parse(self, rel_path: PurePath, data: bytes, path: Path | None = None) -> RawSession:
        raw = RawSession(session_id=str(rel_path))
        for seq, obj in iter_records(data, raw):
            if obj["type"] == "session":
                raw.cwd = obj["cwd"]
            else:
                kind = KIND_PROMPT if obj["type"] == "user" else KIND_ANSWER
                block = RawBlock(kind=kind, text=obj["text"])
                raw.records.append(RawRecord(seq=seq, ts=None, blocks=[block]))
        return raw


class FakeDb:
    def __init__(self, path: Path) -> None:
        self.path = path
        conn = self._connect()
        conn.executescript(
            "PRAGMA journal_mode=WAL;"
            "CREATE TABLE session (id TEXT PRIMARY KEY, cwd TEXT, updated INTEGER);"
            "CREATE TABLE message (session_id TEXT, n INTEGER, role TEXT, text TEXT);"
        )
        conn.close()

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, isolation_level=None)

    def add(self, session_id: str, *texts: str) -> None:
        conn = self._connect()
        try:
            row = conn.execute("SELECT updated FROM session WHERE id = ?", (session_id,))
            found = row.fetchone()
            if found is None:
                conn.execute("INSERT INTO session VALUES (?, '/home/dev/repo', 0)", (session_id,))
            n = conn.execute(
                "SELECT count(*) FROM message WHERE session_id = ?", (session_id,)
            ).fetchone()[0]
            for i, text in enumerate(texts):
                role = "user" if (n + i) % 2 == 0 else "assistant"
                conn.execute(
                    "INSERT INTO message VALUES (?, ?, ?, ?)", (session_id, n + i, role, text)
                )
            conn.execute("UPDATE session SET updated = updated + 1 WHERE id = ?", (session_id,))
        finally:
            conn.close()

    def remove(self, session_id: str) -> None:
        conn = self._connect()
        try:
            conn.execute("DELETE FROM message WHERE session_id = ?", (session_id,))
            conn.execute("DELETE FROM session WHERE id = ?", (session_id,))
        finally:
            conn.close()


@pytest.fixture
def fake_agent(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    real = adapters.all_adapters

    def with_fake() -> dict[str, adapters.AnyAdapter]:
        return {**real(), AGENT: FakeDatabaseAdapter()}

    monkeypatch.setattr(adapters, "all_adapters", with_fake)
    monkeypatch.setattr(discovery, "all_adapters", with_fake)
    monkeypatch.setattr(pipeline, "DATABASE_POLL", datetime.timedelta(milliseconds=50))
    yield


def _settings(db: Path) -> Settings:
    return Settings(sources=[Source(name="fake", agent=AGENT, root=str(db))], exclude=ExcludeSpec())


def test_the_fake_is_a_database_adapter() -> None:
    assert isinstance(FakeDatabaseAdapter(), DatabaseAdapter)


async def test_database_sessions_follow_the_database(
    fake_agent: None, cocomem_home: Paths, tmp_path: Path
) -> None:
    db = FakeDb(tmp_path / "agent.db")
    db.add("s-a", "look at alphaword", "done")
    db.add("s-b", "look at betaword", "done")
    async with Runner(cocomem_home, _settings(db.path)) as r:
        assert r.q("select count(*) from sessions")[0][0] == 2
        assert r.q("select count(*) from events_fts where events_fts match 'alphaword'")[0][0] == 1
        rowids = r.q("select rowid from events where session_id = 's-b' order by seq")

        db.add("s-a", "now gammaword")
        await r.until("select count(*) from events_fts where events_fts match 'gammaword'", 1)
        # The other session did not change, so its rows were not written again.
        assert r.q("select rowid from events where session_id = 's-b' order by seq") == rowids

        db.add("s-c", "look at deltaword")
        await r.until("select count(*) from sessions", 3)

        db.remove("s-a")
        await r.until("select count(*) from events where session_id = 's-a'", 0)
        assert r.q("select count(*) from sessions where session_id = 's-a'")[0][0] == 0

        raw_path = r.q("select raw_path from sessions where session_id = 's-b'")[0][0]
        assert raw_path == f"{db.path}#s-b"
        lines = adapters.read_session_text(AGENT, raw_path).decode().splitlines()
        assert [json.loads(line)["type"] for line in lines] == ["session", "user", "assistant"]
        assert r.q("select seq from events where session_id = 's-b' order by seq") == [(1,), (2,)]


async def test_an_unchanged_database_is_not_read_again(
    fake_agent: None, cocomem_home: Paths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = FakeDb(tmp_path / "agent.db")
    db.add("s-a", "look at alphaword", "done")
    settings = _settings(db.path)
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


async def test_a_database_that_is_not_there_has_no_sessions(
    fake_agent: None, cocomem_home: Paths, tmp_path: Path
) -> None:
    missing = tmp_path / "none.db"
    async with Runner(cocomem_home, _settings(missing)) as r:
        assert r.q("select count(*) from sessions")[0][0] == 0
        assert r.pipeline is not None
        assert r.pipeline.source_errors() == {"fake": f"{missing} is not a file"}
        db = FakeDb(missing)
        db.add("s-a", "look at alphaword")
        await r.until("select count(*) from sessions", 1)


def test_raw_read_of_a_session_that_is_gone(fake_agent: None, tmp_path: Path) -> None:
    db = FakeDb(tmp_path / "agent.db")
    db.add("s-a", "hello")
    with pytest.raises(FileNotFoundError):
        adapters.read_session_text(AGENT, f"{db.path}#s-gone")
    with pytest.raises(FileNotFoundError):
        adapters.read_session_text(AGENT, f"{tmp_path / 'other.db'}#s-a")


def test_discovery_counts_database_sessions(fake_agent: None, tmp_path: Path) -> None:
    db = FakeDb(tmp_path / "agent.db")
    db.add("s-a", "hello")
    db.add("s-b", "hello")
    assert discovery.session_ids(FakeDatabaseAdapter(), db.path) == {"s-a", "s-b"}
    assert discovery.session_ids(FakeDatabaseAdapter(), tmp_path / "none.db") == set()


async def test_a_database_that_cannot_be_read_at_start_keeps_its_rows(
    fake_agent: None, cocomem_home: Paths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = FakeDb(tmp_path / "agent.db")
    db.add("s-a", "look at alphaword", "done")
    db.add("s-b", "look at betaword", "done")
    settings = _settings(db.path)
    async with Runner(cocomem_home, settings) as r:
        assert r.q("select count(*) from sessions")[0][0] == 2

    # The next start finds the database locked: listing it fails for a while.
    failures = {"left": 5}
    real_list = FakeDatabaseAdapter.list_sessions

    def flaky_list(self: FakeDatabaseAdapter, path: Path) -> dict[str, str]:
        if failures["left"] > 0:
            failures["left"] -= 1
            raise sqlite3.OperationalError("database is locked")
        return real_list(self, path)

    monkeypatch.setattr(FakeDatabaseAdapter, "list_sessions", flaky_list)
    db.remove("s-b")
    db.add("s-a", "now gammaword")
    async with Runner(cocomem_home, settings) as r:
        # Ready at once, with the rows of the last run, not with an empty source.
        assert r.q("select count(*) from sessions")[0][0] in (1, 2)
        assert r.q("select count(*) from events where session_id = 's-a'")[0][0] >= 2
        # Once the database can be read, the full pass catches up with what changed.
        await r.until("select count(*) from events_fts where events_fts match 'gammaword'", 1)
        await r.until("select count(*) from sessions", 1)
    assert failures["left"] == 0
