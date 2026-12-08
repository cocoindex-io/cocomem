"""Summarize a graded run as Markdown.

    python -I bench/longmemeval/report.py --run pilot > report.md

Accuracy per arm, overall and by question type, with abstention questions apart; and the
cocomem arm (a2) against the raw-files arm (a1), paired by question: the questions only
one arm got right, with an exact McNemar test, and the ratio of cost, tokens, tool calls
and wall time, as a geometric mean with a bootstrap interval.
"""

from __future__ import annotations

import argparse
import math
import random
import statistics
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from common import RUNS_DIR, read_json  # noqa: E402

METRICS = ("total_cost_usd", "tokens", "tool_calls", "wall_s")


def tokens(r: dict[str, Any]) -> int:
    u = r.get("usage") or {}
    keys = (
        "input_tokens",
        "output_tokens",
        "cache_read_input_tokens",
        "cache_creation_input_tokens",
    )
    return sum(int(u.get(k) or 0) for k in keys)


def load(run_dir: Path) -> dict[str, dict[str, dict[str, Any]]]:
    """arm -> question id -> result, with the grade and token total merged in."""
    out: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
    for path in sorted(run_dir.glob("*/*/result.json")):
        r = read_json(path)
        g = path.parent / "grade.json"
        r["passed"] = read_json(g).get("passed") if g.exists() else None
        r["tokens"] = tokens(r)
        out[r["arm"]][r["question_id"]] = r
    return out


def mcnemar_p(b: int, c: int) -> float:
    """Exact two-sided McNemar p-value for b and c discordant pairs."""
    n = b + c
    if n == 0:
        return 1.0
    k = min(b, c)
    tail: float = sum(math.comb(n, i) for i in range(k + 1)) / 2**n
    return min(1.0, 2 * tail)


def geo_ratio(
    pairs: list[tuple[float, float]], seed: int = 0, n_boot: int = 5000
) -> tuple[float, float, float] | None:
    """Geometric mean of b/a over pairs, with a 95% bootstrap interval."""
    logs = [math.log(b / a) for a, b in pairs if a and b and a > 0 and b > 0]
    if not logs:
        return None
    rng = random.Random(seed)
    boots = sorted(statistics.fmean(rng.choice(logs) for _ in logs) for _ in range(n_boot))
    lo, hi = boots[int(0.025 * n_boot)], boots[int(0.975 * n_boot) - 1]
    return math.exp(statistics.fmean(logs)), math.exp(lo), math.exp(hi)


# Both places the history can be: /work/history and ~/.claude/projects.
RAW_MARKS = ("history", ".claude/projects", "projects/-work")
# Each cocomem arm against the raw-files arm that has the same history and the same setup.
PAIRS = (("a2", "a1", "named in the prompt"), ("b2", "b1", "out of the box"))
ARM_NAMES = {
    "a0": "no history",
    "a1": "raw files, named in the prompt",
    "a2": "cocomem, named in the prompt",
    "b1": "raw files, out of the box",
    "b2": "cocomem installed, out of the box",
}


def touches_history(r: dict[str, Any], run_dir: Path) -> bool:
    """Whether the run read the raw session files, with a file tool or a shell command."""
    from run import parse_stream, tool_label

    facts = parse_stream(run_dir / r["arm"] / r["question_id"] / "stream.jsonl")
    for call in facts["calls"]:
        if tool_label(call) == "Bash:cocomem":
            continue
        if any(mark in str(call.get("input") or {}) for mark in RAW_MARKS):
            return True
    return False


def fmt(x: float | None, digits: int = 2) -> str:
    return "-" if x is None else f"{x:.{digits}f}"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run", required=True)
    args = parser.parse_args()
    run_dir = RUNS_DIR / args.run
    data = load(run_dir)
    arms = sorted(data)
    config = read_json(run_dir / "config.json")
    split = str(config.get("split", "s")).upper()
    lines: list[str] = [f"# LongMemEval V1-{split}: run `{args.run}`", ""]
    lines += ["Arms: " + "; ".join(f"{a} {ARM_NAMES.get(a, a)}" for a in arms) + ".", ""]

    lines += [
        "## Accuracy",
        "",
        "| Arm | Answerable | Abstention | Not finished | Ungraded |",
        "|---|---|---|---|---|",
    ]
    for arm in arms:
        rs = list(data[arm].values())
        ans = [r for r in rs if not r["question_id"].endswith("_abs")]
        abs_ = [r for r in rs if r["question_id"].endswith("_abs")]
        lines.append(
            f"| {arm} | {sum(r['passed'] is True for r in ans)}/{len(ans)} "
            f"| {sum(r['passed'] is True for r in abs_)}/{len(abs_)} "
            f"| {sum(r['status'] != 'done' for r in rs)} | {sum(r['passed'] is None for r in rs)} |"
        )
    types = sorted({r["question_type"] for arm in arms for r in data[arm].values()})
    lines += ["", "By question type (answerable and abstention together):", ""]
    lines += ["| Type | " + " | ".join(arms) + " |", "|---|" + "---|" * len(arms)]
    for t in types:
        cells = []
        for arm in arms:
            rs = [r for r in data[arm].values() if r["question_type"] == t]
            cells.append(f"{sum(r['passed'] is True for r in rs)}/{len(rs)}")
        lines.append(f"| {t} | " + " | ".join(cells) + " |")

    lines += ["", "## Effort per question", "", "Medians, with means in brackets.", ""]
    lines += [
        "| Arm | Cost (USD, estimate) | Tokens | Tool calls | Turns | Wall (s) |",
        "|---|---|---|---|---|---|",
    ]
    for arm in arms:
        rs = [r for r in data[arm].values() if r["status"] == "done"]

        def stat(key: str, digits: int = 0, rs: list[dict[str, Any]] = rs) -> str:
            v = [float(r[key]) for r in rs if r.get(key) is not None]
            if not v:
                return "-"
            return f"{statistics.median(v):,.{digits}f} ({statistics.fmean(v):,.{digits}f})"

        lines.append(
            f"| {arm} | {stat('total_cost_usd', 3)} | {stat('tokens')} | {stat('tool_calls')} "
            f"| {stat('num_turns')} | {stat('wall_s')} |"
        )

    for treat, control, label in PAIRS:
        if treat not in data or control not in data:
            continue
        common = sorted(set(data[control]) & set(data[treat]))
        both = [(data[control][q], data[treat][q]) for q in common]
        b = sum(c_["passed"] is True and t["passed"] is not True for c_, t in both)
        c = sum(t["passed"] is True and c_["passed"] is not True for c_, t in both)
        lines += ["", f"## cocomem ({treat}) against raw files ({control}), {label}, paired", ""]
        lines.append(
            f"- Questions: {len(common)}. Only {control} right: {b}. Only {treat} right: {c}. "
            f"Exact McNemar p = {mcnemar_p(b, c):.3f}."
        )
        done = [(c_, t) for c_, t in both if c_["status"] == "done" and t["status"] == "done"]
        for key in METRICS:
            g = geo_ratio([(float(c_[key] or 0), float(t[key] or 0)) for c_, t in done])
            if g:
                lines.append(
                    f"- {treat}/{control} {key}: {g[0]:.2f} "
                    f"(95% interval {g[1]:.2f} to {g[2]:.2f}), {len(done)} pairs."
                )
        # An arm that gives up is cheap, so effort is also compared where both are right.
        right = [(c_, t) for c_, t in done if c_["passed"] is True and t["passed"] is True]
        if right and len(right) < len(done):
            for key in ("total_cost_usd", "tokens"):
                g = geo_ratio([(float(c_[key] or 0), float(t[key] or 0)) for c_, t in right])
                if g:
                    lines.append(
                        f"- {treat}/{control} {key}, where both are right: {g[0]:.2f} "
                        f"(95% interval {g[1]:.2f} to {g[2]:.2f}), {len(right)} pairs."
                    )
        for arm in (control, treat):
            rs = list(data[arm].values())
            calls = sum(r["tool_calls"] for r in rs)
            coco = sum(r["tool_calls_by_label"].get("Bash:cocomem", 0) for r in rs)
            raw = sum(touches_history(r, run_dir) for r in rs if r["status"] == "done")
            lines.append(
                f"- In {arm}, {coco} of {calls} tool calls are `cocomem`; "
                f"{raw} of {len(rs)} runs read the raw files."
            )

    lines += [
        "",
        "## Per question",
        "",
        "| Question | Type | " + " | ".join(arms) + " |",
        "|---|---|" + "---|" * len(arms),
    ]
    for q in sorted({q for arm in arms for q in data[arm]}):
        t = next(data[a][q]["question_type"] for a in arms if q in data[a])
        cells = []
        for arm in arms:
            r = data[arm].get(q)
            if r is None:
                cells.append("")
                continue
            mark = {True: "pass", False: "fail", None: "?"}[r["passed"]]
            cells.append(f"{mark}, {r['tool_calls']} calls, ${fmt(r['total_cost_usd'], 3)}")
        lines.append(f"| {q} | {t} | " + " | ".join(cells) + " |")

    flagged = [r for arm in arms for r in data[arm].values() if r["problems"]]
    lines += ["", "## Runs with problems", ""]
    lines += [f"- {r['arm']} {r['question_id']}: {r['problems']}" for r in flagged] or ["None."]
    print("\n".join(lines))


if __name__ == "__main__":
    main()
