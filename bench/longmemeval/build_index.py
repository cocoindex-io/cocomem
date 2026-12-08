"""Build each question's cocomem index, in the same sandbox layout the agent will see.

    python -I bench/longmemeval/build_index.py [--pilot | --ids a,b,c] [--layout work|home]

One index per question and history layout (``common.LAYOUTS``):
``work/<question_id>/cocomem`` for history at ``/work/history``, and
``work/<question_id>/cocomem-home`` for history where Claude Code keeps its own sessions.
Each has one source, the layout's ``projects`` folder, and is built inside the sandbox so
that every path in it is the path the agent sees. The daemon is stopped after the first
scan; agents then read the index with ``COCOMEM_NO_DAEMON=1``, so it cannot change during
a run.

The check compares the index with the conversion report: one session per history
session, one ``prompt`` or ``answer`` event per non-blank turn, and no other events.
Results: ``work/<question_id>/<index name>.json``.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from common import (  # noqa: E402
    FAMILY,
    LAYOUTS,
    WORK_DIR,
    Layout,
    history_id,
    items_by_id,
    load_slice,
    read_json,
    write_json,
)
from sandbox import Sandbox  # noqa: E402

COUNT_SQL = (
    "SELECT kind, count(*) AS n, sum(truncated) AS cut, "
    "sum(text LIKE '%[redacted]%') AS redacted FROM events GROUP BY kind"
)
SESSIONS_SQL = "SELECT count(*) AS n FROM sessions"


def write_settings(index_dir: Path, layout: Layout) -> None:
    from cocomem.paths import Paths
    from cocomem.settings import Settings, Source, save_settings

    save_settings(
        Paths(home=index_dir),
        Settings(sources=[Source(name="history", agent="claude-code", root=layout.source_root)]),
    )


def sandbox(qdir: Path, scratch: Path, layout: Layout, *, daemon: bool) -> Sandbox:
    return Sandbox(
        home=scratch / "home",
        cwd=scratch / "cwd",
        history=qdir / layout.host_subpath,
        history_at=layout.mount_at,
        history_files=layout.bind_files,
        cocomem_dir=qdir / layout.index_name,
        cocomem_daemon=daemon,
    )


def run(sb: Sandbox, argv: list[str], timeout: float = 600) -> subprocess.CompletedProcess[str]:
    return subprocess.run(sb.command(argv), capture_output=True, text=True, timeout=timeout)


def query(sb: Sandbox, sql: str) -> list[dict[str, Any]]:
    r = run(sb, ["cocomem", "query", "--json", sql])
    if r.returncode != 0:
        raise RuntimeError(f"cocomem query failed: {r.stderr.strip()}")
    data = json.loads(r.stdout)
    if data.get("truncated"):
        raise RuntimeError(f"cocomem query cut its result: {sql}")
    return [dict(zip(data["columns"], row, strict=True)) for row in data["rows"]]


def building_marker(qid: str, layout: Layout) -> Path:
    """Present while an index is being built: runs must not use it then."""
    return WORK_DIR / qid / f"{layout.index_name}.building"


def build(qid: str, layout: Layout) -> dict[str, Any]:
    marker = building_marker(qid, layout)
    marker.touch()
    try:
        return _build(qid, layout)
    finally:
        marker.unlink()


def _build(qid: str, layout: Layout) -> dict[str, Any]:
    qdir = WORK_DIR / qid
    conversion = read_json(qdir / "conversion.json")
    index_dir = qdir / layout.index_name
    if index_dir.exists():
        shutil.rmtree(index_dir)
    index_dir.mkdir(mode=0o700)
    write_settings(index_dir, layout)

    problems: list[str] = []
    with tempfile.TemporaryDirectory(prefix=f"idx-{qid}-") as tmp:
        scratch = Path(tmp)
        r = run(
            sandbox(qdir, scratch, layout, daemon=True),
            ["sh", "-c", "cocomem reindex && cocomem daemon stop"],
        )
        if r.returncode != 0:
            return {
                "question_id": qid,
                "ok": False,
                "problems": [f"build failed: {r.stdout}{r.stderr}"],
            }
        reader = sandbox(qdir, scratch, layout, daemon=False)
        kinds = {row["kind"]: row for row in query(reader, COUNT_SQL)}
        n_sessions = query(reader, SESSIONS_SQL)[0]["n"]

    if n_sessions != conversion["sessions"]:
        problems.append(f"{n_sessions} sessions in the index, {conversion['sessions']} written")
    n_events = sum(int(row["n"]) for row in kinds.values())
    n_text = sum(int(kinds[k]["n"]) for k in ("prompt", "answer") if k in kinds)
    if n_text != conversion["events"] or n_events != n_text:
        problems.append(f"index has {kinds}; conversion has {conversion['events']} events")
    cut = sum(int(row["cut"] or 0) for row in kinds.values())
    if cut != len(conversion["capped_by_cocomem"]):
        problems.append(f"{cut} events cut, {len(conversion['capped_by_cocomem'])} expected")
    redacted = sum(int(row["redacted"] or 0) for row in kinds.values())
    return {
        "question_id": qid,
        "source_root": layout.source_root,
        "sessions": n_sessions,
        "events_by_kind": {k: int(v["n"]) for k, v in kinds.items()},
        "events_cut": cut,
        "events_redacted": redacted,
        "problems": problems,
        "ok": not problems,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--pilot", action="store_true")
    parser.add_argument("--ids")
    parser.add_argument("--layout", choices=sorted(LAYOUTS), default="work")
    parser.add_argument("--jobs", type=int, default=1, help="Indexes to build at once.")
    args = parser.parse_args()
    layout = LAYOUTS[args.layout]
    s = load_slice()
    ids = args.ids.split(",") if args.ids else (s["pilot"] if args.pilot else s["questions"])
    if FAMILY == "beam":
        # Questions of one conversation share its history, so its index is built once.
        ids = sorted({history_id(item) for item in items_by_id(ids).values()})
    failed = 0
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        reports = pool.map(lambda q: build(q, layout), ids)
        for qid, report in zip(ids, reports, strict=True):
            failed += show(qid, report, layout, args.layout)
    print(f"{len(ids) - failed} of {len(ids)} indexes pass the check")
    if failed:
        raise SystemExit(1)


def show(qid: str, report: dict[str, Any], layout: Layout, layout_name: str) -> bool:
    """Save and print one index's check. True when it failed."""
    write_json(WORK_DIR / qid / f"{layout.index_name}.json", report)
    print(
        f"{qid} [{layout_name}]: {'ok' if report['ok'] else 'FAILED'}: "
        f"{report.get('events_by_kind')}"
        + (f", {report['events_redacted']} redacted" if report.get("events_redacted") else "")
    )
    for problem in report["problems"]:
        print(f"    {problem[:500]}")
    sys.stdout.flush()
    return not report["ok"]


if __name__ == "__main__":
    main()
