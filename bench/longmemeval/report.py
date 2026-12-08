"""Summarize graded runs as Markdown.

    python -I bench/longmemeval/report.py --run slice > report.md
    python -I bench/longmemeval/report.py --run s-r1,s-r2,s-r3 > report.md

With several runs of the same questions (repeats), each question and arm gets a pass
rate: the share of its runs the judge passed. Then:

- **Accuracy** per arm is the mean pass rate over questions, with a 95% bootstrap interval
  over questions. The majority-vote count (questions passed in most runs) and the number
  of questions whose runs disagree are shown too. With one run, the pass rate is 0 or 1
  and the accuracy is the plain count.
- **Effort** (cost, tokens, tool calls, wall time) is each question's median over its runs.
- **Paired comparison** of each cocomem arm against its raw-files arm: the mean difference
  in pass rate with a bootstrap interval; an exact sign test over the questions where the
  two arms' pass rates differ (with one run this is McNemar's test); and the ratio of each
  effort measure as a geometric mean over questions, with a bootstrap interval.
"""

from __future__ import annotations

import argparse
import math
import random
import statistics
import sys
from collections import defaultdict
from collections.abc import Callable
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from common import FAMILY, RUNS_DIR, read_json  # noqa: E402

METRICS = ("total_cost_usd", "tokens", "tool_calls", "wall_s")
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
N_BOOT = 5000

Runs = list[dict[str, Any]]  # the results of one question and arm, one per run
Data = dict[str, dict[str, Runs]]  # arm -> question id -> runs


def tokens(r: dict[str, Any]) -> int:
    u = r.get("usage") or {}
    keys = (
        "input_tokens",
        "output_tokens",
        "cache_read_input_tokens",
        "cache_creation_input_tokens",
    )
    return sum(int(u.get(k) or 0) for k in keys)


def load(run_dirs: list[Path]) -> Data:
    """arm -> question id -> one result per run, with the grade and token total merged in."""
    out: Data = defaultdict(lambda: defaultdict(list))
    for run_dir in run_dirs:
        for path in sorted(run_dir.glob("*/*/result.json")):
            r = read_json(path)
            g = path.parent / "grade.json"
            r["passed"] = read_json(g).get("passed") if g.exists() else None
            r["tokens"] = tokens(r)
            r["run_dir"] = run_dir
            out[r["arm"]][r["question_id"]].append(r)
    return out


def pass_rate(runs: Runs) -> float:
    return sum(r["passed"] is True for r in runs) / len(runs)


def median_of(runs: Runs, key: str) -> float | None:
    v = [float(r[key]) for r in runs if r["status"] == "done" and r.get(key) is not None]
    return statistics.median(v) if v else None


def mcnemar_p(b: int, c: int) -> float:
    """Exact two-sided sign test (McNemar's test with one run) for b against c."""
    n = b + c
    if n == 0:
        return 1.0
    k = min(b, c)
    tail: float = sum(math.comb(n, i) for i in range(k + 1)) / 2**n
    return min(1.0, 2 * tail)


def bootstrap(values: list[float], stat: Callable[[list[float]], float]) -> tuple[float, float]:
    """95% bootstrap interval of ``stat`` over ``values``, resampled with a fixed seed."""
    rng = random.Random(0)
    boots = sorted(stat([rng.choice(values) for _ in values]) for _ in range(N_BOOT))
    return boots[int(0.025 * N_BOOT)], boots[int(0.975 * N_BOOT) - 1]


def geo_ratio(pairs: list[tuple[float, float]]) -> tuple[float, float, float] | None:
    """Geometric mean of b/a over pairs, with a 95% bootstrap interval."""
    logs = [math.log(b / a) for a, b in pairs if a and b and a > 0 and b > 0]
    if not logs:
        return None
    lo, hi = bootstrap(logs, statistics.fmean)
    return math.exp(statistics.fmean(logs)), math.exp(lo), math.exp(hi)


def touches_history(r: dict[str, Any]) -> bool:
    """Whether the run read the raw session files, with a file tool or a shell command."""
    from run import parse_stream, tool_label

    facts = parse_stream(r["run_dir"] / r["arm"] / r["question_id"] / "stream.jsonl")
    for call in facts["calls"]:
        if tool_label(call) == "Bash:cocomem":
            continue
        if any(mark in str(call.get("input") or {}) for mark in RAW_MARKS):
            return True
    return False


def fmt(x: float | None, digits: int = 2) -> str:
    return "-" if x is None else f"{x:,.{digits}f}"


def accuracy_lines(data: Data, arms: list[str], k: int) -> list[str]:
    lines = ["## Accuracy", ""]
    if k > 1:
        lines += [
            f"Mean right over {k} runs, as questions out of the total, with a 95% interval; "
            "majority: questions passed in most runs; split: questions whose runs disagree.",
            "",
            "| Arm | Answerable | Abstention | Majority, answerable | Split | Not finished "
            "| Ungraded |",
            "|---|---|---|---|---|---|---|",
        ]
    else:
        lines += [
            "| Arm | Answerable | Abstention | Not finished | Ungraded |",
            "|---|---|---|---|---|",
        ]
    for arm in arms:
        qs = data[arm]
        ans = [pass_rate(runs) for q, runs in qs.items() if not q.endswith("_abs")]
        abs_ = [pass_rate(runs) for q, runs in qs.items() if q.endswith("_abs")]
        all_runs = [r for runs in qs.values() for r in runs]
        unfinished = sum(r["status"] != "done" for r in all_runs)
        ungraded = sum(r["passed"] is None for r in all_runs)
        if k > 1:
            lo, hi = bootstrap(ans, statistics.fmean) if ans else (0.0, 0.0)
            n = len(ans)
            majority = sum(p > 0.5 for p in ans)
            split = sum(0 < pass_rate(runs) < 1 for runs in qs.values())
            lines.append(
                f"| {arm} | {sum(ans):.1f}/{n} ({lo * n:.1f} to {hi * n:.1f}) "
                f"| {sum(abs_):.1f}/{len(abs_)} | {majority}/{n} | {split} | {unfinished} "
                f"| {ungraded} |"
            )
        else:
            lines.append(
                f"| {arm} | {sum(ans):.0f}/{len(ans)} | {sum(abs_):.0f}/{len(abs_)} "
                f"| {unfinished} | {ungraded} |"
            )
    types = sorted({runs[0]["question_type"] for arm in arms for runs in data[arm].values()})
    lines += ["", "By question type (answerable and abstention together):", ""]
    lines += ["| Type | " + " | ".join(arms) + " |", "|---|" + "---|" * len(arms)]
    digits = 1 if k > 1 else 0
    for t in types:
        cells = []
        for arm in arms:
            rates = [pass_rate(r) for r in data[arm].values() if r[0]["question_type"] == t]
            cells.append(f"{sum(rates):.{digits}f}/{len(rates)}")
        lines.append(f"| {t} | " + " | ".join(cells) + " |")
    return lines


def effort_lines(data: Data, arms: list[str], k: int) -> list[str]:
    per = f"each question's median over its {k} runs; " if k > 1 else ""
    lines = [
        "",
        "## Effort per question",
        "",
        f"Medians over questions ({per}means in brackets).",
        "",
    ]
    lines += [
        "| Arm | Cost (USD, estimate) | Tokens | Tool calls | Turns | Wall (s) |",
        "|---|---|---|---|---|---|",
    ]
    for arm in arms:

        def stat(key: str, digits: int = 0, arm: str = arm) -> str:
            v = [m for runs in data[arm].values() if (m := median_of(runs, key)) is not None]
            if not v:
                return "-"
            return f"{statistics.median(v):,.{digits}f} ({statistics.fmean(v):,.{digits}f})"

        lines.append(
            f"| {arm} | {stat('total_cost_usd', 3)} | {stat('tokens')} | {stat('tool_calls')} "
            f"| {stat('num_turns')} | {stat('wall_s')} |"
        )
    return lines


def pair_lines(data: Data, treat: str, control: str, label: str, k: int) -> list[str]:
    common = sorted(set(data[control]) & set(data[treat]))
    rates = [(pass_rate(data[control][q]), pass_rate(data[treat][q])) for q in common]
    b = sum(c > t for c, t in rates)
    c = sum(t > c for c, t in rates)
    diffs = [t - c_ for c_, t in rates]
    lo, hi = bootstrap(diffs, statistics.fmean)
    n = len(common)
    lines = ["", f"## cocomem ({treat}) against raw files ({control}), {label}, paired", ""]
    if k > 1:
        counts = (
            f"- Questions: {n}. {control} passed more often: {b}. {treat} passed more often: {c}. "
            f"Exact sign test p = {mcnemar_p(b, c):.3f}."
        )
    else:
        counts = (
            f"- Questions: {n}. Only {control} right: {b}. Only {treat} right: {c}. "
            f"Exact McNemar p = {mcnemar_p(b, c):.3f}."
        )
    lines.append(counts)
    lines.append(
        f"- {treat} minus {control}, questions right: {sum(diffs):+.1f} of {n} "
        f"(95% interval {lo * n:+.1f} to {hi * n:+.1f})."
    )
    for key in METRICS:
        pairs = [(median_of(data[control][q], key), median_of(data[treat][q], key)) for q in common]
        g = geo_ratio([(a, b_) for a, b_ in pairs if a is not None and b_ is not None])
        if g:
            lines.append(
                f"- {treat}/{control} {key}: {g[0]:.2f} (95% interval {g[1]:.2f} to {g[2]:.2f})."
            )
    # An arm that gives up is cheap, so effort is also compared where both are mostly right.
    right = [q for q, (c_, t) in zip(common, rates, strict=True) if c_ > 0.5 and t > 0.5]
    if right and len(right) < n:
        for key in ("total_cost_usd", "tokens"):
            pairs = [
                (median_of(data[control][q], key), median_of(data[treat][q], key)) for q in right
            ]
            g = geo_ratio([(a, b_) for a, b_ in pairs if a is not None and b_ is not None])
            if g:
                lines.append(
                    f"- {treat}/{control} {key}, where both are right: {g[0]:.2f} "
                    f"(95% interval {g[1]:.2f} to {g[2]:.2f}), {len(right)} questions."
                )
    for arm in (control, treat):
        all_runs = [r for runs in data[arm].values() for r in runs]
        calls = sum(r["tool_calls"] for r in all_runs)
        coco = sum(r["tool_calls_by_label"].get("Bash:cocomem", 0) for r in all_runs)
        raw = sum(touches_history(r) for r in all_runs if r["status"] == "done")
        lines.append(
            f"- In {arm}, {coco} of {calls} tool calls are `cocomem`; "
            f"{raw} of {len(all_runs)} runs read the raw files."
        )
    return lines


def per_question_lines(data: Data, arms: list[str], k: int) -> list[str]:
    lines = [
        "",
        "## Per question",
        "",
        "| Question | Type | " + " | ".join(arms) + " |",
        "|---|---|" + "---|" * len(arms),
    ]
    for q in sorted({q for arm in arms for q in data[arm]}):
        t = next(data[a][q][0]["question_type"] for a in arms if q in data[a])
        cells = []
        for arm in arms:
            runs = data[arm].get(q)
            if not runs:
                cells.append("")
                continue
            if k > 1:
                passed = sum(r["passed"] is True for r in runs)
                mark = f"{passed}/{len(runs)} pass"
            else:
                mark = {True: "pass", False: "fail", None: "?"}[runs[0]["passed"]]
            calls = median_of(runs, "tool_calls")
            cost = median_of(runs, "total_cost_usd")
            cells.append(f"{mark}, {fmt(calls, 0)} calls, ${fmt(cost, 3)}")
        lines.append(f"| {q} | {t} | " + " | ".join(cells) + " |")
    return lines


def main() -> None:
    if FAMILY != "longmemeval":
        raise SystemExit("BEAM runs use beam_report.py")
    parser = argparse.ArgumentParser()
    parser.add_argument("--run", required=True, help="A run name, or several, comma-separated.")
    args = parser.parse_args()
    names = [n for n in args.run.split(",") if n]
    run_dirs = [RUNS_DIR / n for n in names]
    splits = {str(read_json(d / "config.json").get("split", "s")) for d in run_dirs}
    if len(splits) != 1:
        raise SystemExit(f"the runs are of different splits: {sorted(splits)}")
    data = load(run_dirs)
    arms = sorted(data)
    counts = {len(runs) for arm in arms for runs in data[arm].values()}
    if len(counts) != 1:
        raise SystemExit(f"questions have different numbers of runs: {sorted(counts)}")
    k = counts.pop()

    title = ", ".join(f"`{n}`" for n in names)
    lines = [f"# LongMemEval V1-{splits.pop().upper()}: run {title}", ""]
    if k > 1:
        lines += [f"{k} runs of each question and arm.", ""]
    lines += ["Arms: " + "; ".join(f"{a} {ARM_NAMES.get(a, a)}" for a in arms) + ".", ""]
    lines += accuracy_lines(data, arms, k)
    lines += effort_lines(data, arms, k)
    for treat, control, label in PAIRS:
        if treat in data and control in data:
            lines += pair_lines(data, treat, control, label, k)
    lines += per_question_lines(data, arms, k)

    noted = [r for arm in arms for runs in data[arm].values() for r in runs if r.get("notes")]
    if noted:
        lines += ["", "## Reads outside the run's folders (notes, not problems)", ""]
        lines += [
            f"- {r['run_dir'].name} {r['arm']} {r['question_id']}: {r['notes']}" for r in noted
        ]
    flagged = [r for arm in arms for runs in data[arm].values() for r in runs if r["problems"]]
    lines += ["", "## Runs with problems", ""]
    lines += [
        f"- {r['run_dir'].name} {r['arm']} {r['question_id']}: {r['problems']}" for r in flagged
    ] or ["None."]
    print("\n".join(lines))


if __name__ == "__main__":
    main()
