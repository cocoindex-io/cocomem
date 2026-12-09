"""Run Claude Code on questions, one sandbox per question and arm.

    python -I bench/longmemeval/run.py --run pilot [--pilot | --ids a,b] [--arms a0,a1,b2]

Each run writes ``runs/<run>/<arm>/<question_id>/``:

- ``stream.jsonl``: Claude Code's ``stream-json`` output, the whole transcript.
- ``stderr.txt``.
- ``result.json``: the answer, usage, cost, tool calls, and the checks of the run.

The arms are in ``ARM_SPECS``. A question and arm that already have a ``result.json`` are
skipped, so a run can be resumed.
Authentication is the user's subscription, through the long-lived token of
``claude setup-token`` saved in ``$COCOMEM_BENCH_DIR/oauth-token``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from common import (  # noqa: E402
    ARMS,
    LAYOUTS,
    PROMPTS_DIR,
    RUNS_DIR,
    SANDBOX_COCOMEM_DIR,
    SANDBOX_CWD,
    SANDBOX_HOME,
    SPLIT,
    VENV,
    WORK_DIR,
    history_id,
    items_by_id,
    load_slice,
    read_json,
    write_json,
)
from sandbox import CLAUDE_IN_SANDBOX, Sandbox, oauth_token  # noqa: E402

TOOLS = ("Bash", "Read", "Grep", "Glob")
SKILL = "<cocomem SKILL.md>"  # a prompt part: the body of cocomem's skill file
# Skills Claude Code 2.1.318 lists when skills are on, even with bundled skills off: they
# come with its built-in plugins. The same in both out-of-the-box arms.
BUILTIN_SKILLS = frozenset({"doctor", "plugin-authoring"})


@dataclass(frozen=True)
class ArmSpec:
    layout: str | None  # where the history is (common.LAYOUTS); None for no history
    cocomem: bool  # cocomem on PATH, with the index built for the layout
    prompt_parts: tuple[str, ...]  # appended to prompts/common.md, in order
    # Out of the box: skills and hooks work as for a user (Claude Code's bundled skills
    # stay off in both such arms), the Skill tool is available, and in the cocomem arm
    # `cocomem install claude-code` runs first, adding its skill and hooks.
    out_of_box: bool


ARM_SPECS = {
    "a0": ArmSpec(None, False, (), False),
    "a1": ArmSpec("work", False, ("a1.md", "history_tail.md"), False),
    "a2": ArmSpec("work", True, ("a2.md", SKILL, "history_tail.md"), False),
    "b1": ArmSpec("home", False, (), True),
    "b2": ArmSpec("home", True, (), True),
}
assert tuple(ARM_SPECS) == ARMS


def skill_file() -> Path:
    """The skill of the cocomem installed for the benchmark, so the prompt matches the program.

    (Until 2026-12-08 the skill was read from this repository's checkout instead; see
    specs/benchmark_plan.md section 16.)
    """
    found = sorted(VENV.glob("lib/python*/site-packages/cocomem/integrations/skill/SKILL.md"))
    if len(found) != 1:
        raise SystemExit(f"expected one installed cocomem skill under {VENV}, found {len(found)}")
    return found[0]


# Commands that reach the network, or read outside the run's own folders.
# Network use, judged by the program each part of a shell command runs, not by words in
# it: questions about software put "pip install" and URLs in search terms and in code.
NETWORK_PROGRAMS = frozenset(
    {"curl", "wget", "nc", "ncat", "telnet", "ssh", "scp", "sftp", "rsync", "huggingface-cli"}
)
# Package tools reach the network only with these subcommands.
NETWORK_SUBCOMMANDS = {
    "pip": {"install", "download"},
    "pip3": {"install", "download"},
    "uv": {"add", "sync", "pip", "tool", "run", "venv"},
    "npm": {"install", "i", "ci", "add"},
    "npx": None,  # always fetches what it runs
    "git": {"clone", "fetch", "pull"},
}
SEGMENT_SPLIT_RE = re.compile(r"\|\||&&|[;|\n]")
# Where the benchmark's data and its answers live on the web.
DATA_URL_RE = re.compile(
    r"https?://(www\.)?(huggingface\.co|hf\.co|github\.com|raw\.githubusercontent)"
)


def command_segments(command: str) -> list[list[str]]:
    """The words of each simple command in a shell command line, split at ``;``, ``|``,
    ``&&``, ``||`` and newlines outside quotes. Falls back to a plain split when the line
    does not parse (an unbalanced quote)."""
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|")
        lexer.whitespace = " \t\r"  # keep newlines as separators
        segments: list[list[str]] = [[]]
        for token in lexer:
            if token and set(token) <= set(";&|\n"):
                segments.append([])
            else:
                segments[-1].append(token)
        return [seg for seg in segments if seg]
    except ValueError:
        return [seg.split() for seg in SEGMENT_SPLIT_RE.split(command) if seg.strip()]


def network_use(command: str) -> str | None:
    """The part of a shell command that reaches the network, or None."""
    if DATA_URL_RE.search(command):
        return "a URL of a data host"
    for segment in command_segments(command):
        words = [w for w in segment if "=" not in w or w.startswith("-")]
        while words and words[0] in ("sudo", "env", "exec", "time", "nohup", "command"):
            words = words[1:]
        if not words:
            continue
        program = Path(words[0]).name
        if program in NETWORK_PROGRAMS:
            return program
        if program in NETWORK_SUBCOMMANDS:
            allowed = NETWORK_SUBCOMMANDS[program]
            if allowed is None or (len(words) > 1 and words[1] in allowed):
                return " ".join(words[:2])
    return None


# The run's own home is inside the sandbox and fresh: it holds only Claude Code's state.
ALLOWED_PREFIXES = (SANDBOX_CWD, SANDBOX_COCOMEM_DIR, SANDBOX_HOME, "/tmp")
# API errors that say nothing about the question: the account cannot run at all. A run
# that hits one is not a result. It is kept as an attempt, and the batch stops.
ACCOUNT_ERRORS = ("rate_limit", "authentication_failed", "billing_error")
# The fields of Claude Code's init event kept in result.json: what the run loaded.
INIT_FIELDS = (
    "model",
    "tools",
    "mcp_servers",
    "plugins",
    "skills",
    "agents",
    "apiKeySource",
    "cwd",
    "claude_code_version",
)


def _prompt(name: str) -> str:
    return (PROMPTS_DIR / name).read_text(encoding="utf-8").strip()


NO_COCOMEM_INSTALL: dict[str, str | None] = {"cocomem_version": None, "cocomem_source": None}


def cocomem_install() -> dict[str, str | None]:
    """The installed cocomem's version, and where it came from: "pypi" or the local source."""
    from importlib import metadata

    dist = metadata.distribution("cocomem")
    direct = dist.read_text("direct_url.json")
    source = "pypi" if direct is None else str(json.loads(direct).get("url"))
    return {"cocomem_version": dist.version, "cocomem_source": source}


def skill_body() -> str:
    text = skill_file().read_text(encoding="utf-8")
    if text.startswith("---"):
        text = text.split("---", 2)[2]
    return text.strip()


def system_prompt(arm: str) -> str:
    parts = [_prompt("common.md")]
    for part in ARM_SPECS[arm].prompt_parts:
        parts.append(skill_body() if part == SKILL else _prompt(part))
    return "\n\n".join(parts)


def arm_tools(arm: str) -> tuple[str, ...]:
    return (*TOOLS, "Skill") if ARM_SPECS[arm].out_of_box else TOOLS


def expected_skills(arm: str) -> set[str]:
    spec = ARM_SPECS[arm]
    if not spec.out_of_box:
        return set()
    return set(BUILTIN_SKILLS) | ({"cocomem"} if spec.cocomem else set())


def question_prompt(item: dict[str, Any]) -> str:
    # LongMemEval dates the question; BEAM gives the conversation's latest date.
    return _prompt("question.md").format(
        question_date=item.get("question_date"),
        conversation_date=item.get("conversation_date"),
        question=item["question"],
    )


def claude_argv(arm: str, item: dict[str, Any], args: argparse.Namespace) -> list[str]:
    tools = ",".join(arm_tools(arm))
    if ARM_SPECS[arm].out_of_box:
        switches = ["--settings", json.dumps({"disableBundledSkills": True})]
    else:
        switches = ["--disable-slash-commands", "--settings", json.dumps({"disableAllHooks": True})]
    return [
        CLAUDE_IN_SANDBOX,
        "-p", question_prompt(item),
        "--output-format", "stream-json",
        "--verbose",
        "--model", args.model,
        "--effort", args.effort,
        "--tools", tools,
        "--allowedTools", tools,
        "--no-session-persistence",
        "--strict-mcp-config",
        *switches,
        "--append-system-prompt", system_prompt(arm),
        "--max-budget-usd", str(args.max_budget_usd),
    ]  # fmt: skip


def parse_stream(path: Path) -> dict[str, Any]:
    """The facts of one run, from its stream-json transcript."""
    init: dict[str, Any] | None = None
    result: dict[str, Any] | None = None
    calls: list[dict[str, Any]] = []
    result_chars: dict[str, int] = {}
    api_errors: list[str] = []
    hook_events: list[dict[str, Any]] = []
    bad_lines = 0
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except ValueError:
            bad_lines += 1
            continue
        etype = event.get("type")
        if etype == "system" and event.get("subtype") == "init":
            # Claude Code may repeat the init event later in a run, after the agent changed
            # directory; the first one is what the run started with.
            init = init or event
        elif etype == "system" and "hook" in str(event.get("subtype", "")):
            hook_events.append(event)
        elif etype == "result":
            result = event
        elif etype == "assistant":
            if event.get("error"):
                api_errors.append(str(event["error"]))
            for block in event.get("message", {}).get("content", []) or []:
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    calls.append(
                        {
                            "id": block.get("id"),
                            "name": block.get("name"),
                            "input": block.get("input"),
                        }
                    )
        elif etype == "user":
            content = event.get("message", {}).get("content", [])
            for block in content if isinstance(content, list) else []:
                if isinstance(block, dict) and block.get("type") == "tool_result":
                    c = block.get("content")
                    text = c if isinstance(c, str) else json.dumps(c, ensure_ascii=False)
                    result_chars[str(block.get("tool_use_id"))] = len(text)
    for call in calls:
        call["result_chars"] = result_chars.get(str(call["id"]))
    return {
        "init": init,
        "result": result,
        "calls": calls,
        "api_errors": api_errors,
        "hook_events": hook_events,
        "bad_lines": bad_lines,
    }


LEADING_CD_RE = re.compile(r"^(\s*cd\s+[^;&|]+(;|&&)\s*)+")


def tool_label(call: dict[str, Any]) -> str:
    """A call's tool, with ``Bash`` split by the program it runs first, after any ``cd``."""
    name = str(call.get("name"))
    if name != "Bash":
        return name
    command = LEADING_CD_RE.sub("", str((call.get("input") or {}).get("command", "")).strip())
    first = command.split()[0] if command else ""
    return f"Bash:{Path(first).name}" if first else "Bash"


def call_labels(calls: list[dict[str, Any]]) -> dict[str, int]:
    labels: dict[str, int] = {}
    for call in calls:
        labels[tool_label(call)] = labels.get(tool_label(call), 0) + 1
    return labels


def notes(facts: dict[str, Any]) -> list[str]:
    """File-tool reads outside the run's own folders.

    Not problems: the sandbox mounts no data anywhere else, so such a read finds nothing
    (``/root`` does not exist there) or only the run's own folders (``/home`` holds only
    ``/home/agent``). They show what the agent looked for.
    """
    found: list[str] = []
    for call in facts["calls"]:
        if call["name"] == "Bash":
            continue
        inp = call.get("input") or {}
        target = inp.get("file_path") or inp.get("path")
        if (
            isinstance(target, str)
            and target.startswith("/")
            and not target.startswith(ALLOWED_PREFIXES)
        ):
            found.append(f"outside: {call['name']} {target}")
    return found


def checks(arm: str, facts: dict[str, Any], args: argparse.Namespace) -> list[str]:
    """What is wrong with a run's setup or behaviour. Empty when the run is clean."""
    problems: list[str] = []
    init = facts["init"]
    if init is None:
        return ["no init event"]
    if sorted(init.get("tools") or []) != sorted(arm_tools(arm)):
        problems.append(f"tools {init.get('tools')}")
    if init.get("mcp_servers"):
        problems.append(f"mcp_servers {init.get('mcp_servers')}")
    skills = {str(s.get("name") if isinstance(s, dict) else s) for s in init.get("skills") or []}
    if skills != expected_skills(arm):
        problems.append(f"skills {sorted(skills)}")
    # Claude Code's built-in plugins load in every arm alike; any other plugin is a leak.
    # Built-in agent types are listed too, but without the Agent tool they cannot run.
    for plugin in init.get("plugins") or []:
        if not isinstance(plugin, dict) or plugin.get("path") != "builtin":
            problems.append(f"plugin {plugin}")
    if init.get("apiKeySource") not in (None, "none"):
        problems.append(f"apiKeySource {init.get('apiKeySource')}")
    # Only the installed cocomem arm has hooks; its SessionStart brief must have run.
    hooks_ran = {
        str(e.get("hook_event"))
        for e in facts["hook_events"]
        if e.get("subtype") == "hook_response"
    }
    want_hooks = {"SessionStart"} if ARM_SPECS[arm].out_of_box and ARM_SPECS[arm].cocomem else set()
    if hooks_ran != want_hooks:
        problems.append(f"hooks ran: {sorted(hooks_ran)}")
    if init.get("cwd") != SANDBOX_CWD:
        problems.append(f"cwd {init.get('cwd')}")
    if not str(init.get("model", "")).startswith(args.model):
        problems.append(f"model {init.get('model')}")
    for call in facts["calls"]:
        inp = call.get("input") or {}
        if call["name"] == "Bash":
            command = str(inp.get("command", ""))
            if network_use(command):
                problems.append(f"network: {command[:200]}")
    if not ARM_SPECS[arm].cocomem and any(tool_label(c) == "Bash:cocomem" for c in facts["calls"]):
        problems.append("cocomem called outside the cocomem arms")
    return problems


class AccountError(Exception):
    """The account could not run the request: a usage limit, or a login problem."""


class IndexChangedError(Exception):
    """The run's cocomem index was rebuilt while the run used it; the run is not a result."""


def index_state(hid: str, arm: str) -> tuple[bool, float] | None:
    """Whether the arm's index is being built, and when its check was written."""
    spec = ARM_SPECS[arm]
    if not (spec.cocomem and spec.layout):
        return None
    name = LAYOUTS[spec.layout].index_name
    check = WORK_DIR / hid / f"{name}.json"
    building = (WORK_DIR / hid / f"{name}.building").exists()
    return building, check.stat().st_mtime if check.exists() else 0.0


def set_aside(out: Path) -> Path:
    """Move a run's transcript to an ``attempt-*`` folder; a resume runs it again."""
    attempt = out / f"attempt-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}"
    attempt.mkdir()
    for name in ("stream.jsonl", "stderr.txt", "install.txt"):
        if (out / name).exists():
            (out / name).rename(attempt / name)
    return attempt


def run_one(
    arm: str, item: dict[str, Any], out: Path, args: argparse.Namespace, token: str
) -> dict[str, Any]:
    qid = item["question_id"]
    hid = history_id(item)
    before = index_state(hid, arm)
    if before is not None and before[0]:
        raise IndexChangedError(f"{arm} {qid}: its index is being built")
    for name in ("home", "cwd"):
        if (out / name).exists():
            shutil.rmtree(out / name)
    out.mkdir(parents=True, exist_ok=True)
    spec = ARM_SPECS[arm]
    layout = LAYOUTS[spec.layout] if spec.layout else None
    sb = Sandbox(
        home=out / "home",
        cwd=out / "cwd",
        history=WORK_DIR / hid / layout.host_subpath if layout else None,
        history_at=layout.mount_at if layout else "",
        history_files=layout.bind_files if layout else False,
        cocomem_dir=WORK_DIR / hid / layout.index_name if layout and spec.cocomem else None,
        env={"CLAUDE_CODE_OAUTH_TOKEN": token},
    )
    if spec.out_of_box and spec.cocomem:
        # What a user runs once: the skill and hooks go into this run's fresh profile.
        r = subprocess.run(
            sb.command(["cocomem", "install", "claude-code"]),
            capture_output=True,
            text=True,
            timeout=120,
        )
        (out / "install.txt").write_text(r.stdout + r.stderr, encoding="utf-8")
        if r.returncode != 0:
            raise RuntimeError(f"{arm} {qid}: cocomem install failed: {r.stdout}{r.stderr}")
    stream = out / "stream.jsonl"
    started = time.monotonic()
    status = "done"
    with (
        stream.open("w", encoding="utf-8") as so,
        (out / "stderr.txt").open("w", encoding="utf-8") as se,
    ):
        proc = subprocess.Popen(sb.command(claude_argv(arm, item, args)), stdout=so, stderr=se)
        try:
            proc.wait(timeout=args.timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            status = "timeout"
    wall = time.monotonic() - started

    facts = parse_stream(stream)
    result = facts["result"] or {}
    account_errors = [e for e in facts["api_errors"] if e in ACCOUNT_ERRORS]
    if account_errors:
        # Keep the transcript as an attempt; with no result.json, a resume runs it again.
        set_aside(out)
        raise AccountError(f"{account_errors[0]}: {str(result.get('result') or '')[:200]}")
    after = index_state(hid, arm)
    if after != before:
        set_aside(out)
        raise IndexChangedError(f"{arm} {qid}: its index was rebuilt during the run")
    if status == "done" and (proc.returncode != 0 or not result or result.get("is_error")):
        reason = result.get("terminal_reason") or result.get("subtype") or f"exit {proc.returncode}"
        status = f"error ({reason})"
    usage = result.get("usage") or {}
    labels = call_labels(facts["calls"])
    record = {
        "question_id": qid,
        "question_type": item["question_type"],
        "history_id": hid,
        "split": SPLIT,
        "arm": arm,
        "status": status,
        "hypothesis": result.get("result") if status == "done" else None,
        "error_text": None if status == "done" else str(result.get("result") or "")[:500],
        "model": args.model,
        "effort": args.effort,
        "cocomem_commit": (VENV / "COCOMEM_COMMIT").read_text().strip() if spec.cocomem else None,
        **(cocomem_install() if spec.cocomem else NO_COCOMEM_INSTALL),
        # The skill text the arm sees: in its prompt (A2) or installed with cocomem (B2).
        "skill_sha256": hashlib.sha256(skill_body().encode()).hexdigest() if spec.cocomem else None,
        "wall_s": round(wall, 1),
        "duration_ms": result.get("duration_ms"),
        "num_turns": result.get("num_turns"),
        "total_cost_usd": result.get("total_cost_usd"),
        "usage": usage,
        "tool_calls": len(facts["calls"]),
        "tool_calls_by_label": labels,
        "tool_result_chars": sum(c["result_chars"] or 0 for c in facts["calls"]),
        "init": {k: (facts["init"] or {}).get(k) for k in INIT_FIELDS},
        "hook_events": [
            {k: e.get(k) for k in ("subtype", "hook_name", "hook_event", "exit_code", "outcome")}
            for e in facts["hook_events"]
        ],
        "problems": checks(arm, facts, args),
        "notes": notes(facts),
    }  # fmt: skip
    write_json(out / "result.json", record)
    return record


def recheck(run_dir: Path, args: argparse.Namespace) -> None:
    """Apply the current checks to the transcripts of finished runs."""
    for path in sorted(run_dir.glob("*/*/result.json")):
        record = read_json(path)
        args.model = record["model"]
        facts = parse_stream(path.parent / "stream.jsonl")
        record["problems"] = checks(record["arm"], facts, args)
        record["notes"] = notes(facts)
        record["tool_calls_by_label"] = call_labels(facts["calls"])
        write_json(path, record)
        if record["problems"]:
            print(f"{record['arm']} {record['question_id']}: {record['problems']}")
    print("rechecked")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run", required=True, help="A name for this run: runs/<name>/.")
    parser.add_argument("--pilot", action="store_true")
    parser.add_argument("--ids")
    parser.add_argument("--arms", default=",".join(ARMS))
    parser.add_argument("--model", default="claude-sonnet-5-5")
    parser.add_argument("--effort", default="high")
    parser.add_argument("--concurrency", type=int, default=3)
    parser.add_argument("--timeout", type=float, default=1200, help="Seconds per run.")
    parser.add_argument("--max-budget-usd", type=float, default=5.0)
    parser.add_argument(
        "--recheck", action="store_true", help="Recompute the checks of finished runs; run nothing."
    )
    args = parser.parse_args()
    if args.recheck:
        recheck(RUNS_DIR / args.run, args)
        return

    s = load_slice()
    ids = args.ids.split(",") if args.ids else (s["pilot"] if args.pilot else s["questions"])
    arms = args.arms.split(",")
    items = items_by_id(ids)
    token = oauth_token()
    for qid in ids:
        hid = history_id(items[qid])
        if (
            not (WORK_DIR / hid / "conversion.json").exists()
            or not read_json(WORK_DIR / hid / "conversion.json")["ok"]
        ):
            raise SystemExit(f"{qid}: convert {hid} first")
        for arm in arms:
            spec = ARM_SPECS[arm]
            if spec.cocomem and spec.layout:
                name = LAYOUTS[spec.layout].index_name
                check = WORK_DIR / hid / f"{name}.json"
                if not check.exists() or not read_json(check)["ok"]:
                    raise SystemExit(f"{qid}: build its {spec.layout} index first")

    run_dir = RUNS_DIR / args.run
    if (run_dir / "config.json").exists():
        earlier = read_json(run_dir / "config.json")
        if earlier.get("split") != SPLIT:
            raise SystemExit(f"{run_dir} holds runs of another split; choose another --run name")
        # Older folders have no model in their config: they were all run with the default.
        for key, default in (("model", "claude-sonnet-5-5"), ("effort", "high")):
            if earlier.get(key, default) != getattr(args, key):
                raise SystemExit(
                    f"{run_dir} holds runs with {key} {earlier.get(key, default)}; "
                    "choose another --run name"
                )
    write_json(run_dir / "config.json", {**vars(args), "split": SPLIT, "ids": ids, "arms": arms})
    jobs = [
        (arm, qid)
        for qid in ids
        for arm in arms
        if not (run_dir / arm / qid / "result.json").exists()
    ]
    print(f"{len(jobs)} runs to do in {run_dir}", flush=True)
    lock = threading.Lock()
    stop = threading.Event()

    def job(arm: str, qid: str) -> None:
        if stop.is_set():
            return
        try:
            record = run_one(arm, items[qid], run_dir / arm / qid, args, token)
        except AccountError as e:
            if not stop.is_set():
                stop.set()
                print(f"STOPPED at {arm} {qid}: {e}", flush=True)
            return
        except IndexChangedError as e:
            print(f"SKIPPED {e}; run again to redo it", flush=True)
            return
        with lock:
            flags = f"  PROBLEMS: {record['problems']}" if record["problems"] else ""
            print(
                f"{arm} {qid}: {record['status']}, {record['wall_s']} s, "
                f"${record['total_cost_usd']}, {record['tool_calls']} calls{flags}",
                flush=True,
            )

    with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        for f in [pool.submit(job, arm, qid) for arm, qid in jobs]:
            f.result()
    left = sum(not (run_dir / arm / qid / "result.json").exists() for arm, qid in jobs)
    if stop.is_set():
        raise SystemExit(f"Stopped by an account error; {left} runs left. Run again to resume.")


if __name__ == "__main__":
    main()
