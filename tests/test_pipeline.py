"""The CocoIndex app, run in process against generated session files."""

from __future__ import annotations

import asyncio
import os
import sqlite3
from pathlib import Path

import pytest

import builders
from cocomem import pipeline, schema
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


def _claude_session(root: Path, session_id: str, words: list[str]) -> Path:
    path = root / "-repo" / f"{session_id}.jsonl"
    clock = builders.Clock()
    records = []
    for word in words:
        records.append(
            builders.claude_user(f"please look at {word}", session_id=session_id, ts=clock())
        )
        records.append(
            builders.claude_assistant(f"done with {word}", session_id=session_id, ts=clock())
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


async def test_no_change_run_processes_nothing(cocomem_home: Paths, tmp_path: Path) -> None:
    root = tmp_path / "claude" / "projects"
    _claude_session(root, UUID_A, ["alphaword"])
    settings = _settings(("claude", "claude-code", root))
    async with Runner(cocomem_home, settings) as r:
        before = r.q("select rowid, text from events order by rowid")
    runs: list[str] = []
    original = pipeline.normalize.normalize

    def counting(raw, *args, **kwargs):  # type: ignore[no-untyped-def]
        runs.append(raw.session_id)
        return original(raw, *args, **kwargs)

    pipeline.normalize.normalize = counting  # type: ignore[assignment]
    try:
        async with Runner(cocomem_home, settings) as r:
            assert r.q("select rowid, text from events order by rowid") == before
    finally:
        pipeline.normalize.normalize = original  # type: ignore[assignment]
    assert runs == []


async def test_codex_compression_and_archive_keep_rows(cocomem_home: Paths, tmp_path: Path) -> None:
    home = tmp_path / "codex"
    plain = builders.codex_session_path(home)
    builders.write_jsonl(plain, builders.sample_codex())
    async with Runner(cocomem_home, _settings(("codex", "codex", home))) as r:
        full = r.q("select seq, block, kind, text from events order by seq, block")
        assert full

        async def same(raw_compressed: int, where: str) -> None:
            await r.until("select raw_compressed from sessions", raw_compressed)
            await r.until(f"select count(*) from sessions where raw_path like '%{where}%'", 1)
            assert r.q("select seq, block, kind, text from events order by seq, block") == full
            assert Path(r.q("select raw_path from sessions")[0][0]).exists()

        zst = builders.compress_file(plain)  # both forms exist: the plain one is preferred
        await asyncio.sleep(0.5)
        await same(0, ".jsonl")
        os.remove(plain)  # the file that declared the rows goes; the other form survives
        await same(1, ".jsonl.zst")
        archived = builders.codex_session_path(home, archived=True, compressed=True)
        archived.parent.mkdir(parents=True)
        os.rename(zst, archived)
        await same(1, "archived_sessions")
        assert r.q("select count(*) from sessions")[0][0] == 1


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


async def test_ingest_fingerprint_reruns_every_session(
    cocomem_home: Paths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "claude" / "projects"
    _claude_session(root, UUID_A, ["alphaword"])
    settings = _settings(("claude", "claude-code", root))
    async with Runner(cocomem_home, settings) as r:
        assert r.q("select count(*) from events where text like '%alphaword%'")[0][0] == 2
    original = pipeline.redact.redact
    monkeypatch.setattr(
        pipeline.normalize, "redact", lambda text: original(text).replace("alphaword", "[x]")
    )
    monkeypatch.setattr(pipeline, "ingest_fingerprint", lambda: "another-fingerprint")
    async with Runner(cocomem_home, settings) as r:
        assert r.q("select count(*) from events where text like '%alphaword%'")[0][0] == 0


def test_ingest_fingerprint_covers_the_ingest_modules() -> None:
    fingerprint = pipeline.ingest_fingerprint()
    assert fingerprint == pipeline.ingest_fingerprint()
    assert len(fingerprint) == 64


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
