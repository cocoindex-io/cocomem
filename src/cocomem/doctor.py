"""`cocomem doctor`: check the setup and say what is wrong."""

from __future__ import annotations

import os
import sqlite3
import stat
from collections import Counter
from pathlib import Path, PurePath

from cocomem import discovery, schema
from cocomem.adapters import adapter_for, base
from cocomem.adapters.base import Adapter
from cocomem.paths import Paths
from cocomem.settings import SettingsError, load_settings

_FREE_THREADED = (
    "this Python is a free-threaded build; CocoIndex is about 30 times slower on it "
    "(cocoindex issue #2898)"
)


def run_checks(paths: Paths, *, free_threaded: bool) -> tuple[bool, str]:
    """All checks. Returns (no problem found, report text)."""
    lines: list[str] = []
    ok = True

    def good(text: str) -> None:
        lines.append(f"ok       {text}")

    def warn(text: str) -> None:
        lines.append(f"warning  {text}")

    def bad(text: str) -> None:
        nonlocal ok
        ok = False
        lines.append(f"problem  {text}")

    if free_threaded:
        warn(_FREE_THREADED)
    else:
        good("Python is a standard build")

    try:
        settings = load_settings(paths)
    except SettingsError as e:
        bad(str(e))
        return ok, "\n".join(lines)
    good(f"settings: {paths.settings}")

    try:
        mode = stat.S_IMODE(paths.home.stat().st_mode)
        if mode & 0o077:
            bad(f"{paths.home} is open to other users (mode {mode:o}); it should be 700")
        else:
            good(f"{paths.home} is private")
    except OSError as e:
        bad(f"{paths.home}: {e}")

    specs = settings.enabled_specs()
    if not specs:
        bad("no source is enabled; run: cocomem init")
    for spec in specs:
        if not Path(spec.root).is_dir():
            bad(f"source {spec.name}: {spec.root} is not a directory")
            continue
        try:
            adapter = adapter_for(spec.agent)
        except ValueError as e:
            bad(f"source {spec.name}: {e}")
            continue
        n = len({sid for _rel, sid in discovery.iter_session_files(adapter, Path(spec.root))})
        good(f"source {spec.name}: {n:,} sessions in {spec.root}")
        several = discovery.sessions_with_several_files(spec)
        odd = {sid: files for sid, files in several.items() if not _is_known_pair(files)}
        if odd:
            warn(
                f"source {spec.name}: {len(odd)} session ids have more than one file; "
                f"only the preferred file is indexed (for example {next(iter(odd.values()))})"
            )
    duplicates = discovery.duplicate_session_ids(specs)
    if duplicates:
        sid, names = next(iter(duplicates.items()))
        warn(
            f"{len(duplicates)} session ids are in more than one source and are indexed once "
            f"for each (for example {sid[:8]} in {', '.join(names)}); "
            "disable one with: cocomem sources disable <name>"
        )

    _check_daemon(paths, good, warn, bad)
    _check_store(paths, good, warn, bad)
    _check_integrations(specs, good, warn)
    return ok, "\n".join(lines)


def _is_known_pair(files: list[str]) -> bool:
    """Two forms of one session: plain and compressed, or active and archived."""
    stems = {PurePath(f).name.removesuffix(".zst") for f in files}
    return len(stems) == 1


def _check_daemon(paths: Paths, good, warn, bad) -> None:  # type: ignore[no-untyped-def]
    if os.environ.get("COCOMEM_NO_DAEMON") == "1":
        warn("COCOMEM_NO_DAEMON=1: the daemon is not contacted")
        return
    try:
        from cocomem.daemon import client

        status = client.status(paths)
    except Exception as e:  # noqa: BLE001
        bad(f"the daemon is not reachable: {e} (log: {paths.daemon_log})")
        return
    good(f"daemon: {status.phase}")
    for source in status.sources:
        if source.error:
            bad(f"source {source.name}: {source.error}")
    for line in status.errors[-5:]:
        warn(f"failed to index: {line}")


def _check_store(paths: Paths, good, warn, bad) -> None:  # type: ignore[no-untyped-def]
    if not paths.store_db.exists():
        bad("the index does not exist yet")
        return
    try:
        conn = sqlite3.connect(f"file:{paths.store_db}?mode=ro", uri=True)
        try:
            meta = schema.read_meta(conn)
            if meta.get("schema_version") != str(schema.SCHEMA_VERSION):
                warn("the index is being rebuilt")
                return
            existing = {
                row[0]
                for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
            }
            if any(t.name not in existing for t in schema.TABLES):
                warn("the index is being built")
                return
            counts = {
                t.name: conn.execute(f"SELECT count(*) FROM {t.name}").fetchone()[0]
                for t in schema.TABLES
            }
            good("index: " + ", ".join(f"{n:,} {name}" for name, n in counts.items()))
            unknown, bad_lines = conn.execute(
                "SELECT coalesce(sum(n_unknown_records), 0), coalesce(sum(n_bad_lines), 0) "
                "FROM sessions"
            ).fetchone()
            if unknown:
                row = conn.execute(
                    "SELECT raw_path FROM sessions ORDER BY n_unknown_records DESC LIMIT 1"
                ).fetchone()
                warn(
                    f"{unknown:,} records have a type cocomem does not know; the agent's format "
                    f"may have changed. Inspect one with: cocomem doctor --file '{row[0]}'"
                )
            if bad_lines:
                warn(f"{bad_lines:,} lines in session files are not JSON objects")
        finally:
            conn.close()
    except sqlite3.DatabaseError as e:
        bad(f"the index cannot be read: {e}")


def _check_integrations(specs, good, warn) -> None:  # type: ignore[no-untyped-def]
    from cocomem.integrations import claude_code, codex

    for spec in specs:
        if spec.agent == "claude-code":
            profile = Path(spec.root).parent
            if claude_code.is_installed(profile):
                good(f"Claude Code integration installed in {profile}")
            else:
                warn(f"no Claude Code integration in {profile}; run: cocomem install claude-code")
        elif spec.agent == "codex":
            if codex.is_installed(Path(spec.root)):
                good("Codex integration installed")
            else:
                warn("no Codex integration; run: cocomem install codex")


def _relative_to_source(adapter: Adapter, path: Path) -> PurePath | None:
    """The path as the adapter sees it under a source root: the shortest tail it accepts."""
    parts = path.absolute().parts
    for n in range(1, len(parts)):
        rel = PurePath(*parts[-n:])
        if adapter.session_id(rel) is not None:
            return rel
    return None


def inspect_file(path: Path, agent: str) -> str:
    """Parse one session file and show its record types and the rows it would give."""
    from cocomem.identity import resolve_checkout
    from cocomem.model import Checkout
    from cocomem.normalize import normalize
    from cocomem.settings import SourceSpec

    adapter = adapter_for(agent)
    rel = _relative_to_source(adapter, path)
    if rel is None:
        return f"{path} is not a {agent} session file."
    data = path.read_bytes()
    text = adapter.decode(rel, data)
    types: Counter[str] = Counter()
    for line in base.iter_lines(text):
        if line.obj is None:
            types["<blank line>" if line.blank else "<not a JSON object>"] += 1
            continue
        kind = str(line.obj.get("type"))
        payload = line.obj.get("payload")
        if isinstance(payload, dict) and payload.get("type"):
            kind += f" / {payload['type']}"
        types[kind] += 1
    raw = adapter.parse(rel, data)
    try:
        checkout = resolve_checkout(raw.cwd, raw.repo_url)
    except Exception:  # noqa: BLE001
        checkout = Checkout(project_id="unknown", project_name="unknown", checkout_root=raw.cwd)
    src = SourceSpec(name="doctor", agent=agent, root=str(path.parent))
    rows = normalize(raw, checkout, src, str(path), path.name.endswith(".zst"))
    kinds = Counter(e.kind for e in rows.events)
    out = [
        f"{path}",
        f"session {raw.session_id}  project {checkout.project_id}",
        "",
        "record types:",
    ]
    out += [f"  {n:>7,}  {t}" for t, n in types.most_common()]
    out += [
        "",
        f"unknown record types: {raw.n_unknown_records:,}   bad lines: {raw.n_bad_lines:,}",
        "",
        "rows:",
        f"  {len(rows.events):>7,}  events  ("
        + ", ".join(f"{n} {k}" for k, n in kinds.most_common())
        + ")",
        f"  {len(rows.turns):>7,}  turns",
        f"  {len(rows.file_touches):>7,}  file_touches",
        f"  {len(rows.commands):>7,}  commands",
        f"  {len(rows.links):>7,}  links",
    ]
    return "\n".join(out)
