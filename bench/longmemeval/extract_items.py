"""Write the slice's questions of the current split to one file each.

    COCOMEM_BENCH_SPLIT=m python -I bench/longmemeval/extract_items.py

Checks the dataset file's sha256, then writes ``data/items-<split>/<question_id>.json``
for every question in slice.json. The other scripts read those files instead of loading
the whole dataset. On a split other than S, it also checks that each question, its type,
its answer and the sessions that hold the answer are the same as in S, so that results
on the two splits pair up question by question. The question's date may differ: each
split dates its questions to fit its own history (M moves 9 of the 60 to another day).
"""

from __future__ import annotations

import hashlib
import json
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from common import (  # noqa: E402
    BENCH_DIR,
    DATASET,
    DATASET_SHA256,
    ITEMS_DIR,
    SPLIT,
    SPLITS,
    load_dataset,
    load_slice,
    write_json,
)

SAME_FIELDS = ("question", "question_type", "answer")


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def main() -> None:
    digest = sha256(DATASET)
    if digest != DATASET_SHA256:
        raise SystemExit(f"{DATASET} is not the expected file (sha256 {digest})")
    ids = load_slice()["questions"]
    wanted = set(ids)
    items = {i["question_id"]: i for i in load_dataset() if i["question_id"] in wanted}
    missing = wanted - items.keys()
    if missing:
        raise SystemExit(f"not in {DATASET.name}: {sorted(missing)}")

    if SPLIT != "s":
        s_file = BENCH_DIR / "data" / SPLITS["s"].file
        with s_file.open(encoding="utf-8") as f:
            s_items = {i["question_id"]: i for i in json.load(f) if i["question_id"] in wanted}
        differ = [
            q
            for q in ids
            if any(items[q][k] != s_items[q][k] for k in SAME_FIELDS)
            or set(items[q]["answer_session_ids"]) != set(s_items[q]["answer_session_ids"])
        ]
        if differ:
            raise SystemExit(f"these questions differ from S: {differ}")
        moved = [
            q for q in ids if items[q]["question_date"][:10] != s_items[q]["question_date"][:10]
        ]
        print(f"{len(moved)} questions are dated to another day than in S: {moved}")

    for q in ids:
        write_json(ITEMS_DIR / f"{q}.json", items[q])
    sessions = [len(items[q]["haystack_sessions"]) for q in ids]
    turns = [sum(len(s) for s in items[q]["haystack_sessions"]) for q in ids]
    print(
        f"{len(ids)} questions written to {ITEMS_DIR}; sessions per question: median "
        f"{statistics.median(sessions)}, max {max(sessions)}; turns: median "
        f"{statistics.median(turns)}, max {max(turns)}"
    )


if __name__ == "__main__":
    main()
