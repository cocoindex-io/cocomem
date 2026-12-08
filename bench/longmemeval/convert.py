"""Write each question's history as Claude Code session files, then check them.

    python -I bench/longmemeval/convert.py [--pilot | --ids a,b,c]

For each question, ``$COCOMEM_BENCH_DIR/work/<question_id>/history/projects/-work/`` gets
one ``<uuid>.jsonl`` per history session. The agent sees that folder as
``/work/history/projects``; the sessions' ``cwd`` is ``/work``, the agent's own.

Only role, text and time go into the files. The dataset's session ids (which name the
sessions that hold the answer) and its per-turn ``has_answer`` flags do not.

The check parses every written file with cocomem's own Claude Code adapter (run this
script with the benchmark's Python, which has cocomem installed) and compares each event
with the dataset turn it came from. Results: ``work/<question_id>/conversion.json``.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import uuid
from pathlib import Path, PurePath
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from common import (  # noqa: E402
    CWD_SLUG,
    HISTORY_REL,
    SANDBOX_CWD,
    WORK_DIR,
    iso,
    items_by_id,
    load_slice,
    parse_lme_date,
    session_uuid,
    turn_time,
    write_json,
)

# Dataset fields that must never reach a session file.
FORBIDDEN_FIELDS = ("has_answer", "answer_session_ids", "haystack_session_ids", "question_id")
COCOMEM_TEXT_CAP = 16_000  # normalize.TEXT_CAP for prompts and answers


def session_records(item: dict[str, Any], index: int) -> tuple[str, list[dict[str, Any]]]:
    sid = session_uuid(item["question_id"], index, item["haystack_session_ids"][index])
    start = parse_lme_date(item["haystack_dates"][index])
    records: list[dict[str, Any]] = []
    parent: str | None = None
    for t, turn in enumerate(item["haystack_sessions"][index]):
        rid = str(uuid.uuid5(uuid.UUID(sid), str(t)))
        common = {
            "parentUuid": parent,
            "isSidechain": False,
            "userType": "external",
            "cwd": SANDBOX_CWD,
            "sessionId": sid,
            "uuid": rid,
            "timestamp": iso(turn_time(start, t)),
        }
        if turn["role"] == "user":
            record = {
                "type": "user",
                **common,
                "origin": {"kind": "human"},
                "message": {"role": "user", "content": turn["content"]},
            }
        elif turn["role"] == "assistant":
            record = {
                "type": "assistant",
                **common,
                "message": {
                    "role": "assistant",
                    "model": "<synthetic>",
                    "content": [{"type": "text", "text": turn["content"]}],
                },
            }
        else:
            raise SystemExit(f"{item['question_id']}: unknown role {turn['role']!r}")
        records.append(record)
        parent = rid
    return sid, records


def convert(item: dict[str, Any]) -> Path:
    qdir = WORK_DIR / item["question_id"]
    history = qdir / "history"
    if history.exists():
        shutil.rmtree(history)
    folder: Path = qdir / HISTORY_REL / CWD_SLUG
    folder.mkdir(parents=True)
    for index in range(len(item["haystack_sessions"])):
        sid, records = session_records(item, index)
        lines = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records)
        (folder / f"{sid}.jsonl").write_text(lines, encoding="utf-8")
    return folder


def check(item: dict[str, Any], folder: Path) -> dict[str, Any]:
    from cocomem.adapters.claude_code import ClaudeCodeAdapter

    adapter = ClaudeCodeAdapter()
    qid = item["question_id"]
    problems: list[str] = []
    n_turns = n_blank = n_events = 0
    capped: list[dict[str, Any]] = []
    starts_with_mark = 0
    evidence_sids = set(item.get("answer_session_ids") or [])

    files = sorted(p.name for p in folder.iterdir())
    if len(files) != len(item["haystack_sessions"]):
        problems.append(f"{len(files)} files for {len(item['haystack_sessions'])} sessions")

    for index, turns in enumerate(item["haystack_sessions"]):
        original_sid = item["haystack_session_ids"][index]
        sid = session_uuid(qid, index, original_sid)
        path = folder / f"{sid}.jsonl"
        data = path.read_bytes()
        text = data.decode("utf-8")
        for field in FORBIDDEN_FIELDS:
            if f'"{field}"' in text:
                problems.append(f"{path.name}: field {field} in the file")
        if original_sid in text and original_sid not in "".join(t["content"] for t in turns):
            problems.append(f"{path.name}: the dataset's session id is in the file")

        raw = adapter.parse(PurePath(CWD_SLUG, path.name), data)
        if raw.session_id != sid or raw.cwd != SANDBOX_CWD:
            problems.append(f"{path.name}: session id {raw.session_id}, cwd {raw.cwd}")
        if raw.n_bad_lines or raw.n_unknown_records:
            problems.append(
                f"{path.name}: {raw.n_bad_lines} bad lines, {raw.n_unknown_records} unknown"
            )
        by_seq = {r.seq: r for r in raw.records}
        for t, turn in enumerate(turns):
            n_turns += 1
            content = turn["content"]
            if content.lstrip()[:1] in ("<", "["):
                starts_with_mark += 1
            record = by_seq.get(t)
            if not content.strip():
                n_blank += 1
                if record is not None:
                    problems.append(f"{path.name}:{t}: a blank turn gave an event")
                continue
            want = "prompt" if turn["role"] == "user" else "answer"
            if record is None:
                problems.append(f"{path.name}:{t}: no event")
                continue
            got = [(b.kind, b.text) for b in record.blocks]
            n_events += len(got)
            if got != [(want, content)]:
                kinds = [k for k, _ in got]
                problems.append(f"{path.name}:{t}: expected one {want}, got {kinds}")
            if len(content) > COCOMEM_TEXT_CAP:
                capped.append(
                    {
                        "file": path.name,
                        "seq": t,
                        "chars": len(content),
                        "evidence_session": original_sid in evidence_sids,
                    }
                )

    return {
        "question_id": qid,
        "sessions": len(item["haystack_sessions"]),
        "turns": n_turns,
        "blank_turns": n_blank,
        "events": n_events,
        "turns_starting_with_<_or_[": starts_with_mark,
        "capped_by_cocomem": capped,
        "problems": problems,
        "ok": not problems,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--pilot", action="store_true", help="Only the pilot questions.")
    parser.add_argument("--ids", help="Question ids, comma-separated.")
    parser.add_argument(
        "--check-only", action="store_true", help="Check the files already written; write nothing."
    )
    args = parser.parse_args()
    if args.ids:
        ids = [i for i in args.ids.split(",") if i]
    else:
        s = load_slice()
        ids = s["pilot"] if args.pilot else s["questions"]

    items = items_by_id(ids)
    failed = 0
    for qid in ids:
        item = items[qid]
        if args.check_only:
            folder = WORK_DIR / qid / HISTORY_REL / CWD_SLUG
            report = check(item, folder)
        else:
            folder = convert(item)
            report = check(item, folder)
            write_json(WORK_DIR / qid / "conversion.json", report)
        mark = "ok" if report["ok"] else "FAILED"
        extra = (
            f", {len(report['capped_by_cocomem'])} turns over cocomem's cap"
            if report["capped_by_cocomem"]
            else ""
        )
        print(f"{qid}: {mark}: {report['sessions']} sessions, {report['events']} events{extra}")
        for problem in report["problems"][:5]:
            print(f"    {problem}")
        failed += not report["ok"]
    print(f"{len(ids) - failed} of {len(ids)} questions pass the conversion check")
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
