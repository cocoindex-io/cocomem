"""Extract BEAM's questions and conversations from the parquet files, once.

    ~/cocomem-bench/venv-data/bin/python -I bench/longmemeval/beam_extract.py

Needs pyarrow, so it runs with its own Python (``venv-data``); the benchmark's cocomem
environment stays as it is. Reads ``data/beam/1M.parquet`` and the two 10M shards from
Hugging Face ``Mohammadta/BEAM`` and ``Mohammadta/BEAM-10M`` (CC BY-SA 4.0), checks their
sha256, and writes for each size (``beam-1m``, ``beam-10m``):

- ``data/items-<split>/<question_id>.json``: one file per question, with its history id,
  ability, question, rubric, reference answer, evidence message ids and the conversation's
  latest date.
- ``data/conversations-<split>/<history_id>.json``: the conversation's messages in order,
  with role, content, dataset id, plan, batch and the batch's date.
- ``data/conversations-<split>/<history_id>.plan.txt``: the conversation plan, which the
  conversion check keeps out of the session files.
- ``data/beam-<split>-extract.json``: id restarts, date inversions and long messages.

Nothing outside ``chat`` reaches a session file; see beam_convert.py.
"""

from __future__ import annotations

import ast
import hashlib
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq

BENCH = Path.home() / "cocomem-bench"
DATA = BENCH / "data"
# Revisions read: Mohammadta/BEAM 3205395e, Mohammadta/BEAM-10M 9b209619 (specs/beam_plan.md).
FILES = {
    "beam-1m": [
        ("beam/1M.parquet", "41b5acbbb55a586b1305514ef9d9fb03365d9b3331b598a1c2dd7603d93ef533"),
    ],
    "beam-10m": [
        (
            "beam/10M-00000-of-00002.parquet",
            "31d96fd47ec56221d202e68792f26c00e49467dd4b36ee105c36ebd19ef78ad5",
        ),
        (
            "beam/10M-00001-of-00002.parquet",
            "a4f13fe25af51d57405ae41008689c31d1421377f3efde56a024b441deb2ee65",
        ),
    ],
}
PREFIX = {"beam-1m": "b1m", "beam-10m": "b10m"}
# The reference answer is under one of these, depending on the ability.
ANSWER_FIELDS = ("answer", "ideal_answer", "ideal_response", "ideal_summary", "expected_compliance")
TEXT_CAP = 16_000  # cocomem's cap for prompts and answers


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def parse_questions(text: str) -> dict[str, list[dict[str, Any]]]:
    try:
        data: dict[str, list[dict[str, Any]]] = json.loads(text)
    except ValueError:
        data = ast.literal_eval(text)
    return data


def batches_of(chat: list[Any]) -> list[tuple[int, int, list[dict[str, Any]]]]:
    """(plan, batch, messages) in conversation order, for both the 1M and the 10M shape."""
    out: list[tuple[int, int, list[dict[str, Any]]]] = []
    if chat and isinstance(chat[0], dict) and any(str(k).startswith("plan-") for k in chat[0]):
        for p, item in enumerate(chat, start=1):
            batches = next(v for v in item.values() if v is not None)
            for b, batch in enumerate(batches, start=1):
                out.append((p, b, [m for turn in batch["turns"] for m in turn]))
    else:
        for b, batch in enumerate(chat, start=1):
            out.append((1, b, list(batch)))
    return out


def anchor_date(text: str) -> str:
    """``March-15-2024`` as ``2024-03-15``."""
    return datetime.strptime(text, "%B-%d-%Y").replace(tzinfo=UTC).strftime("%Y-%m-%d")


def evidence_ids(q: dict[str, Any]) -> list[int]:
    """The message ids a question's answer rests on. ``source_chat_ids`` may nest lists;
    event ordering lists them as strings under ``conversation_references``."""
    found: list[int] = []

    def walk(value: Any) -> None:
        if isinstance(value, (list, tuple)):
            for v in value:
                walk(v)
        elif isinstance(value, int):
            found.append(value)
        elif isinstance(value, str):
            found.extend(int(x) for x in value.replace(",", " ").split() if x.isdigit())
        elif isinstance(value, dict):
            for v in value.values():
                walk(v)

    walk(q.get("source_chat_ids") or q.get("conversation_references") or [])
    return sorted(set(found))


def extract(split: str) -> dict[str, Any]:
    summary: dict[str, Any] = {"split": split, "conversations": {}}
    items_dir = DATA / f"items-{split}"
    conv_dir = DATA / f"conversations-{split}"
    items_dir.mkdir(exist_ok=True)
    conv_dir.mkdir(exist_ok=True)
    for rel, digest in FILES[split]:
        path = DATA / rel
        if sha256(path) != digest:
            raise SystemExit(f"{path} is not the expected file")
        pf = pq.ParquetFile(path)
        columns = ["conversation_id", "conversation_plan", "chat", "probing_questions"]
        for rg in range(pf.metadata.num_row_groups):
            for row in pf.read_row_group(rg, columns=columns).to_pylist():
                summary["conversations"].update(write_conversation(split, row, items_dir, conv_dir))
    return summary


def write_conversation(
    split: str, row: dict[str, Any], items_dir: Path, conv_dir: Path
) -> dict[str, Any]:
    hid = f"{PREFIX[split]}-{int(row['conversation_id']):02d}"
    messages: list[dict[str, Any]] = []
    dates: list[str] = []
    inversions = 0
    missing = 0
    groups = batches_of(row["chat"])
    anchors = [
        next((m["time_anchor"] for m in msgs if m.get("time_anchor")), None) for *_, msgs in groups
    ]
    for (plan, batch, msgs), anchor in zip(groups, anchors, strict=True):
        if anchor is None:
            # A batch with no date takes the previous batch's, or for the first, the next one's.
            missing += 1
            anchor = next(a for a in anchors if a) if not dates else None
        date = anchor_date(anchor) if anchor else dates[-1]
        if dates and date < dates[-1]:
            inversions += 1
        dates.append(date)
        for m in msgs:
            messages.append(
                {
                    "position": len(messages),
                    "id": int(m["id"]),
                    "role": m["role"],
                    "content": m["content"],
                    "plan": plan,
                    "batch": batch,
                    "date": date,
                }
            )
    ids = [m["id"] for m in messages]
    restarts = sum(1 for a, b in zip(ids, ids[1:], strict=False) if b < a)
    conversation_date = max(dates)
    (conv_dir / f"{hid}.json").write_text(
        json.dumps(messages, ensure_ascii=False), encoding="utf-8"
    )
    (conv_dir / f"{hid}.plan.txt").write_text(str(row["conversation_plan"] or ""), encoding="utf-8")

    for ability, qs in sorted(parse_questions(row["probing_questions"]).items()):
        for k, q in enumerate(qs, start=1):
            reference = next((q[f] for f in ANSWER_FIELDS if q.get(f)), None)
            item = {
                "question_id": f"{hid}-{ability}-{k}",
                "history_id": hid,
                "question_type": ability,
                "question": q["question"],
                "rubric": list(q.get("rubric") or []),
                "reference": reference,
                "difficulty": q.get("difficulty"),
                "evidence_ids": evidence_ids(q),
                "conversation_date": conversation_date,
            }
            (items_dir / f"{item['question_id']}.json").write_text(
                json.dumps(item, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
            )
    over_cap = sum(len(m["content"]) > TEXT_CAP for m in messages)
    print(
        f"{hid}: {len(messages)} messages, {len(dates)} batches, latest {conversation_date}, "
        f"{restarts} id restarts, {inversions} date inversions, {missing} batches without a date, "
        f"{over_cap} over the cap",
        flush=True,
    )
    return {
        hid: {
            "messages": len(messages),
            "batches": len(dates),
            "conversation_date": conversation_date,
            "id_restarts": restarts,
            "date_inversions": inversions,
            "batches_without_date": missing,
            "over_cap": over_cap,
        }
    }


def main() -> None:
    splits = sys.argv[1:] or list(FILES)
    for split in splits:
        summary = extract(split)
        (DATA / f"{split}-extract.json").write_text(json.dumps(summary, indent=2) + "\n")


if __name__ == "__main__":
    main()
