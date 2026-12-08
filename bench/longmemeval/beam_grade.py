"""Grade BEAM answers: one judge call per rubric item, and an event-ordering score.

    COCOMEM_BENCH_SPLIT=beam-1m python -I bench/longmemeval/beam_grade.py --run beam-1m-pilot

The judge prompt is BEAM's own ``unified_llm_judge_base_prompt`` (``prompts/beam/judge.txt``,
copied verbatim from github.com/mohammadtavakoli78/BEAM at ``b2da22e``, MIT; see
``prompts/beam/judge.LICENSE``), filled as the official code fills it: the rubric item
and the response, not the question. The judge answers ``{"score": 1.0 | 0.5 | 0.0,
"reason": ...}``; a reply that does not parse is retried once, then left ungraded.

Scores per question (specs/beam_plan.md, section 8):

- ``rubric_score``: the mean over the rubric items, for every ability (the article's way).
- ``official_score``: the same, except for event ordering, which BEAM's own report scores
  by ``tau_norm``. Officially that needs one yes/no equivalence call per pair of response
  line and rubric item; here one call aligns all lines at once, with the same rule (each
  line takes the first rubric item it matches that no earlier line took). Then Kendall's
  tau-b and ``tau_norm`` are computed as in the official ``event_ordering_score``.
- ``passed``: ``rubric_score`` of at least 0.5, the article's rule.

The judge runs through Claude Code on the subscription, as grade.py does, so no score here
is comparable with published BEAM numbers.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from common import FAMILY, PROMPTS_DIR, RUNS_DIR, items_by_id, read_json, write_json  # noqa: E402
from grade import call_judge  # noqa: E402
from sandbox import oauth_token  # noqa: E402

JUDGE_PROMPT_SHA256 = "593373c642a288a7b590577d8a8fc92c3f9a2b70e2f64ad6e59a040a6c56b7f5"
SCORES = (0.0, 0.5, 1.0)

ALIGN_PROMPT = """You are a binary classifier, applied to many pairs at once.

Below are REFERENCE EVENTS, numbered, and the lines of a RESPONSE, numbered. For each
response line, decide which reference event describes the SAME event or fact, if any.
Go through the response lines in order. A line may take a reference event only if no
earlier line took it. If a line matches no free reference event, give 0.

REFERENCE EVENTS:
{reference}

RESPONSE LINES:
{lines}

Return only a JSON object mapping each response line number to a reference event number
or 0, for example {{"1": 3, "2": 0}}. No other text."""


def judge_prompt() -> str:
    text = (PROMPTS_DIR / "judge.txt").read_text(encoding="utf-8")
    if hashlib.sha256(text.encode("utf-8")).hexdigest() != JUDGE_PROMPT_SHA256:
        raise SystemExit("prompts/beam/judge.txt is not BEAM's judge prompt as copied")
    return text


def parse_json(text: str) -> Any:
    """The first JSON object in a reply, with or without a code fence."""
    match = re.search(r"\{.*\}", text, re.S)
    if not match:
        raise ValueError("no JSON object")
    return json.loads(match.group(0))


def ask(prompt: str, args: argparse.Namespace, token: str) -> tuple[Any, float]:
    """The judge's parsed reply, trying twice; and the cost of the calls."""
    cost = 0.0
    last = ""
    for _ in range(2):
        out = call_judge(prompt, args, token)
        cost += float(out.get("total_cost_usd") or 0)
        last = str(out.get("result") or out.get("error") or "")
        if out.get("is_error") or "error" in out:
            continue
        try:
            return parse_json(last), cost
        except ValueError:
            continue
    raise ValueError(f"no usable reply: {last[:200]}")


def item_score(
    template: str, item: str, response: str, args: argparse.Namespace, token: str
) -> dict[str, Any]:
    prompt = template.replace("<rubric_item>", item).replace("<llm_response>", response)
    try:
        reply, cost = ask(prompt, args, token)
        score = float(reply["score"])
        if score not in SCORES:
            raise ValueError(f"score {score}")
        return {"item": item, "score": score, "reason": str(reply.get("reason", "")), "cost": cost}
    except (ValueError, KeyError, TypeError) as e:
        return {"item": item, "score": None, "reason": f"ungraded: {e}", "cost": 0.0}


def tau_b(x: list[int], y: list[int]) -> float:
    """Kendall's tau-b, as ``scipy.stats.kendalltau(x, y, variant="b")``; nan if undefined."""
    concordant = discordant = tied_x = tied_y = 0
    for i in range(len(x)):
        for j in range(i + 1, len(x)):
            dx, dy = x[i] - x[j], y[i] - y[j]
            if dx == 0 and dy == 0:
                continue
            if dx == 0:
                tied_x += 1
            elif dy == 0:
                tied_y += 1
            elif (dx > 0) == (dy > 0):
                concordant += 1
            else:
                discordant += 1
    denominator = math.sqrt((concordant + discordant + tied_x) * (concordant + discordant + tied_y))
    return (concordant - discordant) / denominator if denominator else math.nan


def event_ordering(
    rubric: list[str], response: str, args: argparse.Namespace, token: str
) -> dict[str, Any]:
    """Official ``event_ordering_score``, with the alignment done in one judge call."""
    system = response.split("\n")
    numbered = [(i, line) for i, line in enumerate(system) if line.strip()]
    prompt = ALIGN_PROMPT.format(
        reference="\n".join(f"{k + 1}. {r}" for k, r in enumerate(rubric)),
        lines="\n".join(f"{n + 1}. {line}" for n, (_, line) in enumerate(numbered)),
    )
    try:
        reply, cost = ask(prompt, args, token)
    except ValueError as e:
        return {"tau_norm": None, "reason": f"ungraded: {e}", "cost": 0.0}
    canon = list(system)
    used: set[int] = set()
    for n, (i, _) in enumerate(numbered):
        try:
            k = int(reply.get(str(n + 1), 0)) - 1
        except (TypeError, ValueError):
            k = -1
        if 0 <= k < len(rubric) and k not in used:
            canon[i] = rubric[k]
            used.add(k)
    union = list(dict.fromkeys(rubric + canon))
    tie_rank = len(union) + 1

    def to_rank(seq: list[str]) -> list[int]:
        ranks = {item: i + 1 for i, item in enumerate(seq)}
        return [ranks.get(u, tie_rank) for u in union]

    tau = tau_b(to_rank(rubric), to_rank(canon))
    return {
        "tau_b": None if math.isnan(tau) else tau,
        # The official code keeps nan here; a question with no defined tau scores 0.
        "tau_norm": 0.0 if math.isnan(tau) else (tau + 1) / 2,
        "matched": len(used),
        "lines": len(numbered),
        "cost": cost,
    }


def grade(
    record: dict[str, Any], item: dict[str, Any], args: argparse.Namespace, token: str
) -> dict[str, Any]:
    out: dict[str, Any] = {"judge_model": args.judge_model, "judge_effort": args.judge_effort}
    if record["status"] != "done" or not record.get("hypothesis"):
        return out | {
            "rubric_score": 0.0,
            "official_score": 0.0,
            "passed": False,
            "reason": f"run {record['status']}",
        }
    template = judge_prompt()
    items = [item_score(template, r, record["hypothesis"], args, token) for r in item["rubric"]]
    scores = [i["score"] for i in items]
    rubric_score = None if None in scores else sum(scores) / len(scores)
    out |= {"items": items, "rubric_score": rubric_score}
    official = rubric_score
    if item["question_type"] == "event_ordering":
        eo = event_ordering(item["rubric"], record["hypothesis"], args, token)
        out["event_ordering"] = eo
        official = eo["tau_norm"]
    out["official_score"] = official
    out["passed"] = None if rubric_score is None else rubric_score >= 0.5
    out["judge_cost_usd"] = sum(i["cost"] for i in items) + out.get("event_ordering", {}).get(
        "cost", 0
    )
    return out


def main() -> None:
    if FAMILY != "beam":
        raise SystemExit("set COCOMEM_BENCH_SPLIT to beam-1m or beam-10m")
    parser = argparse.ArgumentParser()
    parser.add_argument("--run", required=True)
    parser.add_argument("--judge-model", default="claude-opus-5-5")
    parser.add_argument("--judge-effort", default="medium")
    parser.add_argument("--concurrency", type=int, default=6)
    parser.add_argument("--regrade", action="store_true")
    args = parser.parse_args()
    judge_prompt()  # fail early if the prompt file changed

    results = sorted((RUNS_DIR / args.run).glob("*/*/result.json"))
    records = [read_json(p) for p in results]
    items = items_by_id(sorted({r["question_id"] for r in records}))
    token = oauth_token()

    def needs(path: Path) -> bool:
        g = path.parent / "grade.json"
        return args.regrade or not g.exists() or read_json(g).get("rubric_score") is None

    todo = [(p, r) for p, r in zip(results, records, strict=True) if needs(p)]
    print(f"{len(todo)} answers to grade", flush=True)

    def one(path: Path, record: dict[str, Any]) -> None:
        g = grade(record, items[record["question_id"]], args, token)
        write_json(path.parent / "grade.json", g)
        print(
            f"{record['arm']} {record['question_id']}: rubric {g['rubric_score']}, "
            f"official {g['official_score']}",
            flush=True,
        )

    with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        for f in [pool.submit(one, p, r) for p, r in todo]:
            f.result()
    ungraded = [
        p for p in results if read_json(p.parent / "grade.json").get("rubric_score") is None
    ]
    if ungraded:
        raise SystemExit(f"{len(ungraded)} answers are not fully graded; run again to retry them")


if __name__ == "__main__":
    main()
