"""Draw the slice: 10 questions per question type, with a fixed seed, and the pilot.

Run once; the result, slice.json, is committed before any model run.

    python -I bench/longmemeval/make_slice.py
"""

from __future__ import annotations

import hashlib
import random
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from common import (  # noqa: E402
    DATASET,
    DATASET_SHA256,
    SLICE_FILE,
    SPLIT,
    load_dataset,
    write_json,
)

SEED = 20261208
PER_TYPE = 10


def main() -> None:
    if SPLIT != "s":
        raise SystemExit("The slice is drawn on S; other splits use the same question ids.")
    digest = hashlib.sha256(DATASET.read_bytes()).hexdigest()
    if digest != DATASET_SHA256:
        raise SystemExit(f"{DATASET} is not the expected file (sha256 {digest})")
    by_type: dict[str, list[str]] = defaultdict(list)
    for item in load_dataset():
        by_type[item["question_type"]].append(item["question_id"])

    rng = random.Random(SEED)
    questions: list[str] = []
    pilot: list[str] = []
    for qtype in sorted(by_type):
        drawn = rng.sample(sorted(by_type[qtype]), PER_TYPE)
        questions += drawn
        pilot.append(drawn[0])

    write_json(
        SLICE_FILE,
        {
            "dataset": "xiaowu0162/longmemeval-cleaned longmemeval_s_cleaned.json",
            "dataset_sha256": DATASET_SHA256,
            "seed": SEED,
            "per_type": PER_TYPE,
            "pilot": pilot,
            "questions": questions,
        },
    )
    n_abs = sum(q.endswith("_abs") for q in questions)
    print(f"{len(questions)} questions ({n_abs} abstention), pilot {len(pilot)}: {SLICE_FILE}")


if __name__ == "__main__":
    main()
