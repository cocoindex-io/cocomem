"""Build session files in code, with the structure in specs/session_formats.md.

Each ``claude_*`` and ``codex_*`` function returns one record: a dict that becomes one
line of a session file. ``write_jsonl``, ``append_jsonl`` and ``write_zst`` put records in
a file; a ``str`` among the records is written as a raw line, for lines that are not JSON.
All content is invented.

    records = [
        claude_user("Why is the retry test flaky?"),
        claude_assistant([claude_tool_use("Bash", {"command": "pytest -q"}, id="t1")]),
        claude_tool_result("t1", "1 failed", is_error=True),
        claude_assistant("It fails because of a race."),
    ]
    write_jsonl(claude_session_path(root, session_id), records)
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from collections.abc import Iterable, Mapping
from pathlib import Path, PurePath
from typing import Any

import zstandard

from cocomem.adapters import adapter_for
from cocomem.model import Checkout, RawSession, SessionRows
from cocomem.normalize import normalize
from cocomem.settings import SourceSpec

Record = dict[str, Any]

DEFAULT_TS = "2026-01-02T10:00:00.000Z"
DEFAULT_CWD = "/home/dev/src/widgets"
DEFAULT_BRANCH = "main"
DEFAULT_CLAUDE_MODEL = "claude-test-1"
DEFAULT_CODEX_MODEL = "gpt-test-1"
CLAUDE_SESSION_ID = "11111111-2222-4333-8444-555555555555"
CODEX_SESSION_ID = "0199aaaa-bbbb-7ccc-8ddd-eeeeeeeeeeee"


class Clock:
    """Timestamps one second apart, for records that must be in order.

    clock = Clock(); claude_user("hi", ts=clock())
    """

    def __init__(self, start: str = "2026-01-02T10:00:00") -> None:
        date, _, time = start.partition("T")
        hours, minutes, seconds = (int(part) for part in time.split(":"))
        self._date = date
        self._seconds = hours * 3600 + minutes * 60 + seconds

    def __call__(self, step: int = 1) -> str:
        now = self._seconds
        self._seconds += step
        return f"{self._date}T{now // 3600:02d}:{now // 60 % 60:02d}:{now % 60:02d}.000Z"


def stable_id(*parts: object) -> str:
    """A hex id derived from the content it names, so a built file is the same every time."""
    return hashlib.sha256(json.dumps(parts, default=str).encode("utf-8")).hexdigest()


# --- files -------------------------------------------------------------------------------


def to_bytes(records: Iterable[Record | str]) -> bytes:
    """The bytes of a session file: one line for each record, each ended by a newline."""
    lines = [r if isinstance(r, str) else json.dumps(r, ensure_ascii=False) for r in records]
    return "".join(line + "\n" for line in lines).encode("utf-8")


def write_jsonl(path: Path, records: Iterable[Record | str]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(to_bytes(records))
    return path


def append_jsonl(path: Path, records: Iterable[Record | str]) -> Path:
    with path.open("ab") as f:
        f.write(to_bytes(records))
    return path


def write_zst(path: Path, records: Iterable[Record | str]) -> Path:
    """Write a ``.jsonl.zst`` file. The frame does not record its size, as a stream writer's."""
    path.parent.mkdir(parents=True, exist_ok=True)
    compressor = zstandard.ZstdCompressor().compressobj()
    path.write_bytes(compressor.compress(to_bytes(records)) + compressor.flush())
    return path


def compress_file(path: Path) -> Path:
    """Write ``<path>.zst`` next to a session file, as Codex does for old sessions."""
    target = path.with_name(path.name + ".zst")
    compressor = zstandard.ZstdCompressor().compressobj()
    target.write_bytes(compressor.compress(path.read_bytes()) + compressor.flush())
    return target


def cwd_slug(cwd: str) -> str:
    """The folder name Claude Code gives a working directory."""
    return "".join(c if c.isalnum() else "-" for c in cwd)


def claude_session_path(
    root: Path, session_id: str = CLAUDE_SESSION_ID, *, cwd: str = DEFAULT_CWD
) -> Path:
    """The file of a main session under a ``projects`` root."""
    return root / cwd_slug(cwd) / f"{session_id}.jsonl"


def claude_subagent_path(
    root: Path,
    agent_id: str,
    parent_session_id: str = CLAUDE_SESSION_ID,
    *,
    cwd: str = DEFAULT_CWD,
    workflow: str | None = None,
) -> Path:
    """The file of a subagent transcript under a ``projects`` root."""
    folder = root / cwd_slug(cwd) / parent_session_id / "subagents"
    if workflow is not None:
        folder = folder / "workflows" / workflow
    return folder / f"agent-{agent_id}.jsonl"


def codex_session_path(
    root: Path,
    session_id: str = CODEX_SESSION_ID,
    *,
    date: str = "2026-01-02",
    time: str = "10-00-00",
    archived: bool = False,
    compressed: bool = False,
) -> Path:
    """The file of a session under a Codex home."""
    year, month, day = date.split("-")
    folder = root / ("archived_sessions" if archived else "sessions") / year / month / day
    suffix = ".jsonl.zst" if compressed else ".jsonl"
    return folder / f"rollout-{date}T{time}-{session_id}{suffix}"


# --- Claude Code -------------------------------------------------------------------------


def _claude_common(
    record_type: str,
    *,
    ts: str,
    cwd: str,
    branch: str,
    session_id: str,
    agent_id: str | None,
    fields: Mapping[str, Any],
) -> Record:
    digest = stable_id(record_type, ts, session_id, agent_id, fields)
    record: Record = {
        "type": record_type,
        "uuid": f"{digest[:8]}-{digest[8:12]}-4{digest[13:16]}-8{digest[17:20]}-{digest[20:32]}",
        "parentUuid": None,
        "timestamp": ts,
        "sessionId": session_id,
        "cwd": cwd,
        "gitBranch": branch,
        "version": "9.9.9",
        "isSidechain": agent_id is not None,
        "entrypoint": "cli",
        "userType": "external",
    }
    if agent_id is not None:
        record["agentId"] = agent_id
    record.update(fields)
    return record


def claude_text(text: str) -> Record:
    """A text content block."""
    return {"type": "text", "text": text}


def claude_thinking(text: str = "", signature: str = "c2lnbmF0dXJl") -> Record:
    """A thinking content block of an assistant record."""
    return {"type": "thinking", "thinking": text, "signature": signature}


def claude_tool_use(name: str, input: Mapping[str, Any], id: str | None = None) -> Record:  # noqa: A002
    """A tool_use content block of an assistant record."""
    return {
        "type": "tool_use",
        "id": id or f"toolu_{stable_id(name, input)[:20]}",
        "name": name,
        "input": dict(input),
    }


def claude_image() -> Record:
    """An image content block."""
    return {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "AA"}}


def claude_user(
    content: str | list[Record | str],
    *,
    ts: str = DEFAULT_TS,
    cwd: str = DEFAULT_CWD,
    branch: str = DEFAULT_BRANCH,
    session_id: str = CLAUDE_SESSION_ID,
    agent_id: str | None = None,
    origin: str | None = "human",
    **flags: Any,
) -> Record:
    """A ``user`` record.

    ``content`` is the text, or a list of content blocks (a ``str`` in the list is a text
    block). ``origin`` is the origin kind; None leaves the field out, as in older records.
    ``flags`` are top-level fields: ``isMeta=True``, ``isCompactSummary=True``,
    ``promptSource="typed"``.
    In a subagent transcript, pass ``agent_id`` and the parent's ``session_id``.
    """
    if isinstance(content, list):
        content = [claude_text(item) if isinstance(item, str) else item for item in content]
    fields: Record = {"message": {"role": "user", "content": content}}
    if origin is not None:
        fields["origin"] = {"kind": origin}
    fields.update(flags)
    return _claude_common(
        "user",
        ts=ts,
        cwd=cwd,
        branch=branch,
        session_id=session_id,
        agent_id=agent_id,
        fields=fields,
    )


def claude_assistant(
    blocks: str | list[Record | str],
    *,
    ts: str = DEFAULT_TS,
    model: str = DEFAULT_CLAUDE_MODEL,
    cwd: str = DEFAULT_CWD,
    branch: str = DEFAULT_BRANCH,
    session_id: str = CLAUDE_SESSION_ID,
    agent_id: str | None = None,
    **fields: Any,
) -> Record:
    """An ``assistant`` record. ``blocks`` is the answer text or a list of content blocks."""
    if isinstance(blocks, str):
        blocks = [blocks]
    content = [claude_text(item) if isinstance(item, str) else item for item in blocks]
    has_tool_use = any(block.get("type") == "tool_use" for block in content)
    message = {
        "id": f"msg_{stable_id(ts, content)[:20]}",
        "type": "message",
        "role": "assistant",
        "model": model,
        "content": content,
        "stop_reason": "tool_use" if has_tool_use else "end_turn",
        "usage": {"input_tokens": 10, "output_tokens": 20},
    }
    return _claude_common(
        "assistant",
        ts=ts,
        cwd=cwd,
        branch=branch,
        session_id=session_id,
        agent_id=agent_id,
        fields={"message": message, **fields},
    )


def claude_slash_command(name: str, args: str | None = None) -> str:
    """The text of a ``user`` record for a slash command the user typed: ``/name args``."""
    text = f"<command-name>/{name}</command-name>\n<command-message>{name}</command-message>"
    if args is not None:
        text += f"\n<command-args>{args}</command-args>"
    return text


def claude_bash_edit_diff(files: Iterable[str], changed_files: Iterable[str] = ()) -> Record:
    """The ``bashEditDiff`` of a Bash result: the files the command changed."""
    return {
        "files": [{"filePath": path, "hunks": []} for path in files],
        "moreFiles": 0,
        "changedFiles": list(changed_files),
    }


def claude_tool_result(
    tool_use_id: str,
    content: str | list[Record | str],
    is_error: bool | None = None,
    *,
    ts: str = DEFAULT_TS,
    cwd: str = DEFAULT_CWD,
    branch: str = DEFAULT_BRANCH,
    session_id: str = CLAUDE_SESSION_ID,
    agent_id: str | None = None,
    bash_edit_diff: Record | None = None,
) -> Record:
    """A ``user`` record that holds one tool result.

    ``content`` is the output text or a list of blocks. ``is_error`` None leaves the field
    out, as about a quarter of real results do. ``bash_edit_diff`` is what
    ``claude_bash_edit_diff`` returns, for the result of a Bash call that changed files.
    """
    if isinstance(content, list):
        content = [claude_text(item) if isinstance(item, str) else item for item in content]
    block: Record = {"type": "tool_result", "tool_use_id": tool_use_id, "content": content}
    if is_error is not None:
        block["is_error"] = is_error
    text = content if isinstance(content, str) else ""
    fields: Record = {
        "message": {"role": "user", "content": [block]},
        "toolUseResult": {"stdout": text, "stderr": "", "interrupted": False},
    }
    if bash_edit_diff is not None:
        fields["toolUseResult"]["bashEditDiff"] = bash_edit_diff
    return _claude_common(
        "user",
        ts=ts,
        cwd=cwd,
        branch=branch,
        session_id=session_id,
        agent_id=agent_id,
        fields=fields,
    )


def claude_record(
    record_type: str, *, session_id: str = CLAUDE_SESSION_ID, **fields: Any
) -> Record:
    """A record of any other type: ``claude_record("system", subtype="compact_boundary")``."""
    return {"type": record_type, "sessionId": session_id, **fields}


def claude_custom_title(title: str, *, session_id: str = CLAUDE_SESSION_ID) -> Record:
    return claude_record("custom-title", session_id=session_id, customTitle=title)


def claude_ai_title(title: str, *, session_id: str = CLAUDE_SESSION_ID) -> Record:
    return claude_record("ai-title", session_id=session_id, aiTitle=title)


def claude_agent_name(name: str, *, session_id: str = CLAUDE_SESSION_ID) -> Record:
    return claude_record("agent-name", session_id=session_id, agentName=name)


def claude_pr_link(
    repository: str,
    number: int,
    *,
    ts: str = DEFAULT_TS,
    session_id: str = CLAUDE_SESSION_ID,
) -> Record:
    """A ``pr-link`` record for ``https://github.com/<repository>/pull/<number>``."""
    return claude_record(
        "pr-link",
        session_id=session_id,
        prNumber=number,
        prUrl=f"https://github.com/{repository}/pull/{number}",
        prRepository=repository,
        timestamp=ts,
    )


def claude_api_request(repeats: Record, *, session_id: str = CLAUDE_SESSION_ID) -> Record:
    """An ``api-request-blob`` record that repeats the message of another record."""
    return claude_record(
        "api-request-blob",
        session_id=session_id,
        timestamp=repeats.get("timestamp", DEFAULT_TS),
        message=repeats.get("message"),
        messages=[repeats.get("message")],
    )


# --- Codex -------------------------------------------------------------------------------


def codex_line(record_type: str, payload: Mapping[str, Any], *, ts: str = DEFAULT_TS) -> Record:
    """One line of a Codex session file: ``{timestamp, type, payload}``."""
    return {"timestamp": ts, "type": record_type, "payload": dict(payload)}


def codex_session_meta(
    session_id: str = CODEX_SESSION_ID,
    *,
    ts: str = DEFAULT_TS,
    cwd: str = DEFAULT_CWD,
    branch: str | None = DEFAULT_BRANCH,
    repo_url: str | None = None,
    parent_thread_id: str | None = None,
    **fields: Any,
) -> Record:
    """The ``session_meta`` header. ``git`` is left out when there is no branch and no URL.

    ``fields`` are other payload fields: ``thread_source="user"``, ``agent_nickname="scout"``.
    """
    payload: Record = {
        "id": session_id,
        "timestamp": ts,
        "cwd": cwd,
        "originator": "codex_cli_rs",
        "cli_version": "9.9.9",
    }
    if branch is not None or repo_url is not None:
        git: Record = {"commit_hash": "9fceb02d0ae598e95dc970b74767f19372d61af8"}
        if branch is not None:
            git["branch"] = branch
        if repo_url is not None:
            git["repository_url"] = repo_url
        payload["git"] = git
    if parent_thread_id is not None:
        payload["parent_thread_id"] = parent_thread_id
    payload.update(fields)
    return codex_line("session_meta", payload, ts=ts)


def codex_turn_context(
    *, ts: str = DEFAULT_TS, cwd: str = DEFAULT_CWD, model: str = DEFAULT_CODEX_MODEL
) -> Record:
    return codex_line("turn_context", {"cwd": cwd, "model": model}, ts=ts)


def codex_response_item(item_type: str, *, ts: str = DEFAULT_TS, **fields: Any) -> Record:
    """A ``response_item`` line with any payload type."""
    return codex_line("response_item", {"type": item_type, **fields}, ts=ts)


def codex_message(role: str, text: str | list[str], *, ts: str = DEFAULT_TS) -> Record:
    """A message. ``role`` is ``user``, ``assistant`` or ``developer``."""
    texts = [text] if isinstance(text, str) else text
    content_type = "output_text" if role == "assistant" else "input_text"
    content = [{"type": content_type, "text": t} for t in texts]
    return codex_response_item("message", ts=ts, role=role, content=content)


def codex_agent_message(
    author: str,
    recipient: str,
    text: str | list[str],
    *,
    encrypted: bool = False,
    ts: str = DEFAULT_TS,
) -> Record:
    """A message one agent sent to another. ``encrypted`` adds an item with no visible text."""
    texts = [text] if isinstance(text, str) else text
    content: list[Record] = [{"type": "input_text", "text": t} for t in texts]
    if encrypted:
        content.append({"type": "encrypted_content", "encrypted_content": "ZW5jcnlwdGVk"})
    return codex_response_item(
        "agent_message", ts=ts, author=author, recipient=recipient, content=content
    )


def codex_reasoning(*summaries: str, ts: str = DEFAULT_TS) -> Record:
    """A reasoning item with visible summary texts and opaque encrypted content."""
    return codex_response_item(
        "reasoning",
        ts=ts,
        summary=[{"type": "summary_text", "text": s} for s in summaries],
        encrypted_content="ZW5jcnlwdGVk",
    )


def codex_function_call(
    name: str,
    arguments: Mapping[str, Any] | str,
    call_id: str,
    *,
    namespace: str | None = None,
    ts: str = DEFAULT_TS,
) -> Record:
    """A function call. ``arguments`` is stored as a JSON string, as Codex does."""
    encoded = arguments if isinstance(arguments, str) else json.dumps(dict(arguments))
    fields: Record = {"name": name, "arguments": encoded, "call_id": call_id}
    if namespace is not None:
        fields["namespace"] = namespace
    return codex_response_item("function_call", ts=ts, **fields)


def codex_function_output(
    call_id: str, output: str | list[Record], *, ts: str = DEFAULT_TS
) -> Record:
    return codex_response_item("function_call_output", ts=ts, call_id=call_id, output=output)


def codex_custom_tool_call(
    name: str,
    input: str,
    call_id: str,
    *,
    ts: str = DEFAULT_TS,  # noqa: A002
) -> Record:
    """A custom tool call, such as ``exec`` with a script as its input."""
    return codex_response_item("custom_tool_call", ts=ts, name=name, input=input, call_id=call_id)


def codex_custom_tool_output(
    call_id: str, output: str | list[Record], *, ts: str = DEFAULT_TS
) -> Record:
    return codex_response_item("custom_tool_call_output", ts=ts, call_id=call_id, output=output)


def codex_event(event_type: str, *, ts: str = DEFAULT_TS, **fields: Any) -> Record:
    """An ``event_msg`` line with any payload type."""
    return codex_line("event_msg", {"type": event_type, **fields}, ts=ts)


def codex_command(
    cmd: str | list[str],
    exit_code: int = 0,
    *,
    output: str = "",
    cwd: str = DEFAULT_CWD,
    ts: str = DEFAULT_TS,
) -> Record:
    """An ``item_completed`` event of type ``CommandExecution``.

    A ``str`` is wrapped as ``[<shell>, "-lc", <cmd>]``, the form Codex writes.
    """
    command = ["/bin/bash", "-lc", cmd] if isinstance(cmd, str) else cmd
    item = {
        "type": "CommandExecution",
        "id": f"exec-{stable_id(command, ts)[:12]}",
        "process_id": "1",
        "command": command,
        "cwd": cwd,
        "parsed_cmd": [],
        "source": "agent",
        "status": "completed" if exit_code == 0 else "failed",
        "aggregated_output": output,
        "exit_code": exit_code,
        "duration": {"secs": 0, "nanos": 1000},
    }
    return codex_event("item_completed", ts=ts, item=item)


def codex_file_change(
    changes: Mapping[str, str], *, status: str = "completed", ts: str = DEFAULT_TS
) -> Record:
    """An ``item_completed`` event of type ``FileChange``.

    ``changes`` maps an absolute path to its change type: ``add``, ``update`` or ``delete``.
    ``status`` is ``completed`` when the change was applied.
    """
    item = {
        "type": "FileChange",
        "id": f"patch-{stable_id(changes, ts)[:12]}",
        "changes": {path: {"type": change_type} for path, change_type in changes.items()},
        "status": status,
        "stdout": "",
        "stderr": "",
    }
    return codex_event("item_completed", ts=ts, item=item)


# --- git ---------------------------------------------------------------------------------


def git(directory: Path, *args: str) -> str:
    """Run git in a directory, with a fixed identity and no user configuration."""
    result = subprocess.run(
        [
            "git",
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.com",
            "-c",
            "commit.gpgsign=false",
            "-C",
            str(directory),
            *args,
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


def git_repo(path: Path, *, remote: str | None = None) -> Path:
    """Create a git repository with one commit, and a remote named origin when given."""
    path.mkdir(parents=True, exist_ok=True)
    git(path, "init", "--quiet", "--initial-branch=main")
    git(path, "commit", "--quiet", "--allow-empty", "-m", "first commit")
    if remote is not None:
        git(path, "remote", "add", "origin", remote)
    return path


def git_worktree(repo: Path, path: Path, *, branch: str | None = None) -> Path:
    """Add a linked worktree of ``repo`` at ``path``, on a new branch."""
    path.parent.mkdir(parents=True, exist_ok=True)
    git(repo, "worktree", "add", "--quiet", "-b", branch or f"wt-{path.name}", str(path))
    return path


# --- parsing shortcuts -------------------------------------------------------------------

DEFAULT_CHECKOUT = Checkout(
    project_id="github.com/acme/widgets", project_name="widgets", checkout_root=DEFAULT_CWD
)


def default_rel_path(agent: str) -> PurePath:
    """The path, under a source root, of the default session of an agent."""
    root = Path("root")
    path = claude_session_path(root) if agent == "claude-code" else codex_session_path(root)
    return PurePath(path.relative_to(root))


def parse_session(
    agent: str, records: Iterable[Record | str] | bytes, rel_path: PurePath | None = None
) -> RawSession:
    """Parse records, or the bytes of a file, with the adapter of ``agent``."""
    data = records if isinstance(records, bytes) else to_bytes(records)
    return adapter_for(agent).parse(rel_path or default_rel_path(agent), data)


def session_rows(
    agent: str,
    records: Iterable[Record | str] | bytes,
    *,
    rel_path: PurePath | None = None,
    checkout: Checkout = DEFAULT_CHECKOUT,
    source: str = "src",
) -> SessionRows:
    """The rows a session gives: parsed with the adapter of ``agent``, then normalized."""
    rel_path = rel_path or default_rel_path(agent)
    raw = parse_session(agent, records, rel_path)
    spec = SourceSpec(name=source, agent=agent, root="/sources/" + source)
    return normalize(raw, checkout, spec, f"{spec.root}/{rel_path}", rel_path.name.endswith(".zst"))


# --- sample sessions ---------------------------------------------------------------------
# The files under tests/fixtures/ are these sessions, written by `write_fixtures`.
# After a change here, write them again: uv run python tests/builders.py

FIXTURES = Path(__file__).parent / "fixtures"
FIXTURE_CLAUDE_ROOT = FIXTURES / "claude_code"  # a `projects` folder
FIXTURE_CODEX_ROOT = FIXTURES / "codex"  # a Codex home

SUBAGENT_ID = "a1b2c3d4e5f60718"
CODEX_CWD = "/home/dev/src/parser"
CODEX_REPO_URL = "https://github.com/acme/parser.git"


def sample_claude_main() -> list[Record | str]:
    """A main Claude Code session: two prompts and a slash command, with every kind of
    record the adapter treats."""
    clock = Clock("2026-01-02T10:00:00")
    retry_py = f"{DEFAULT_CWD}/src/queue/retry.py"
    first_prompt = claude_user(
        "The retry test in the queue module is flaky. Find out why.", ts=clock()
    )
    first_call = claude_assistant(
        [
            claude_thinking("The failure is intermittent, so it is likely a timing problem."),
            "I'll read the retry module first.",
            claude_tool_use("Read", {"file_path": retry_py}, id="toolu_read"),
        ],
        ts=clock(),
    )
    return [
        first_prompt,
        claude_ai_title("Investigate flaky retry test"),
        first_call,
        claude_tool_result(
            "toolu_read", "def backoff(attempt):\n    return 2 ** attempt", ts=clock()
        ),
        claude_assistant(
            [
                claude_tool_use(
                    "Bash",
                    {
                        "command": f"cd {DEFAULT_CWD} && FOO=1 pytest -q tests/test_retry.py",
                        "description": "Run the retry tests",
                    },
                    id="toolu_fail",
                )
            ],
            ts=clock(),
        ),
        claude_tool_result(
            "toolu_fail",
            "1 failed, 3 passed\nAssertionError: expected 3 attempts",
            True,
            ts=clock(),
        ),
        claude_api_request(first_call),
        "{this line is not JSON",
        claude_assistant(
            [
                claude_tool_use(
                    "Edit",
                    {
                        "file_path": retry_py,
                        "old_string": "return 2 ** attempt",
                        "new_string": "return min(2 ** attempt, MAX_BACKOFF)",
                    },
                    id="toolu_edit",
                )
            ],
            ts=clock(),
        ),
        claude_tool_result("toolu_edit", "The file has been updated.", ts=clock()),
        claude_assistant(
            [
                claude_tool_use(
                    "Bash", {"command": "pytest -q tests/test_retry.py"}, id="toolu_pass"
                )
            ],
            ts=clock(),
        ),
        claude_tool_result("toolu_pass", "4 passed", False, ts=clock()),
        claude_user(
            "<system-reminder>\nThe task list is empty.\n</system-reminder>",
            origin=None,
            ts=clock(),
        ),
        claude_assistant(
            "The test was flaky because the backoff had no upper bound. It is capped now.",
            ts=clock(),
        ),
        claude_user(claude_slash_command("compact"), origin=None, ts=clock()),
        claude_record("system", subtype="compact_boundary", timestamp=clock()),
        claude_user(
            "Summary of the conversation so far: the retry backoff was capped and the tests pass.",
            origin=None,
            isCompactSummary=True,
            ts=clock(),
        ),
        claude_user(
            "<system-reminder>\nThe user opened CHANGELOG.md.\n</system-reminder>\n"
            "Add a changelog entry and commit the fix.",
            ts=clock(),
        ),
        claude_assistant(
            [
                claude_thinking(""),
                claude_tool_use(
                    "Write",
                    {
                        "file_path": f"{DEFAULT_CWD}/CHANGELOG.md",
                        "content": "## Unreleased\n\n- Cap the retry backoff.\n",
                    },
                    id="toolu_write",
                ),
            ],
            ts=clock(),
        ),
        claude_tool_result("toolu_write", "File created.", ts=clock()),
        claude_assistant(
            [
                claude_tool_use(
                    "Bash", {"command": 'git commit -am "Cap the retry backoff"'}, id="toolu_commit"
                )
            ],
            ts=clock(),
        ),
        claude_tool_result(
            "toolu_commit",
            "[fix/retry-flake 3f2a9c1] Cap the retry backoff\n 2 files changed, 5 insertions(+)",
            False,
            ts=clock(),
        ),
        claude_pr_link("acme/widgets", 42, ts=clock()),
        claude_custom_title("Retry flake fix"),
        claude_ai_title("Cap retry backoff and add changelog"),
        claude_record("hologram-state", level=3),
        claude_assistant("The fix is committed and the pull request is open.", ts=clock()),
        claude_assistant(
            [claude_tool_use("Bash", {"command": "git status --short"}, id="toolu_dangling")],
            ts=clock(),
        ),
        claude_record("attachment", attachment={"type": "hook_success"}, timestamp=clock()),
    ]


def sample_claude_subagent() -> list[Record | str]:
    """A subagent transcript of the main sample session."""
    clock = Clock("2026-01-02T10:00:30")
    notes = f"{DEFAULT_CWD}/docs/retry.md"
    return [
        claude_user(
            "Find every caller of backoff() and report them.",
            agent_id=SUBAGENT_ID,
            origin=None,
            ts=clock(),
        ),
        claude_agent_name("caller-finder"),
        claude_assistant(
            [claude_tool_use("Read", {"file_path": notes}, id="toolu_sub_read")],
            agent_id=SUBAGENT_ID,
            ts=clock(),
        ),
        claude_tool_result(
            "toolu_sub_read", "backoff() is called by the worker.", agent_id=SUBAGENT_ID, ts=clock()
        ),
        claude_assistant("There is one caller: the worker loop.", agent_id=SUBAGENT_ID, ts=clock()),
    ]


def sample_codex() -> list[Record | str]:
    """A Codex session: header with git data, messages, tool calls, completion items."""
    clock = Clock("2026-01-02T11:00:00")
    script = 'const out = await run("cargo test -p lexer");\nprint(out);'
    return [
        codex_session_meta(
            cwd=CODEX_CWD, repo_url=CODEX_REPO_URL, thread_source="user", ts=clock()
        ),
        codex_turn_context(cwd=CODEX_CWD, ts=clock()),
        codex_message("developer", "You are a coding agent.", ts=clock()),
        codex_message(
            "user",
            f"<environment_context>\n<cwd>{CODEX_CWD}</cwd>\n</environment_context>",
            ts=clock(),
        ),
        codex_message("user", "The lexer rejects unicode identifiers. Fix it.", ts=clock()),
        codex_reasoning("Check how the lexer classifies identifier characters.", ts=clock()),
        "42",
        codex_custom_tool_call("exec", script, "call_exec", ts=clock()),
        codex_command(
            "cargo test -p lexer", 0, output="test result: ok", cwd=CODEX_CWD, ts=clock()
        ),
        codex_custom_tool_output("call_exec", "test result: ok. 12 passed", ts=clock()),
        codex_function_call(
            "shell",
            {"command": ["bash", "-lc", "cargo clippy --all-targets"]},
            "call_shell",
            ts=clock(),
        ),
        codex_command(
            "cargo clippy --all-targets",
            101,
            output="error: unused variable",
            cwd=CODEX_CWD,
            ts=clock(),
        ),
        codex_function_output(
            "call_shell", [{"type": "input_text", "text": "error: unused variable"}], ts=clock()
        ),
        codex_file_change(
            {f"{CODEX_CWD}/tests/unicode.rs": "add", f"{CODEX_CWD}/src/lexer.rs": "update"},
            ts=clock(),
        ),
        codex_event("token_count", info={"total_tokens": 1234}, ts=clock()),
        codex_message("assistant", "The lexer accepts unicode identifiers now.", ts=clock()),
        codex_event("task_complete", last_agent_message="The lexer accepts unicode.", ts=clock()),
    ]


def fixture_claude_main(root: Path = FIXTURE_CLAUDE_ROOT) -> Path:
    return claude_session_path(root)


def fixture_claude_subagent(root: Path = FIXTURE_CLAUDE_ROOT) -> Path:
    return claude_subagent_path(root, SUBAGENT_ID)


def fixture_codex(root: Path = FIXTURE_CODEX_ROOT, *, compressed: bool = False) -> Path:
    return codex_session_path(root, date="2026-01-02", time="11-00-00", compressed=compressed)


def write_fixtures(
    claude_root: Path = FIXTURE_CLAUDE_ROOT, codex_root: Path = FIXTURE_CODEX_ROOT
) -> None:
    """Write the sample sessions as files, in the layout each agent uses."""
    write_jsonl(fixture_claude_main(claude_root), sample_claude_main())
    write_jsonl(fixture_claude_subagent(claude_root), sample_claude_subagent())
    write_jsonl(fixture_codex(codex_root), sample_codex())
    # No compressed copy here: plugin catalogs scan the files a repository holds and refuse
    # an archive they cannot open, zstd among them. Tests that need one call
    # `write_codex_compressed` into their own folder.


def write_codex_compressed(root: Path) -> Path:
    """The Codex sample as Codex keeps an old session, a ``.jsonl.zst``, under ``root``."""
    return write_zst(fixture_codex(root, compressed=True), sample_codex())


if __name__ == "__main__":
    write_fixtures()
