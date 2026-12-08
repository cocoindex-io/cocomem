"""Write each BEAM conversation of the slice as one Claude Code session file, and check it.

    COCOMEM_BENCH_SPLIT=beam-1m python -I bench/longmemeval/beam_convert.py [--pilot] [--check-only]

For each history: ``work-<split>/<history_id>/history/projects/-work/<uuid>.jsonl``, one
record per message in conversation order (specs/beam_plan.md, section 5). A message's
time is its batch's date at 12:00 UTC plus one second per message in the batch. Only role,
text and time go in: not the dataset's ids, plans, question types or anything outside the
chat.

The check parses the file with cocomem's own adapter: every message must give exactly one
event of the right kind with its text byte for byte, in order; the records may carry only
the keys the converter writes; and no line of the conversation plan may appear in the
file. Results: ``work-<split>/<history_id>/conversion.json``, with the keys build_index.py
reads.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePath
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from common import (  # noqa: E402
    CONVERSATIONS_DIR,
    CWD_SLUG,
    FAMILY,
    HISTORY_REL,
    SANDBOX_CWD,
    SESSION_NAMESPACE,
    WORK_DIR,
    items_by_id,
    load_slice,
    read_json,
    write_json,
)

COCOMEM_TEXT_CAP = 16_000
RECORD_KEYS = {
    "type", "parentUuid", "isSidechain", "userType", "cwd", "sessionId", "uuid",
    "timestamp", "origin", "message",
}  # fmt: skip
PLAN_LINE_MIN = 60  # plan lines shorter than this are too generic to test


def session_id(hid: str) -> str:
    return str(uuid.uuid5(SESSION_NAMESPACE, f"beam/{hid}"))


def records(hid: str, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    sid = session_id(hid)
    out: list[dict[str, Any]] = []
    parent: str | None = None
    batch_key: tuple[int, int] | None = None
    second = 0
    for m in messages:
        key = (m["plan"], m["batch"])
        second = second + 1 if key == batch_key else 0
        batch_key = key
        noon = datetime.strptime(m["date"], "%Y-%m-%d").replace(hour=12, tzinfo=UTC)
        rid = str(uuid.uuid5(uuid.UUID(sid), str(m["position"])))
        common = {
            "parentUuid": parent,
            "isSidechain": False,
            "userType": "external",
            "cwd": SANDBOX_CWD,
            "sessionId": sid,
            "uuid": rid,
            "timestamp": (noon + timedelta(seconds=second)).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
        }
        if m["role"] == "user":
            rec = {
                "type": "user",
                **common,
                "origin": {"kind": "human"},
                "message": {"role": "user", "content": m["content"]},
            }
        elif m["role"] == "assistant":
            rec = {
                "type": "assistant",
                **common,
                "message": {
                    "role": "assistant",
                    "model": "<synthetic>",
                    "content": [{"type": "text", "text": m["content"]}],
                },
            }
        else:
            raise SystemExit(f"{hid}: unknown role {m['role']!r}")
        out.append(rec)
        parent = rid
    return out


def convert(hid: str, messages: list[dict[str, Any]]) -> Path:
    history = WORK_DIR / hid / "history"
    if history.exists():
        shutil.rmtree(history)
    folder = WORK_DIR / hid / HISTORY_REL / CWD_SLUG
    folder.mkdir(parents=True)
    lines = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records(hid, messages))
    (folder / f"{session_id(hid)}.jsonl").write_text(lines, encoding="utf-8")
    return folder


def check(
    hid: str, messages: list[dict[str, Any]], folder: Path, evidence: set[int]
) -> dict[str, Any]:
    from cocomem.adapters.claude_code import ClaudeCodeAdapter

    problems: list[str] = []
    files = sorted(folder.iterdir())
    if [f.name for f in files] != [f"{session_id(hid)}.jsonl"]:
        problems.append(f"files: {[f.name for f in files]}")
    path = folder / f"{session_id(hid)}.jsonl"
    data = path.read_bytes()
    text = data.decode("utf-8")
    for n, line in enumerate(text.splitlines()):
        extra = set(json.loads(line)) - RECORD_KEYS
        if extra:
            problems.append(f"record {n}: unexpected keys {sorted(extra)}")
            break
    plan = (CONVERSATIONS_DIR / f"{hid}.plan.txt").read_text(encoding="utf-8")
    plan_lines = {ln.strip() for ln in plan.splitlines() if len(ln.strip()) >= PLAN_LINE_MIN}
    leaked = sorted(ln for ln in plan_lines if ln in text)
    if leaked:
        problems.append(f"{len(leaked)} plan lines in the file, e.g. {leaked[0][:80]!r}")

    raw = ClaudeCodeAdapter().parse(PurePath(CWD_SLUG, path.name), data)
    if raw.n_bad_lines or raw.n_unknown_records:
        problems.append(f"{raw.n_bad_lines} bad lines, {raw.n_unknown_records} unknown records")
    by_seq = {r.seq: r for r in raw.records}
    events = blank = 0
    capped: list[dict[str, Any]] = []
    for m in messages:
        record = by_seq.get(m["position"])
        if not m["content"].strip():
            blank += 1
            if record is not None:
                problems.append(f"message {m['position']}: blank, but gave an event")
            continue
        want = "prompt" if m["role"] == "user" else "answer"
        got = [(b.kind, b.text) for b in record.blocks] if record else []
        events += len(got)
        if got != [(want, m["content"])] and len(problems) < 20:
            problems.append(
                f"message {m['position']}: expected one {want}, got {[k for k, _ in got]}"
            )
        if len(m["content"]) > COCOMEM_TEXT_CAP:
            capped.append(
                {
                    "position": m["position"],
                    "chars": len(m["content"]),
                    "evidence": m["id"] in evidence,
                }
            )
    return {
        "question_id": hid,
        "history_id": hid,
        "sessions": 1,
        "messages": len(messages),
        "blank_messages": blank,
        "events": events,
        "file_bytes": len(data),
        "capped_by_cocomem": capped,
        "problems": problems,
        "ok": not problems,
    }


def main() -> None:
    if FAMILY != "beam":
        raise SystemExit("set COCOMEM_BENCH_SPLIT to beam-1m or beam-10m")
    parser = argparse.ArgumentParser()
    parser.add_argument("--pilot", action="store_true")
    parser.add_argument("--check-only", action="store_true")
    args = parser.parse_args()
    s = load_slice()
    items = items_by_id(s["pilot"] if args.pilot else s["questions"])
    histories = sorted({str(i["history_id"]) for i in items.values()})
    failed = 0
    for hid in histories:
        messages = read_json(CONVERSATIONS_DIR / f"{hid}.json")
        evidence = {e for i in items.values() if i["history_id"] == hid for e in i["evidence_ids"]}
        folder = WORK_DIR / hid / HISTORY_REL / CWD_SLUG
        if not args.check_only:
            folder = convert(hid, messages)
        report = check(hid, messages, folder, evidence)
        if not args.check_only:
            write_json(WORK_DIR / hid / "conversion.json", report)
        cap = report["capped_by_cocomem"]
        print(
            f"{hid}: {'ok' if report['ok'] else 'FAILED'}: {report['events']} events, "
            f"{report['file_bytes'] / 1e6:.1f} MB, {len(cap)} over the cap "
            f"({sum(c['evidence'] for c in cap)} evidence)",
            flush=True,
        )
        for problem in report["problems"][:5]:
            print(f"    {problem}")
        failed += not report["ok"]
    print(f"{len(histories) - failed} of {len(histories)} conversations pass the conversion check")
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
