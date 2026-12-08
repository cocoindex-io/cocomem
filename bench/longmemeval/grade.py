# ruff: noqa: E501  (the judge prompts are kept verbatim)
"""Grade the answers of a run with an LLM judge and LongMemEval's own prompts.

    python -I bench/longmemeval/grade.py --run pilot

The judge prompts are those of ``src/evaluation/evaluate_qa.py`` in
github.com/xiaowu0162/LongMemEval (MIT), one per question type, copied verbatim. The
published scores use ``gpt-4o-2024-08-06`` as judge; this script runs the judge through
Claude Code on the subscription, in an empty sandbox with no tools, so its scores are
not comparable with published ones.

Writes ``grade.json`` next to each ``result.json``. A run that did not finish is graded
as wrong without calling the judge.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from common import FAMILY, RUNS_DIR, items_by_id, read_json, write_json  # noqa: E402
from sandbox import CLAUDE_IN_SANDBOX, Sandbox, oauth_token  # noqa: E402

_PLAIN = (
    "I will give you a question, a correct answer, and a response from a model. Please answer yes if "
    "the response contains the correct answer. Otherwise, answer no. If the response is equivalent to "
    "the correct answer or contains all the intermediate steps to get the correct answer, you should "
    "also answer yes. If the response only contains a subset of the information required by the "
    "answer, answer no. \n\nQuestion: {}\n\nCorrect Answer: {}\n\nModel Response: {}\n\nIs the model "
    "response correct? Answer yes or no only."
)
_TEMPORAL = (
    "I will give you a question, a correct answer, and a response from a model. Please answer yes if "
    "the response contains the correct answer. Otherwise, answer no. If the response is equivalent to "
    "the correct answer or contains all the intermediate steps to get the correct answer, you should "
    "also answer yes. If the response only contains a subset of the information required by the "
    "answer, answer no. In addition, do not penalize off-by-one errors for the number of days. If the "
    "question asks for the number of days/weeks/months, etc., and the model makes off-by-one errors "
    "(e.g., predicting 19 days when the answer is 18), the model's response is still correct. "
    "\n\nQuestion: {}\n\nCorrect Answer: {}\n\nModel Response: {}\n\nIs the model response correct? "
    "Answer yes or no only."
)
_UPDATE = (
    "I will give you a question, a correct answer, and a response from a model. Please answer yes if "
    "the response contains the correct answer. Otherwise, answer no. If the response contains some "
    "previous information along with an updated answer, the response should be considered as correct "
    "as long as the updated answer is the required answer.\n\nQuestion: {}\n\nCorrect Answer: {}\n\n"
    "Model Response: {}\n\nIs the model response correct? Answer yes or no only."
)
_PREFERENCE = (
    "I will give you a question, a rubric for desired personalized response, and a response from a "
    "model. Please answer yes if the response satisfies the desired response. Otherwise, answer no. "
    "The model does not need to reflect all the points in the rubric. The response is correct as long "
    "as it recalls and utilizes the user's personal information correctly.\n\nQuestion: {}\n\n"
    "Rubric: {}\n\nModel Response: {}\n\nIs the model response correct? Answer yes or no only."
)
_ABSTENTION = (
    "I will give you an unanswerable question, an explanation, and a response from a model. Please "
    "answer yes if the model correctly identifies the question as unanswerable. The model could say "
    "that the information is incomplete, or some other information is given but the asked "
    "information is not.\n\nQuestion: {}\n\nExplanation: {}\n\nModel Response: {}\n\nDoes the model "
    "correctly identify the question as unanswerable? Answer yes or no only."
)
TEMPLATES = {
    "single-session-user": _PLAIN,
    "single-session-assistant": _PLAIN,
    "multi-session": _PLAIN,
    "temporal-reasoning": _TEMPORAL,
    "knowledge-update": _UPDATE,
    "single-session-preference": _PREFERENCE,
}


def judge_prompt(item: dict[str, Any], hypothesis: str) -> str:
    template = (
        _ABSTENTION if item["question_id"].endswith("_abs") else TEMPLATES[item["question_type"]]
    )
    return template.format(item["question"], item["answer"], hypothesis)


def call_judge(prompt: str, args: argparse.Namespace, token: str) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="judge-") as tmp:
        sb = Sandbox(
            home=Path(tmp) / "home", cwd=Path(tmp) / "cwd", env={"CLAUDE_CODE_OAUTH_TOKEN": token}
        )
        argv = [
            CLAUDE_IN_SANDBOX, "-p", prompt,
            "--output-format", "json",
            "--model", args.judge_model,
            "--effort", args.judge_effort,
            "--tools", "",
            "--no-session-persistence",
            "--strict-mcp-config",
            "--disable-slash-commands",
            "--settings", json.dumps({"disableAllHooks": True}),
        ]  # fmt: skip
        r = subprocess.run(sb.command(argv), capture_output=True, text=True, timeout=600)
    try:
        out: dict[str, Any] = json.loads(r.stdout)
    except ValueError:
        return {"error": f"exit {r.returncode}: {r.stderr[-500:]}"}
    return out


def main() -> None:
    if FAMILY != "longmemeval":
        raise SystemExit("BEAM runs use beam_grade.py")
    parser = argparse.ArgumentParser()
    parser.add_argument("--run", required=True)
    parser.add_argument("--judge-model", default="claude-opus-5-5")
    parser.add_argument("--judge-effort", default="medium")
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--regrade", action="store_true")
    args = parser.parse_args()

    run_dir = RUNS_DIR / args.run
    results = sorted(run_dir.glob("*/*/result.json"))
    records = [read_json(p) for p in results]
    items = items_by_id(sorted({r["question_id"] for r in records}))
    token = oauth_token()
    todo = [
        (p, r)
        for p, r in zip(results, records, strict=True)
        if args.regrade or not (p.parent / "grade.json").exists()
    ]
    print(f"{len(todo)} answers to grade", flush=True)

    def grade(path: Path, record: dict[str, Any]) -> None:
        item = items[record["question_id"]]
        grade: dict[str, Any] = {"judge_model": args.judge_model, "judge_effort": args.judge_effort}
        if record["status"] != "done" or not record.get("hypothesis"):
            grade |= {"passed": False, "verdict_raw": None, "reason": f"run {record['status']}"}
        else:
            out = call_judge(judge_prompt(item, record["hypothesis"]), args, token)
            verdict = str(out.get("result", "")).strip()
            if "error" in out or out.get("is_error") or not verdict:
                grade |= {
                    "passed": None,
                    "verdict_raw": verdict,
                    "reason": out.get("error") or out.get("subtype"),
                }
            else:
                grade |= {"passed": verdict.lower().startswith("yes"), "verdict_raw": verdict,
                          "judge_cost_usd": out.get("total_cost_usd")}  # fmt: skip
        write_json(path.parent / "grade.json", grade)
        print(
            f"{record['arm']} {record['question_id']}: {grade['passed']} ({grade['verdict_raw']})",
            flush=True,
        )

    with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        for f in [pool.submit(grade, p, r) for p, r in todo]:
            f.result()
    ungraded = [p for p in results if read_json(p.parent / "grade.json").get("passed") is None]
    if ungraded:
        raise SystemExit(f"{len(ungraded)} answers have no verdict; run again to retry them")


if __name__ == "__main__":
    main()
