"""Paths, constants and small helpers shared by the LongMemEval scripts.

Scripts here read a downloaded dataset, so they run with ``python -I``. ``-I`` leaves the
script's own folder off ``sys.path``, so each script adds this folder itself.
"""

from __future__ import annotations

import json
import os
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
BENCH_DIR = Path(os.environ.get("COCOMEM_BENCH_DIR", Path.home() / "cocomem-bench"))


@dataclass(frozen=True)
class Split:
    """One dataset split: a LongMemEval V1 size, or a BEAM size."""

    # Under data/. LongMemEval: from huggingface.co/datasets/xiaowu0162/longmemeval-cleaned.
    file: str
    sha256: str  # of ``file``; BEAM's parquet files are checked by beam_extract.py
    work: str  # the work folder under BENCH_DIR
    family: str = "longmemeval"  # or "beam" (specs/beam_plan.md)


SPLITS = {
    # About 48 sessions (115K tokens) of history per question.
    "s": Split(
        "longmemeval_s_cleaned.json",
        "d6f21ea9d60a0d56f34a05b609c79c88a451d2ae03597821ea3d5a9678c3a442",
        "work",
    ),
    # About ten times the history per question (1.5M tokens).
    "m": Split(
        "longmemeval_m_cleaned.json",
        "9d79e5524794a2e6900a3aa9cb7d9152c5a3e8319c9a87c25494ba1eacee495f",
        "work-m",
    ),
    # BEAM: one long conversation per history, 20 questions on each (specs/beam_plan.md).
    "beam-1m": Split("beam", "", "work-beam-1m", family="beam"),
    "beam-10m": Split("beam", "", "work-beam-10m", family="beam"),
}
# Every script works on one split, chosen with COCOMEM_BENCH_SPLIT (default s).
SPLIT = os.environ.get("COCOMEM_BENCH_SPLIT", "s")
if SPLIT not in SPLITS:
    raise SystemExit(f"COCOMEM_BENCH_SPLIT must be one of {sorted(SPLITS)}, not {SPLIT!r}")
FAMILY = SPLITS[SPLIT].family
DATASET = BENCH_DIR / "data" / SPLITS[SPLIT].file
DATASET_SHA256 = SPLITS[SPLIT].sha256
# The slice's questions, one file each, written by extract_items.py. Loading the M file
# whole takes a minute and many GB, so the scripts read these when they exist.
ITEMS_DIR = BENCH_DIR / "data" / f"items-{SPLIT}"
WORK_DIR = BENCH_DIR / SPLITS[SPLIT].work
# BEAM only: each history's messages in order, written by beam_extract.py.
CONVERSATIONS_DIR = BENCH_DIR / "data" / f"conversations-{SPLIT}"
RUNS_DIR = BENCH_DIR / "runs"
VENV = BENCH_DIR / "venv"
TOKEN_FILE = BENCH_DIR / "oauth-token"
SLICE_FILE = HERE / ("slice-beam.json" if FAMILY == "beam" else "slice.json")
PROMPTS_DIR = HERE / "prompts" / "beam" if FAMILY == "beam" else HERE / "prompts"

# a0 no history; a1 raw files, a2 cocomem, both named in the prompt; b1 raw files and
# b2 cocomem installed, both out of the box. See run.ARM_SPECS.
ARMS = ("a0", "a1", "a2", "b1", "b2")
# Inside the sandbox every question sees the same paths.
SANDBOX_CWD = "/work"
SANDBOX_HOME = "/home/agent"
SANDBOX_COCOMEM_DIR = "/cocomem"
HISTORY_REL = "history/projects"
# Claude Code's folder name for a working directory: every character that is not a
# letter or digit becomes "-".
CWD_SLUG = "-work"


@dataclass(frozen=True)
class Layout:
    """Where an arm finds the question's history, and the cocomem index built for it."""

    host_subpath: str  # under work/<question_id>/
    mount_at: str  # inside the sandbox
    source_root: str  # the cocomem source: a Claude Code ``projects`` folder
    index_name: str  # the index folder under work/<question_id>/
    # Mount each session file read-only on its own, in a writable folder, instead of the
    # whole folder read-only. Needed where Claude Code writes into that folder itself.
    bind_files: bool = False


LAYOUTS = {
    # Next to the agent, named in its prompt.
    "work": Layout(
        "history", f"{SANDBOX_CWD}/history", f"{SANDBOX_CWD}/history/projects", "cocomem"
    ),
    # Where Claude Code keeps its own sessions for /work. Nothing in the prompt names it.
    # Claude Code saves large tool outputs to <this folder>/<session>/tool-results/, so the
    # folder stays writable and only the session files are read-only.
    "home": Layout(
        f"history/projects/{CWD_SLUG}",
        f"{SANDBOX_HOME}/.claude/projects/{CWD_SLUG}",
        f"{SANDBOX_HOME}/.claude/projects",
        "cocomem-home",
        bind_files=True,
    ),
}

# A fixed namespace, so the same question always gets the same session ids.
SESSION_NAMESPACE = uuid.UUID("6f1d3c52-0b0e-4c55-9a43-7f3f6f0f5a11")


def history_id(item: dict[str, Any]) -> str:
    """The history a question is asked on. LongMemEval gives each question its own;
    a BEAM conversation is the history of all 20 of its questions."""
    return str(item.get("history_id") or item["question_id"])


def load_dataset() -> list[dict[str, Any]]:
    if FAMILY != "longmemeval":
        raise SystemExit("BEAM scripts read the items written by beam_extract.py")
    with DATASET.open(encoding="utf-8") as f:
        data: list[dict[str, Any]] = json.load(f)
    return data


def items_by_id(ids: list[str]) -> dict[str, dict[str, Any]]:
    wanted = set(ids)
    if all((ITEMS_DIR / f"{q}.json").is_file() for q in wanted):
        return {q: read_json(ITEMS_DIR / f"{q}.json") for q in wanted}
    found = {item["question_id"]: item for item in load_dataset() if item["question_id"] in wanted}
    missing = wanted - found.keys()
    if missing:
        raise SystemExit(f"not in the dataset: {sorted(missing)}")
    return found


def load_slice() -> dict[str, Any]:
    """The slice of the current split: ``questions`` and ``pilot``, lists of question ids."""
    data: dict[str, Any] = json.loads(SLICE_FILE.read_text(encoding="utf-8"))
    if FAMILY == "beam":
        split_slice: dict[str, Any] = data[SPLIT]
        return split_slice
    return data


def session_uuid(question_id: str, index: int, haystack_session_id: str) -> str:
    # The index is part of the name: 13 questions repeat a haystack session id.
    return str(uuid.uuid5(SESSION_NAMESPACE, f"{question_id}/{index}/{haystack_session_id}"))


def parse_lme_date(text: str) -> datetime:
    """``2023/05/20 (Sat) 02:21`` as a UTC time. The dataset gives no zone."""
    return datetime.strptime(text, "%Y/%m/%d (%a) %H:%M").replace(tzinfo=UTC)


def iso(t: datetime) -> str:
    return t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def turn_time(session_start: datetime, turn_index: int) -> datetime:
    return session_start + timedelta(seconds=turn_index)


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))
