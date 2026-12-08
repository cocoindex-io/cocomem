"""Summarize a graded BEAM run as Markdown (specs/beam_plan.md, section 11).

    COCOMEM_BENCH_SPLIT=beam-1m python -I bench/longmemeval/beam_report.py --run beam-1m-pilot
    COCOMEM_BENCH_SPLIT=beam-10m python -I bench/longmemeval/beam_report.py --run r1,r2,r3

With several runs of the same questions, each question's scores and pass rate are the
mean over its runs, its effort is the median over its runs, "evidence seen" is the share
of its runs that saw the evidence, and the paired test is an exact sign test over
questions (McNemar's test when there is one run).

- **Scores** per arm: the official score (mean per ability, then over abilities; event
  ordering by ``tau_norm``), the rubric score (the rubric mean for every ability), and the
  pass rate (rubric score of at least 0.5). Intervals are 95% bootstrap intervals that
  resample conversations, since the questions of one conversation share its history.
- **Paired comparisons:** A2 against A1, B2 against B1 (when B1 ran) and B2 against A2: the
  mean score difference with the same interval, McNemar's test on passes, and the ratios
  of cost, tokens, tool calls and wall time.
- **Evidence seen:** whether the run's tool output contained the text of a message the
  question's answer rests on. It separates "never found it" from "found it, answered wrong".
- **Trouble:** saved tool outputs, ``cocomem read <session>`` without a range, failed runs.
"""

from __future__ import annotations

import argparse
import random
import re
import statistics
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from common import CONVERSATIONS_DIR, FAMILY, RUNS_DIR, SPLIT, items_by_id, read_json  # noqa: E402
from report import ARM_NAMES, geo_ratio, mcnemar_p, tokens  # noqa: E402

METRICS = ("total_cost_usd", "tokens", "tool_calls", "wall_s")
PAIRS = (("a2", "a1"), ("b2", "b1"), ("b2", "a2"))
N_BOOT = 5000
CHUNK = 50  # characters of an evidence message that must appear in a tool result
WHOLE_READ_RE = re.compile(
    r"\bcocomem\s+read\s+[0-9a-f-]{8,}(?![0-9a-f:-])(?!.*--(from|to|turn|turns-from))"
)


EFFORT_KEYS = ("total_cost_usd", "tokens", "tool_calls", "num_turns", "wall_s")


def load(run_dirs: list[Path]) -> dict[str, dict[str, dict[str, Any]]]:
    """arm -> question id -> the question's runs combined (see ``combine``)."""
    per: dict[str, dict[str, list[dict[str, Any]]]] = defaultdict(lambda: defaultdict(list))
    for run_dir in run_dirs:
        for path in sorted(run_dir.glob("*/*/result.json")):
            r = read_json(path)
            g = path.parent / "grade.json"
            r["grade"] = read_json(g) if g.exists() else {}
            r["tokens"] = tokens(r)
            r["dir"] = path.parent
            per[r["arm"]][r["question_id"]].append(r)
    return {arm: {q: combine(rs) for q, rs in qs.items()} for arm, qs in per.items()}


def combine(rs: list[dict[str, Any]]) -> dict[str, Any]:
    """One question and arm over its runs: mean scores, pass rate, median effort."""

    def mean(key: str) -> float | None:
        values = [r["grade"].get(key) for r in rs]
        if any(v is None for v in values):
            return None
        return statistics.fmean(float(v) for v in values)

    done = [r for r in rs if r["status"] == "done"]
    out: dict[str, Any] = {
        "arm": rs[0]["arm"],
        "question_id": rs[0]["question_id"],
        "question_type": rs[0]["question_type"],
        "runs": rs,
        "status": "done" if done else rs[0]["status"],
        "grade": {
            "official_score": mean("official_score"),
            "rubric_score": mean("rubric_score"),
            "pass_rate": sum(r["grade"].get("passed") is True for r in rs) / len(rs),
        },
        "problems": [p for r in rs for p in r["problems"]],
        "notes": [n for r in rs for n in r.get("notes") or []],
    }
    for key in EFFORT_KEYS:
        values = [float(r[key]) for r in done if r.get(key) is not None]
        out[key] = statistics.median(values) if values else None
    return out


def official(runs: dict[str, dict[str, Any]], qids: list[str]) -> float | None:
    """Mean per ability, then over abilities, as BEAM's report_results.py does."""
    by_ability: dict[str, list[float]] = defaultdict(list)
    for q in qids:
        s = runs[q]["grade"].get("official_score")
        if s is None:
            return None
        by_ability[runs[q]["question_type"]].append(float(s))
    return statistics.fmean(statistics.fmean(v) for v in by_ability.values())


def mean_of(runs: dict[str, dict[str, Any]], qids: list[str], key: str) -> float | None:
    values = [runs[q]["grade"].get(key) for q in qids]
    if any(v is None for v in values):
        return None
    return statistics.fmean(float(v) for v in values)


def cluster_interval(qids: list[str], history: dict[str, str], stat: Any) -> tuple[float, float]:
    """95% bootstrap interval of ``stat(question ids)``, resampling conversations."""
    groups: dict[str, list[str]] = defaultdict(list)
    for q in qids:
        groups[history[q]].append(q)
    names = sorted(groups)
    rng = random.Random(0)
    values = []
    for _ in range(N_BOOT):
        sample = [q for name in (rng.choice(names) for _ in names) for q in groups[name]]
        v = stat(sample)
        if v is not None:
            values.append(v)
    values.sort()
    return values[int(0.025 * len(values))], values[int(0.975 * len(values)) - 1]


def effort(runs: list[dict[str, Any]], key: str, digits: int) -> str:
    """Median, with the mean in brackets, of one effort measure over runs."""
    v = [float(r[key]) for r in runs if r.get(key) is not None]
    if not v:
        return "-"
    return f"{statistics.median(v):,.{digits}f} ({statistics.fmean(v):,.{digits}f})"


def tool_results(r: dict[str, Any]) -> list[str]:
    from run import parse_stream  # noqa: F401  (keeps the stream format in one place)

    texts: list[str] = []
    import json

    for line in (
        (r["dir"] / "stream.jsonl").read_text(encoding="utf-8", errors="replace").splitlines()
    ):
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if e.get("type") != "user":
            continue
        content = e.get("message", {}).get("content")
        for b in content if isinstance(content, list) else []:
            if isinstance(b, dict) and b.get("type") == "tool_result":
                c = b.get("content")
                texts.append(c if isinstance(c, str) else json.dumps(c, ensure_ascii=False))
    return texts


def squash(text: str) -> str:
    return " ".join(text.split())


def evidence_seen(combined: dict[str, Any], evidence: list[str]) -> float | None:
    """The share of a question's runs whose tool output saw its evidence; None without any."""
    if not evidence:
        return None
    runs = combined["runs"]
    return sum(run_saw(r, evidence) for r in runs) / len(runs)


def run_saw(r: dict[str, Any], evidence: list[str]) -> bool:
    """Whether a tool result of the run contains a 50-character piece of an evidence message."""
    seen = squash("\n".join(tool_results(r)))
    for text in evidence:
        t = squash(text)
        pieces = (
            [t]
            if len(t) <= CHUNK
            else [t[i : i + CHUNK] for i in range(0, len(t) - CHUNK + 1, CHUNK // 2)]
        )
        if any(p and p in seen for p in pieces):
            return True
    return False


def main() -> None:
    if FAMILY != "beam":
        raise SystemExit("set COCOMEM_BENCH_SPLIT to beam-1m or beam-10m")
    parser = argparse.ArgumentParser()
    parser.add_argument("--run", required=True, help="A run name, or several, comma-separated.")
    args = parser.parse_args()
    names = [n for n in args.run.split(",") if n]
    run_dirs = [RUNS_DIR / n for n in names]
    splits = {str(read_json(d / "config.json").get("split")) for d in run_dirs}
    if splits != {SPLIT}:
        raise SystemExit(f"the runs are of {sorted(splits)}, not only {SPLIT}")
    data = load(run_dirs)
    arms = sorted(data)
    counts = {len(r["runs"]) for arm in arms for r in data[arm].values()}
    if len(counts) != 1:
        raise SystemExit(f"questions have different numbers of runs: {sorted(counts)}")
    k = counts.pop()
    qids = sorted(set.intersection(*(set(data[a]) for a in arms)))
    items = items_by_id(qids)
    history = {q: str(items[q]["history_id"]) for q in qids}

    # Evidence texts, by question, from each conversation's messages.
    evidence: dict[str, list[str]] = {}
    for hid in sorted(set(history.values())):
        by_id = {m["id"]: m["content"] for m in read_json(CONVERSATIONS_DIR / f"{hid}.json")}
        for q in qids:
            if history[q] == hid:
                evidence[q] = [by_id[i] for i in items[q]["evidence_ids"] if i in by_id]

    title = ", ".join(f"`{n}`" for n in names)
    lines = [f"# BEAM {SPLIT.removeprefix('beam-').upper()}: run {title}", ""]
    if k > 1:
        lines += [
            f"{k} runs of each question and arm: scores and passes are means over the runs, "
            "effort is each question's median, evidence seen counts runs.",
            "",
        ]
    lines += [
        f"{len(qids)} questions on {len(set(history.values()))} conversations. "
        "Arms: " + "; ".join(f"{a} {ARM_NAMES.get(a, a)}" for a in arms) + ".",
        "",
        "## Scores",
        "",
        "Official: mean per ability, then over abilities, event ordering by tau_norm. Rubric: "
        "mean over rubric items for every ability. Pass: rubric score of at least 0.5. "
        "95% intervals resample conversations.",
        "",
        "| Arm | Official | Rubric | Pass | Evidence seen | Ungraded |",
        "|---|---|---|---|---|---|",
    ]
    seen: dict[str, dict[str, float | None]] = {}
    for arm in arms:
        runs = data[arm]
        seen[arm] = {q: evidence_seen(runs[q], evidence[q]) for q in qids}
        o = official(runs, qids)
        rb = mean_of(runs, qids, "rubric_score")
        ungraded = sum(runs[q]["grade"].get("rubric_score") is None for q in qids)
        passes = sum(runs[q]["grade"]["pass_rate"] for q in qids)
        cells = []
        for value, score_of in (
            (o, lambda s, r=runs: official(r, s)),
            (rb, lambda s, r=runs: mean_of(r, s, "rubric_score")),
        ):
            if value is None:
                cells.append("-")
            else:
                lo, hi = cluster_interval(qids, history, score_of)
                cells.append(f"{value:.3f} ({lo:.3f} to {hi:.3f})")
        with_evidence = [v for v in seen[arm].values() if v is not None]
        lines.append(
            f"| {arm} | {cells[0]} | {cells[1]} | {passes:.{0 if k == 1 else 1}f}/{len(qids)} "
            f"| {sum(with_evidence):.{0 if k == 1 else 1}f}/{len(with_evidence)} | {ungraded} |"
        )

    abilities = sorted({items[q]["question_type"] for q in qids})
    lines += [
        "",
        "Official score by ability:",
        "",
        "| Ability | " + " | ".join(arms) + " |",
        "|---|" + "---|" * len(arms),
    ]
    for ab in abilities:
        sub = [q for q in qids if items[q]["question_type"] == ab]
        lines.append(
            f"| {ab} | "
            + " | ".join(f"{mean_of(data[a], sub, 'official_score') or 0:.2f}" for a in arms)
            + " |"
        )

    lines += ["", "## Effort per question", "", "Medians, with means in brackets.", ""]
    lines += [
        "| Arm | Cost (USD, estimate) | Tokens | Tool calls | Turns | Wall (s) |",
        "|---|---|---|---|---|---|",
    ]
    for arm in arms:
        finished = [data[arm][q] for q in qids if data[arm][q]["status"] == "done"]
        cells = [
            effort(finished, key, digits)
            for key, digits in (
                ("total_cost_usd", 3),
                ("tokens", 0),
                ("tool_calls", 0),
                ("num_turns", 0),
                ("wall_s", 0),
            )
        ]
        lines.append(f"| {arm} | " + " | ".join(cells) + " |")

    for treat, control in PAIRS:
        if treat not in data or control not in data:
            continue
        lines += ["", f"## {treat} against {control}, paired", ""]
        for key, label in (("official_score", "official score"), ("rubric_score", "rubric score")):

            def diff(
                s: list[str], key: str = key, treat: str = treat, control: str = control
            ) -> float | None:
                a = mean_of(data[control], s, key)
                b = mean_of(data[treat], s, key)
                return None if a is None or b is None else b - a

            d = diff(qids)
            if d is not None:
                lo, hi = cluster_interval(qids, history, diff)
                lines.append(
                    f"- {treat} minus {control}, {label} (mean over questions): {d:+.3f} "
                    f"(95% interval {lo:+.3f} to {hi:+.3f})."
                )
        rate = {
            arm: {q: data[arm][q]["grade"]["pass_rate"] for q in qids} for arm in (control, treat)
        }
        b = sum(rate[control][q] > rate[treat][q] for q in qids)
        c = sum(rate[treat][q] > rate[control][q] for q in qids)
        if k == 1:
            lines.append(
                f"- Passes only {control}: {b}; only {treat}: {c}; "
                f"exact McNemar p = {mcnemar_p(b, c):.3f}."
            )
        else:
            lines.append(
                f"- Questions {control} passed more often: {b}; {treat} more often: {c}; "
                f"exact sign test p = {mcnemar_p(b, c):.3f}."
            )
        both = [
            q
            for q in qids
            if data[control][q]["status"] == "done" and data[treat][q]["status"] == "done"
        ]
        for key in METRICS:
            g = geo_ratio(
                [(float(data[control][q][key] or 0), float(data[treat][q][key] or 0)) for q in both]
            )
            if g:
                lines.append(
                    f"- {treat}/{control} {key}: {g[0]:.2f} "
                    f"(95% interval {g[1]:.2f} to {g[2]:.2f})."
                )

    lines += [
        "",
        "## Trouble",
        "",
        "| Arm | Not finished | Saved tool outputs | `cocomem read <session>`, no range "
        "| cocomem calls |",
        "|---|---|---|---|---|",
    ]
    from run import parse_stream, tool_label

    for arm in arms:
        rs = [r for q in qids for r in data[arm][q]["runs"]]
        saved = sum(
            t.lstrip().startswith("<persisted-output>") for r in rs for t in tool_results(r)
        )
        whole = coco = 0
        for r in rs:
            for call in parse_stream(r["dir"] / "stream.jsonl")["calls"]:
                if tool_label(call) == "Bash:cocomem":
                    coco += 1
                    whole += bool(
                        WHOLE_READ_RE.search(str((call.get("input") or {}).get("command", "")))
                    )
        lines.append(
            f"| {arm} | {sum(r['status'] != 'done' for r in rs)} | {saved} | {whole} | {coco} |"
        )

    lines += [
        "",
        "## Per question",
        "",
        "| Question | Ability | " + " | ".join(arms) + " |",
        "|---|---|" + "---|" * len(arms),
    ]
    for q in qids:
        cells = []
        for arm in arms:
            g = data[arm][q]["grade"]
            o = g.get("official_score")
            frac = seen[arm][q]
            if frac is None:
                mark = "-"
            elif k == 1:
                mark = "seen" if frac else "not seen"
            else:
                mark = f"seen {round(frac * k)}/{k}"
            cells.append(f"{'-' if o is None else f'{o:.2f}'}, {mark}")
        lines.append(f"| {q} | {items[q]['question_type']} | " + " | ".join(cells) + " |")

    flagged = [r for arm in arms for r in data[arm].values() if r["problems"]]
    lines += ["", "## Runs with problems", ""]
    lines += [f"- {r['arm']} {r['question_id']}: {r['problems']}" for r in flagged] or ["None."]
    noted = [r for arm in arms for r in data[arm].values() if r.get("notes")]
    if noted:
        lines += ["", "Reads outside the run's folders (notes, not problems):", ""]
        lines += [f"- {r['arm']} {r['question_id']}: {r['notes']}" for r in noted]
    print("\n".join(lines))


if __name__ == "__main__":
    main()
