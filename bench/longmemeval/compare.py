"""Compare groups of runs, paired by question, and recompute the numbers the specs report.

    python -I bench/longmemeval/compare.py --list         # the reports, one per spec section
    python -I bench/longmemeval/compare.py lookback-11    # print one report

A cell is one arm of one split over one or more run folders. For each question it holds the
mean score of the question's runs: BEAM's official score, or LongMemEval's pass (1 or 0).
comparisons.json names the cells, and for each spec section whose numbers came from
comparing runs (specs/lookback_plan.md sections 6 to 11, specs/benchmark_plan.md section 17)
the cells and pairs it reports. The run folders live under $COCOMEM_BENCH_DIR/runs.

- A cell's score on a set of questions: the mean over the questions on BEAM; on LongMemEval,
  the number right (a sum of per-question means), out of the set's size.
- A pair's difference: over the questions both sides have, in the same units. Either side
  may pool cells of different BEAM sizes with "+". The 95% interval resamples conversations
  on BEAM and questions on LongMemEval: seed 0, 5,000 resamples, as beam_report.py does.
  On LongMemEval the pair also gets an exact sign test over the questions that differ.
- A pair with "cost_ratio" also gets the cost of side a over side b, two ways: the geometric
  mean of each question's ratio (its mean cost over runs), with an interval resampled as
  above, and the ratio of the two sides' median cost per run.

This reads only results, grades and transcripts; it runs nothing.
"""

from __future__ import annotations

import argparse
import json
import math
import random
import re
import statistics
import sys
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from common import BENCH_DIR, HERE, RUNS_DIR, SPLITS, read_json  # noqa: E402
from report import RAW_MARKS  # noqa: E402  (what counts as reading the raw session files)

COMPARISONS = HERE / "comparisons.json"
N_BOOT = 5000
# BEAM's question types that the look-back change is for (specs/lookback_plan.md).
TARGET_TYPES = ("instruction_following", "preference_following")
# BEAM's question types whose answer depends on every match (specs/beam_plan.md, section 19).
EVERY_MATCH_TYPES = ("multi_session_reasoning", "event_ordering", "summarization")
# The line a cut `cocomem search` ends with, in every version: "Hits 1-10 of 71, ...".
CUT_RE = re.compile(r"\bHits [\d,]+-[\d,]+ of [\d,]+")
# A command that gets the rest of a cut search: what the cut line offers, or a long page.
REST_RE = re.compile(r"--offset|--list|(?:^|\s)-n\s+\d{3,}")


@dataclass
class Run:
    folder: str
    score: float
    cost: float
    input_tokens: int
    dir: Path
    problems: list[str] = field(default_factory=list)


@dataclass
class Question:
    qid: str
    qtype: str
    history: str
    runs: list[Run] = field(default_factory=list)

    @property
    def score(self) -> float:
        return statistics.fmean(r.score for r in self.runs)


@dataclass
class Cell:
    name: str
    split: str
    arm: str
    folders: list[str]
    questions: dict[str, Question]
    ungraded: int

    @property
    def beam(self) -> bool:
        return bool(SPLITS[self.split].family == "beam")


def load_cell(name: str, spec: dict[str, Any]) -> Cell:
    split, arm, folders = spec["split"], spec["arm"], spec["runs"]
    if SPLITS[split].family == "beam":
        key = "official_score"
    else:
        key = "passed"
    questions: dict[str, Question] = {}
    ungraded = 0
    for folder in folders:
        run_dir = RUNS_DIR / folder
        config = run_dir / "config.json"
        if not config.exists():
            raise SystemExit(f"{name}: no run folder {run_dir}")
        if read_json(config).get("split") not in (split, None):
            raise SystemExit(f"{name}: {folder} is not a {split} run")
        for path in sorted((run_dir / arm).glob("*/result.json")):
            grade_path = path.parent / "grade.json"
            if not grade_path.exists():
                ungraded += 1
                continue
            r, g = read_json(path), read_json(grade_path)
            value = g.get(key)
            if value is None:
                ungraded += 1
                continue
            score = float(value) if key == "official_score" else float(value is True)
            usage = r.get("usage") or {}
            run = Run(
                folder=folder,
                score=score,
                cost=float(r.get("total_cost_usd") or 0),
                input_tokens=int(usage.get("input_tokens") or 0)
                + int(usage.get("cache_read_input_tokens") or 0),
                dir=path.parent,
                problems=[str(x) for x in r.get("problems") or []],
            )
            qid = str(r["question_id"])
            q = questions.setdefault(
                qid, Question(qid, str(r["question_type"]), str(r.get("history_id") or qid))
            )
            q.runs.append(run)
    if not questions:
        raise SystemExit(f"{name}: no graded runs of arm {arm} in {folders}")
    return Cell(name, split, arm, folders, questions, ungraded)


class Cells:
    """The cells of comparisons.json, loaded when first used."""

    def __init__(self, specs: dict[str, dict[str, Any]]) -> None:
        self.specs = specs
        self.loaded: dict[str, Cell] = {}

    def __getitem__(self, name: str) -> Cell:
        if name not in self.loaded:
            if name not in self.specs:
                raise SystemExit(f"no cell {name!r} in {COMPARISONS.name}")
            self.loaded[name] = load_cell(name, self.specs[name])
        return self.loaded[name]

    def side(self, expr: str) -> list[Cell]:
        """A pair's side: one cell, or several BEAM cells joined with '+'."""
        cells = [self[n] for n in expr.split("+")]
        if len(cells) > 1 and not all(c.beam for c in cells):
            raise SystemExit(f"{expr}: only BEAM cells can be pooled")
        return cells


def slice_file(split: str) -> dict[str, Any]:
    if SPLITS[split].family == "beam":
        data: dict[str, Any] = read_json(HERE / "slice-beam.json")[split]
        return data
    whole: dict[str, Any] = read_json(HERE / "slice.json")
    return whole


def question_set(cell: Cell, name: str) -> list[str]:
    """Question ids of ``cell`` in the set ``name`` (see --help)."""
    qs = cell.questions
    sl = set(slice_file(cell.split)["questions"])
    if name == "all":
        keep = set(qs)
    elif name == "slice":
        keep = sl & set(qs)
    elif name == "lookback":
        keep = set(slice_file(cell.split).get("lookback", [])) & set(qs)
    elif name == "target":
        keep = {q for q in qs if qs[q].qtype in TARGET_TYPES}
    elif name == "others":
        keep = {q for q in qs if q in sl and qs[q].qtype not in TARGET_TYPES}
    elif name == "every-match":
        keep = {q for q in qs if q in sl and qs[q].qtype in EVERY_MATCH_TYPES}
    elif name == "other-types":
        keep = {q for q in qs if q in sl and qs[q].qtype not in EVERY_MATCH_TYPES}
    elif name == "answerable":
        keep = {q for q in qs if not q.endswith("_abs")}
    elif name == "abstention":
        keep = {q for q in qs if q.endswith("_abs")}
    elif name.startswith("type:"):
        keep = {q for q in qs if qs[q].qtype == name[5:]}
    else:
        raise SystemExit(f"unknown question set {name!r}")
    return sorted(keep)


def score_text(cell: Cell, qids: list[str]) -> str:
    if not qids:
        return "-"
    values = [cell.questions[q].score for q in qids]
    if cell.beam:
        return f"{statistics.fmean(values):.3f}"
    return f"{sum(values):.1f}/{len(qids)}"


def interval(
    keys: list[str], cluster: dict[str, str], stat: Callable[[list[str]], float]
) -> tuple[float, float]:
    """95% bootstrap interval of ``stat(keys)``, resampling clusters (as beam_report.py)."""
    groups: dict[str, list[str]] = defaultdict(list)
    for k in keys:
        groups[cluster[k]].append(k)
    names = sorted(groups)
    rng = random.Random(0)
    values = sorted(
        stat([k for g in (rng.choice(names) for _ in names) for k in groups[g]])
        for _ in range(N_BOOT)
    )
    return values[int(0.025 * N_BOOT)], values[int(0.975 * N_BOOT) - 1]


def sign_p(worse: int, better: int) -> float:
    n, k = worse + better, min(worse, better)
    if n == 0:
        return 1.0
    return float(min(1.0, 2 * sum(math.comb(n, i) for i in range(k + 1)) / 2**n))


def pair_line(
    cells: Cells, a_expr: str, b_expr: str, set_name: str, label: str, cost_ratio: bool = False
) -> str:
    a_side, b_side = cells.side(a_expr), cells.side(b_expr)
    a: dict[str, Question] = {}
    b: dict[str, Question] = {}
    for c in a_side:
        a.update({q: c.questions[q] for q in question_set(c, set_name)})
    for c in b_side:
        b.update({q: c.questions[q] for q in question_set(c, set_name)})
    keys = sorted(set(a) & set(b))
    if not keys:
        return f"{label}: no questions in common"
    beam = a_side[0].beam
    diff = {q: a[q].score - b[q].score for q in keys}
    cluster = {q: a[q].history if beam else q for q in keys}

    def stat(ks: list[str]) -> float:
        total = sum(diff[k] for k in ks)
        return total / len(ks) if beam else total

    lo, hi = interval(keys, cluster, stat)
    unit = "" if beam else f" questions of {len(keys)}"
    text = f"{label} ({set_name}, {len(keys)}): {stat(keys):+.3f}{unit}"
    text += f" (95% {lo:+.3f} to {hi:+.3f})"
    if not beam:
        worse = sum(diff[q] < 0 for q in keys)
        better = sum(diff[q] > 0 for q in keys)
        text += f"; worse on {worse}, better on {better}, sign test p = {sign_p(worse, better):.3f}"
    if cost_ratio:
        text += "; " + cost_ratio_text(a, b, keys, cluster)
    return text


def cost_ratio_text(
    a: dict[str, Question], b: dict[str, Question], keys: list[str], cluster: dict[str, str]
) -> str:
    """Cost of a over b: geometric mean of per-question ratios, and ratio of medians."""

    def q_cost(q: Question) -> float:
        return statistics.fmean(r.cost for r in q.runs)

    logs = {
        k: math.log(q_cost(a[k]) / q_cost(b[k]))
        for k in keys
        if q_cost(a[k]) > 0 and q_cost(b[k]) > 0
    }
    ks = sorted(logs)
    if not ks:
        return "cost ratio -"

    def geo(sample: list[str]) -> float:
        return math.exp(statistics.fmean(logs[k] for k in sample))

    lo, hi = interval(ks, cluster, geo)
    med_a = statistics.median(r.cost for k in keys for r in a[k].runs)
    med_b = statistics.median(r.cost for k in keys for r in b[k].runs)
    return (
        f"cost ratio {geo(ks):.2f} (geometric mean of paired ratios, 95% {lo:.2f} to {hi:.2f}), "
        f"{med_a / med_b:.2f} (ratio of medians, ${med_a:.3f} / ${med_b:.3f})"
    )


def stream_events(run_dir: Path) -> list[dict[str, Any]]:
    out = []
    text = (run_dir / "stream.jsonl").read_text(encoding="utf-8", errors="replace")
    for line in text.splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def calls_and_results(run_dir: Path) -> list[tuple[str, str, str]]:
    """(tool name, command or input, result text) for each tool call of a run, in order."""
    calls: dict[str, tuple[str, str]] = {}
    order: list[str] = []
    results: dict[str, str] = {}
    for e in stream_events(run_dir):
        message = e.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, list):
            continue
        for b in content:
            if not isinstance(b, dict):
                continue
            if e.get("type") == "assistant" and b.get("type") == "tool_use":
                inp = b.get("input") or {}
                if isinstance(inp, dict) and "command" in inp:
                    text = str(inp["command"])
                else:
                    text = json.dumps(inp)
                calls[str(b.get("id"))] = (str(b.get("name")), text)
                order.append(str(b.get("id")))
            elif e.get("type") == "user" and b.get("type") == "tool_result":
                c = b.get("content")
                if not isinstance(c, str):
                    c = json.dumps(c, ensure_ascii=False)
                results[str(b.get("tool_use_id"))] = c
    return [(calls[i][0], calls[i][1], results.get(i, "")) for i in order]


def looked(run_dir: Path) -> bool:
    """Whether the run used cocomem, or read the raw session files (report.py's RAW_MARKS)."""
    for name, text, _ in calls_and_results(run_dir):
        if name == "Bash" and re.search(r"(^|[;&|(\s])cocomem\s", text):
            return True
        if any(mark in text for mark in RAW_MARKS):
            return True
    return False


def fetched_rest(run_dir: Path) -> tuple[bool, bool]:
    """(a cocomem search was cut, a later cocomem command got the rest)."""
    cut = fetched = False
    for name, text, result in calls_and_results(run_dir):
        if name != "Bash" or "cocomem" not in text:
            continue
        if cut and REST_RE.search(text):
            fetched = True
        if "cocomem search" in text and "--instructions" not in text and CUT_RE.search(result):
            cut = True
    return cut, fetched


def listing_chars(run_dir: Path) -> tuple[int, int]:
    """(characters of tool output from `--instructions` calls, characters of all tool output)."""
    listing = total = 0
    for _, text, result in calls_and_results(run_dir):
        total += len(result)
        if "--instructions" in text:
            listing += len(result)
    return listing, total


def evidence_texts(cell: Cell, qids: list[str]) -> dict[str, list[str]]:
    """Each question's evidence messages, from the files beam_extract.py wrote."""
    folder = BENCH_DIR / "data" / f"conversations-{cell.split}"
    by_history: dict[str, dict[str, str]] = {}
    out = {}
    for q in qids:
        item = read_json(BENCH_DIR / "data" / f"items-{cell.split}" / f"{q}.json")
        hid = str(item["history_id"])
        if hid not in by_history:
            by_history[hid] = {m["id"]: m["content"] for m in read_json(folder / f"{hid}.json")}
        out[q] = [by_history[hid][i] for i in item["evidence_ids"] if i in by_history[hid]]
    return out


def metric_text(cell: Cell, metric: str, qids: list[str]) -> str:
    runs = [r for q in qids for r in cell.questions[q].runs]
    if not runs:
        return f"{metric} -"
    if metric == "score":
        return score_text(cell, qids)
    if metric == "score_ci":
        value = {q: cell.questions[q].score for q in qids}
        cluster = {q: cell.questions[q].history if cell.beam else q for q in qids}

        def stat(sample: list[str]) -> float:
            total = sum(value[q] for q in sample)
            return total / len(sample) if cell.beam else total

        lo, hi = interval(qids, cluster, stat)
        if cell.beam:
            return f"{stat(qids):.3f} (95% {lo:.3f} to {hi:.3f})"
        return f"{stat(qids):.1f}/{len(qids)} (95% {lo:.1f} to {hi:.1f})"
    if metric == "cost":
        return f"median cost ${statistics.median(r.cost for r in runs):.3f}"
    if metric == "input_tokens":
        return f"median input tokens {statistics.median(r.input_tokens for r in runs):,.0f}"
    if metric == "evidence":
        from beam_report import run_saw

        ev = evidence_texts(cell, qids)
        with_ev = [(r, ev[q]) for q in qids if ev[q] for r in cell.questions[q].runs]
        seen = sum(run_saw({"dir": r.dir}, texts) for r, texts in with_ev)
        return f"saw the evidence in {seen} of {len(with_ev)} runs"
    if metric == "problems":
        broke = [r for r in runs if r.problems]
        detail = "; ".join(
            f"{r.dir.parent.parent.name}/{r.dir.name}: {r.problems[0][:80]}" for r in broke
        )
        return f"broke a check in {len(broke)} of {len(runs)} runs" + (
            f" ({detail})" if detail else ""
        )
    if metric == "looked":
        n = sum(looked(r.dir) for r in runs)
        return f"looked at the history in {n} of {len(runs)} runs"
    if metric == "never_looked":
        return f"never looked in {sum(not looked(r.dir) for r in runs)} of {len(runs)} runs"
    if metric == "listing_share":
        sizes = [listing_chars(r.dir) for r in runs]
        share = sum(p[0] for p in sizes) / max(1, sum(p[1] for p in sizes))
        return f"--instructions output {share:.0%} of all tool output"
    if metric == "fetch_rest":
        facts = [fetched_rest(r.dir) for r in runs]
        cut = sum(c for c, _ in facts)
        got = sum(f for _, f in facts)
        share = got / max(1, cut)
        return f"cut in {cut} of {len(runs)} runs, then fetched the rest in {got} ({share:.0%})"
    if metric == "by_run":
        per: dict[str, list[float]] = defaultdict(list)
        for q in qids:
            for r in cell.questions[q].runs:
                per[r.folder].append(r.score)
        if cell.beam:
            parts = [f"{f} {statistics.fmean(v):.3f}" for f, v in per.items()]
        else:
            parts = [f"{f} {sum(v):.0f}/{len(v)}" for f, v in per.items()]
        return "by run: " + ", ".join(parts)
    if metric == "by_type":
        types = sorted({cell.questions[q].qtype for q in qids})
        return "by type: " + ", ".join(
            f"{t} {score_text(cell, [q for q in qids if cell.questions[q].qtype == t])}"
            for t in types
        )
    raise SystemExit(f"unknown metric {metric!r}")


def print_report(cells: Cells, name: str, report: dict[str, Any]) -> None:
    print(f"# {name}: {report['title']}")
    for block in report["blocks"]:
        print(f"\n## {block['title']}")
        for row in block.get("rows", []):
            cell = cells[row["cell"]]
            label = row.get("label", cell.name)
            note = f" [{cell.ungraded} ungraded runs left out]" if cell.ungraded else ""
            for set_name in row.get("sets", ["all"]):
                qids = question_set(cell, set_name)
                parts = [metric_text(cell, m, qids) for m in row.get("metrics", ["score"])]
                print(f"{label}, {set_name} ({len(qids)}): " + "; ".join(parts) + note)
        for pair in block.get("pairs", []):
            label = pair.get("label", f"{pair['a']} minus {pair['b']}")
            for set_name in pair.get("sets", ["all"]):
                print(
                    pair_line(
                        cells, pair["a"], pair["b"], set_name, label, pair.get("cost_ratio", False)
                    )
                )


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Question sets: all, slice, lookback, target (instruction and preference types), "
            "others (slice questions of the other types), every-match, other-types, "
            "answerable, abstention, type:<question type>. Metrics: score, score_ci, cost, "
            "input_tokens, evidence, looked, never_looked, problems, listing_share, fetch_rest, "
            "by_run, by_type. "
            'A pair with "cost_ratio": true also prints the paired cost ratios.'
        ),
    )
    parser.add_argument("reports", nargs="*", help="report names; all of them with --all")
    parser.add_argument("--list", action="store_true", help="list the reports")
    parser.add_argument("--all", action="store_true", help="print every report")
    args = parser.parse_args()
    config = read_json(COMPARISONS)
    reports: dict[str, dict[str, Any]] = config["reports"]
    if args.list or not (args.reports or args.all):
        for name, report in reports.items():
            print(f"{name:14} {report['title']}")
        return
    cells = Cells(config["cells"])
    names = list(reports) if args.all else args.reports
    for i, name in enumerate(names):
        if name not in reports:
            raise SystemExit(f"no report {name!r}; see --list")
        if i:
            print()
        print_report(cells, name, reports[name])


if __name__ == "__main__":
    main()
