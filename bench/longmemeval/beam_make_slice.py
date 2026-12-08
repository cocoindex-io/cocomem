"""Draw the BEAM slice and pilot (specs/beam_plan.md, section 9).

    python -I bench/longmemeval/beam_make_slice.py

- 1M: 10 conversations, drawn from the 31 whose message ids are in order (conversations
  5, 26, 33 and 34 restart their ids, so their evidence cannot be located).
- 10M: all 10 conversations.
- From each conversation, one question per ability, drawn from its two: 10 questions.
- Pilot: the first conversation drawn at each size, all 10 of its slice questions.
- Look-back set (specs/lookback_plan.md): for each conversation, the instruction and
  preference questions the slice did not draw, 20 in all at each size. 10M's is where the
  look-back wording was measured; 1M's is held out from that tuning. No random draw, so the
  slice itself is unchanged.

Writes slice-beam.json, which is committed before any run.
"""

from __future__ import annotations

import json
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from common import BENCH_DIR, HERE, write_json  # noqa: E402

SEED = 20261209
ID_RESTARTS = {"b1m-05", "b1m-26", "b1m-33", "b1m-34"}
CONVERSATIONS_1M = 10
LOOKBACK_ABILITIES = ("instruction_following", "preference_following")


def items(split: str) -> dict[str, list[dict[str, object]]]:
    """history id -> its questions."""
    out: dict[str, list[dict[str, object]]] = {}
    for path in sorted((BENCH_DIR / "data" / f"items-{split}").glob("*.json")):
        item = json.loads(path.read_text(encoding="utf-8"))
        out.setdefault(str(item["history_id"]), []).append(item)
    return out


def draw(split: str, histories: list[str], rng: random.Random) -> dict[str, object]:
    by_history = items(split)
    questions: list[str] = []
    for hid in histories:
        by_ability: dict[str, list[str]] = {}
        for item in by_history[hid]:
            by_ability.setdefault(str(item["question_type"]), []).append(str(item["question_id"]))
        for ability in sorted(by_ability):
            questions.append(rng.choice(sorted(by_ability[ability])))
    pilot = [q for q in questions if q.startswith(histories[0] + "-")]
    return {"histories": histories, "questions": questions, "pilot": pilot}


def lookback(split: str, s: dict[str, object]) -> list[str]:
    """The instruction and preference questions of the drawn conversations that the slice left out."""
    drawn = {str(q) for q in s["questions"]}  # type: ignore[attr-defined]
    by_history = items(split)
    return sorted(
        str(item["question_id"])
        for hid in s["histories"]  # type: ignore[attr-defined]
        for item in by_history[hid]
        if item["question_type"] in LOOKBACK_ABILITIES and item["question_id"] not in drawn
    )


def main() -> None:
    rng = random.Random(SEED)
    eligible = sorted(set(items("beam-1m")) - ID_RESTARTS)
    histories_1m = rng.sample(eligible, CONVERSATIONS_1M)
    histories_10m = sorted(items("beam-10m"))
    rng.shuffle(histories_10m)
    # 1M is drawn before 10M, as when the slice was first made: the order fixes the draw.
    s1 = draw("beam-1m", histories_1m, rng)
    s10 = draw("beam-10m", histories_10m, rng)
    for split, s in (("beam-1m", s1), ("beam-10m", s10)):
        s["lookback"] = lookback(split, s)
    slice_ = {
        "seed": SEED,
        "dataset": "Mohammadta/BEAM 3205395e (1M), Mohammadta/BEAM-10M 9b209619 (10M)",
        "beam-1m": s1,
        "beam-10m": s10,
    }
    write_json(HERE / "slice-beam.json", slice_)
    for split in ("beam-1m", "beam-10m"):
        s = slice_[split]
        assert isinstance(s, dict)
        print(
            f"{split}: {len(s['questions'])} questions on {s['histories']}; pilot {len(s['pilot'])}"
        )


if __name__ == "__main__":
    main()
