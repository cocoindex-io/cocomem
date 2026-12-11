"""The normalizer: the rows a parsed session gives, and what is redacted, cut or left out."""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path, PurePath

import pytest

from builders import (
    CLAUDE_SESSION_ID,
    CODEX_SESSION_ID,
    DEFAULT_CWD,
    FIXTURE_CLAUDE_ROOT,
    FIXTURE_CODEX_ROOT,
    SUBAGENT_ID,
    Record,
    claude_agent_name,
    claude_assistant,
    claude_bash_edit_diff,
    claude_custom_title,
    claude_pr_link,
    claude_slash_command,
    claude_subagent_path,
    claude_tool_result,
    claude_tool_use,
    claude_user,
    codex_agent_message,
    codex_command,
    codex_custom_tool_call,
    codex_custom_tool_output,
    codex_file_change,
    codex_function_call,
    codex_function_output,
    codex_line,
    codex_message,
    codex_session_meta,
    codex_turn_context,
    fixture_claude_main,
    fixture_claude_subagent,
    fixture_codex,
    git_repo,
    git_worktree,
    session_rows,
    write_codex_compressed,
)
from cocomem.identity import resolve_checkout
from cocomem.model import Checkout, EventRow, RawBlock, RawRecord, RawSession, SessionRows
from cocomem.normalize import ECHO_PLACEHOLDER, command_program, normalize, relative_path
from cocomem.paths import Paths
from cocomem.redact import redact
from cocomem.settings import SourceSpec

OMITTED = "[cocomem output omitted]"

# Secrets are put together here, so that no scanner takes this file for a leak.
SK_KEY = "sk-" + "proj-a1B2c3D4e5F6g7H8i9J0k1L2"
GITHUB_TOKEN = "gh" + "p_" + "a1B2c3D4e5F6g7H8i9J0" * 2
GITHUB_PAT = "github" + "_pat_" + "11ABCDEFG0aBcDeFgHiJkL_mNoPqRsTuVwXyZ0123456789"
AWS_KEY = "AKIA" + "IOSFODNN7EXAMPLE"
BEARER = "eyJhbGciOiJIUzI1NiJ9" + ".eyJzdWIiOiIxMjM0In0.c2lnbmF0dXJl"
KEY_BEGIN = "-----BEGIN RSA " + "PRIVATE KEY-----"
KEY_END = "-----END RSA " + "PRIVATE KEY-----"
KEY_LINE = "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC7"
A_UUID = "3f2a9c1e-8b4d-4e6f-9a1b-2c3d4e5f6a7b"
A_GIT_HASH = "9fceb02d0ae598e95dc970b74767f19372d61af8"


def claude_fixture_rows() -> SessionRows:
    path = fixture_claude_main()
    return session_rows(
        "claude-code", path.read_bytes(), rel_path=PurePath(path.relative_to(FIXTURE_CLAUDE_ROOT))
    )


def events_at(rows: SessionRows, seq: int) -> list[EventRow]:
    return [event for event in rows.events if event.seq == seq]


def event_for_call(rows: SessionRows, records: list[Record], call_id: str, kind: str) -> EventRow:
    """The tool_call or tool_result event of one call id."""
    for seq, record in enumerate(records):
        content = record["message"]["content"] if "message" in record else []
        for block in content if isinstance(content, list) else []:
            if kind == "tool_call" and block.get("id") == call_id:
                return next(e for e in events_at(rows, seq) if e.kind == kind)
            if kind == "tool_result" and block.get("tool_use_id") == call_id:
                return next(e for e in events_at(rows, seq) if e.kind == kind)
    raise AssertionError(f"no {kind} for {call_id}")


# Columns whose value does not come from the content of the session file: the source
# name, the path of the file (and the session id in its name), and the project.
NOT_FROM_THE_LOG = {"source", "session_id", "raw_path", "project_id", "project_name"}


def all_stored_strings(rows: SessionRows) -> list[tuple[str, str]]:
    """Every string a session stores, as (table.column, value)."""
    tables: dict[str, list[object]] = {
        "sessions": [rows.session],
        "events": list(rows.events),
        "turns": list(rows.turns),
        "file_touches": list(rows.file_touches),
        "commands": list(rows.commands),
        "links": list(rows.links),
    }
    strings: list[tuple[str, str]] = []
    for table, table_rows in tables.items():
        for row in table_rows:
            for name, value in dataclasses.asdict(row).items():  # type: ignore[call-overload]
                if isinstance(value, str) and name not in NOT_FROM_THE_LOG:
                    strings.append((f"{table}.{name}", value))
    return strings


# --- sessions of each agent --------------------------------------------------------------


def test_claude_code_main_session_rows() -> None:
    rows = claude_fixture_rows()

    # seq is the physical line number: the bad line (7) and the records that give no
    # event (titles, the api-request copy, the unknown type) leave gaps.
    assert [(e.seq, e.block, e.kind) for e in rows.events] == [
        (0, 0, "prompt"),
        (2, 0, "thinking"),
        (2, 1, "answer"),
        (2, 2, "tool_call"),
        (3, 0, "tool_result"),
        (4, 0, "tool_call"),
        (5, 0, "tool_result"),
        (8, 0, "tool_call"),
        (9, 0, "tool_result"),
        (10, 0, "tool_call"),
        (11, 0, "tool_result"),
        (12, 0, "injected"),  # the system reminder
        (13, 0, "answer"),
        (14, 0, "prompt"),  # the slash command
        (16, 0, "summary"),  # the compaction summary
        (17, 0, "injected"),  # the system reminder in front of the prompt
        (17, 1, "prompt"),
        (18, 0, "tool_call"),
        (19, 0, "tool_result"),
        (20, 0, "tool_call"),
        (21, 0, "tool_result"),
        (22, 0, "link"),
        (26, 0, "answer"),
        (27, 0, "tool_call"),
    ]
    assert events_at(rows, 12)[0].text.startswith("<system-reminder>")
    assert events_at(rows, 14)[0].text == "/compact"
    assert events_at(rows, 17)[0].text.startswith("<system-reminder>")
    # The api-request copy of the first assistant message (line 6) gives no event.
    assert events_at(rows, 6) == []
    repeated = "I'll read the retry module first."
    assert [e.seq for e in rows.events if repeated in e.text] == [2]

    assert [dataclasses.astuple(t)[2:] for t in rows.turns] == [
        (
            0,
            0,
            13,
            "2026-01-02T10:00:00.000Z",
            "2026-01-02T10:00:10.000Z",
            "The retry test in the queue module is flaky. Find out why.",
            "The test was flaky because the backoff had no upper bound. It is capped now.",
            4,
            1,
        ),
        (1, 14, 16, "2026-01-02T10:00:11.000Z", "2026-01-02T10:00:13.000Z", "/compact", None, 0, 0),
        (
            2,
            17,
            27,
            "2026-01-02T10:00:14.000Z",
            "2026-01-02T10:00:21.000Z",
            "Add a changelog entry and commit the fix.",
            "The fix is committed and the pull request is open.",
            3,
            1,
        ),
    ]
    assert [e.turn for e in rows.events] == [0] * 13 + [1] * 2 + [2] * 9

    session = rows.session
    assert session.source == "src"
    assert session.session_id == CLAUDE_SESSION_ID
    assert session.agent == "claude-code"
    assert session.parent_session_id is None
    assert session.started_by == "user"
    assert session.title == "Retry flake fix"  # the custom title wins over the AI titles
    assert (session.project_id, session.project_name) == ("github.com/acme/widgets", "widgets")
    assert (session.cwd, session.branch, session.model) == (DEFAULT_CWD, "main", "claude-test-1")
    assert session.started_at == "2026-01-02T10:00:00.000Z"
    assert session.last_event_at == "2026-01-02T10:00:21.000Z"
    assert session.n_records == 28
    assert session.n_events == 24
    assert session.n_prompts == 3
    assert session.n_tool_calls == 7
    assert session.n_unknown_records == 1
    assert session.n_bad_lines == 1
    assert session.raw_path.endswith(f"/{CLAUDE_SESSION_ID}.jsonl")
    assert session.raw_compressed == 0

    # The pr-link record gives a link event and a links row at the same line.
    link_event = events_at(rows, 22)[0]
    assert link_event.text == "acme/widgets#42 https://github.com/acme/widgets/pull/42"
    assert [(link.kind, link.ref, link.seq, link.ts) for link in rows.links] == [
        ("commit", "3f2a9c1", 21, "2026-01-02T10:00:18.000Z"),
        ("pr", "acme/widgets#42", 22, link_event.ts),
    ]


@pytest.mark.parametrize("subagent", [False, True])
def test_user_record_with_several_text_blocks(subagent: bool) -> None:
    agent_id = SUBAGENT_ID if subagent else None
    records = [
        claude_user(["First part of the request.", "Second part."], agent_id=agent_id),
        claude_assistant("Done.", agent_id=agent_id),
    ]
    rel_path = None
    if subagent:
        root = Path("root")
        rel_path = PurePath(claude_subagent_path(root, SUBAGENT_ID).relative_to(root))
    rows = session_rows("claude-code", records, rel_path=rel_path)

    kind = "task" if subagent else "prompt"
    assert [(e.seq, e.block, e.turn, e.kind) for e in rows.events] == [
        (0, 0, 0, kind),
        (0, 1, 0, kind),
        (1, 0, 0, "answer"),
    ]
    # One record starts one turn, however many text blocks it has.
    assert len(rows.turns) == 1
    turn = rows.turns[0]
    assert turn.prompt == "First part of the request.\n\nSecond part."
    assert (turn.first_seq, turn.last_seq, turn.answer) == (0, 1, "Done.")
    assert rows.session.n_prompts == (0 if subagent else 1)


def test_events_before_the_first_prompt_have_no_turn() -> None:
    records = [
        claude_user("<system-reminder>session start</system-reminder>"),
        claude_assistant("Unprompted text."),
        claude_user(["<system-reminder>context</system-reminder>", "The real request."]),
        claude_assistant("An early answer."),
        claude_assistant("The last answer."),
        claude_user("A second request."),
    ]
    rows = session_rows("claude-code", records)
    assert [(e.seq, e.kind, e.turn) for e in rows.events] == [
        (0, "injected", None),
        (1, "answer", None),
        (2, "injected", 0),  # every block of the record that starts a turn belongs to it
        (2, "prompt", 0),
        (3, "answer", 0),
        (4, "answer", 0),
        (5, "prompt", 1),
    ]
    assert [(t.turn, t.first_seq, t.last_seq, t.prompt, t.answer) for t in rows.turns] == [
        (0, 2, 4, "The real request.", "The last answer."),
        (1, 5, 5, "A second request.", None),
    ]


def test_harness_text_and_agent_messages_start_no_turn() -> None:
    reminder = "<system-reminder>context</system-reminder>"
    records = [
        claude_user(reminder),  # only a wrapper: no prompt
        claude_user("A peer says hello.", origin="peer"),
        claude_user(f"{reminder}\n\nThe real request."),
        claude_assistant("Working on it."),
        claude_user("[Message from session: 1f2e]\nThe build is green.", origin=None),
        claude_user("A peer reports.", origin="peer"),
        claude_user(f"{reminder}\n[Message from session: 1f2e] Another note."),
        claude_user("<local-command-stdout>ok</local-command-stdout>"),
        claude_user("[Request interrupted by user]"),
        claude_assistant("The answer."),
        claude_user(claude_slash_command("review-pr", "12")),
        claude_user("[Referenced session: 1f2e — Retry flake]\n\nGo on from there."),
    ]
    rows = session_rows("claude-code", records)
    assert [(e.seq, e.block, e.kind, e.turn) for e in rows.events] == [
        (0, 0, "injected", None),
        (1, 0, "agent_message", None),
        (2, 0, "injected", 0),  # the turn starts at the record, with its harness text
        (2, 1, "prompt", 0),
        (3, 0, "answer", 0),
        (4, 0, "agent_message", 0),
        (5, 0, "agent_message", 0),
        (6, 0, "injected", 0),
        (6, 1, "agent_message", 0),
        (7, 0, "injected", 0),
        (8, 0, "injected", 0),
        (9, 0, "answer", 0),
        (10, 0, "prompt", 1),
        (11, 0, "injected", 2),
        (11, 1, "prompt", 2),
    ]
    assert [(t.turn, t.first_seq, t.last_seq, t.prompt, t.answer) for t in rows.turns] == [
        (0, 2, 9, "The real request.", "The answer."),
        (1, 10, 10, "/review-pr 12", None),
        (2, 11, 11, "Go on from there.", None),
    ]
    assert rows.session.n_prompts == 3

    # A session of nothing but such records has no turn and no prompt.
    rows = session_rows("claude-code", [records[0], records[1], records[4], records[7]])
    assert [e.kind for e in rows.events] == [
        "injected",
        "agent_message",
        "agent_message",
        "injected",
    ]
    assert (rows.turns, rows.session.n_prompts) == ([], 0)
    assert rows.session.started_by is None


def test_codex_agent_messages_start_no_turn() -> None:
    records = [
        codex_session_meta(thread_source="user"),
        codex_agent_message("scout", "lead", "Ready."),
        codex_message("user", "Fix the lexer."),
        codex_agent_message("scout", "lead", "The parser tests pass.", encrypted=True),
        codex_message("assistant", "Fixed."),
    ]
    rows = session_rows("codex", records)
    assert [(e.seq, e.kind, e.turn, e.text) for e in rows.events] == [
        (1, "agent_message", None, "from scout to lead\nReady."),
        (2, "prompt", 0, "Fix the lexer."),
        (3, "agent_message", 0, "from scout to lead\nThe parser tests pass."),
        (4, "answer", 0, "Fixed."),
    ]
    assert [(t.first_seq, t.last_seq, t.prompt) for t in rows.turns] == [(2, 4, "Fix the lexer.")]
    assert (rows.session.n_prompts, rows.session.started_by) == (1, "user")


def test_claude_code_subagent_rows() -> None:
    path = fixture_claude_subagent()
    rows = session_rows(
        "claude-code", path.read_bytes(), rel_path=PurePath(path.relative_to(FIXTURE_CLAUDE_ROOT))
    )
    assert rows.session.session_id == f"{SUBAGENT_ID}.{CLAUDE_SESSION_ID}"
    assert rows.session.parent_session_id == CLAUDE_SESSION_ID
    assert rows.session.agent_name == "caller-finder"
    assert rows.session.started_by == "agent"
    assert rows.session.n_prompts == 0  # the user typed nothing here
    assert [e.kind for e in rows.events] == ["task", "tool_call", "tool_result", "answer"]
    assert [(t.turn, t.prompt) for t in rows.turns] == [
        (0, "Find every caller of backoff() and report them.")
    ]


def test_codex_session_rows(cocomem_home: Paths, tmp_path: Path) -> None:
    codex_home = tmp_path / "codex"
    plain_path, packed_path = fixture_codex(), write_codex_compressed(codex_home)
    plain_rel = PurePath(plain_path.relative_to(FIXTURE_CODEX_ROOT))
    packed_rel = PurePath(packed_path.relative_to(codex_home))

    # The project comes from git.repository_url in the session header.
    checkout = resolve_checkout(
        "/home/dev/src/parser", "https://github.com/acme/parser.git", paths=cocomem_home
    )
    assert (checkout.project_id, checkout.project_name) == ("github.com/acme/parser", "parser")

    rows = session_rows("codex", plain_path.read_bytes(), rel_path=plain_rel, checkout=checkout)
    packed = session_rows("codex", packed_path.read_bytes(), rel_path=packed_rel, checkout=checkout)

    # Both forms give the same rows, except for where the file is.
    assert (rows.session.raw_compressed, packed.session.raw_compressed) == (0, 1)
    assert rows.session.raw_path.endswith(".jsonl")
    assert packed.session.raw_path.endswith(".jsonl.zst")
    same_file = dataclasses.replace(
        packed.session, raw_path=rows.session.raw_path, raw_compressed=0
    )
    assert dataclasses.replace(packed, session=same_file) == rows

    session = rows.session
    assert session.session_id == CODEX_SESSION_ID
    assert session.agent == "codex"
    assert session.started_by == "user"
    assert session.project_id == "github.com/acme/parser"
    assert (session.cwd, session.branch, session.model) == (
        "/home/dev/src/parser",
        "main",
        "gpt-test-1",
    )
    assert session.n_bad_lines == 1  # the line that is a bare number
    assert session.n_records == 16
    assert (session.n_events, session.n_prompts, session.n_tool_calls) == (11, 1, 2)

    assert [(e.seq, e.block, e.turn, e.kind, e.tool) for e in rows.events] == [
        (3, 0, None, "injected", None),
        (4, 0, 0, "prompt", None),
        (5, 0, 0, "thinking", None),
        (7, 0, 0, "tool_call", "exec"),
        (8, 0, 0, "command", None),
        (9, 0, 0, "tool_result", "exec"),
        (10, 0, 0, "tool_call", "shell"),
        (11, 0, 0, "command", None),
        (12, 0, 0, "tool_result", "shell"),
        (13, 0, 0, "file_change", None),
        (15, 0, 0, "answer", None),
    ]

    # Each CommandExecution item gives one command event and one commands row at the
    # same place, with the text taken from [<shell>, -lc, <text>].
    assert [(e.seq, e.block, e.text, e.is_error) for e in rows.events if e.kind == "command"] == [
        (8, 0, "cargo test -p lexer", 0),
        (11, 0, "cargo clippy --all-targets", 1),
    ]
    assert [(c.seq, c.block, c.turn, c.command, c.program, c.ok) for c in rows.commands] == [
        (8, 0, 0, "cargo test -p lexer", "cargo", 1),
        (11, 0, 0, "cargo clippy --all-targets", "cargo", 0),
    ]
    # The exec and shell tool calls are events, and give no commands row of their own.
    assert events_at(rows, 7)[0].text.startswith("const out = await run(")
    assert {c.seq for c in rows.commands}.isdisjoint({7, 10})

    assert events_at(rows, 13)[0].text == (
        "add /home/dev/src/parser/tests/unicode.rs\nupdate /home/dev/src/parser/src/lexer.rs"
    )
    assert [(f.seq, f.block, f.turn, f.path, f.abs_path, f.op) for f in rows.file_touches] == [
        (13, 0, 0, "tests/unicode.rs", "/home/dev/src/parser/tests/unicode.rs", "write"),
        (13, 0, 0, "src/lexer.rs", "/home/dev/src/parser/src/lexer.rs", "edit"),
    ]
    assert [(f.ok, f.via) for f in rows.file_touches] == [(1, "tool"), (1, "tool")]
    turn = rows.turns[0]
    assert (turn.first_seq, turn.last_seq, turn.n_tool_calls, turn.n_files_edited) == (4, 15, 2, 2)
    assert turn.answer == "The lexer accepts unicode identifiers now."


# --- tools, commands, files, links -------------------------------------------------------


def test_tool_pairing_and_commands() -> None:
    rows = claude_fixture_rows()

    # Each result has the tool name of its call.
    assert [(e.seq, e.tool, e.is_error) for e in rows.events if e.kind == "tool_result"] == [
        (3, "Read", 0),
        (5, "Bash", 1),
        (9, "Edit", 0),
        (11, "Bash", 0),
        (19, "Write", 0),
        (21, "Bash", 0),
    ]
    # Each result names the place of its call; no other event does.
    assert [(e.seq, e.call_seq, e.call_block) for e in rows.events if e.call_seq is not None] == [
        (3, 2, 2),
        (5, 4, 0),
        (9, 8, 0),
        (11, 10, 0),
        (19, 18, 0),
        (21, 20, 0),
    ]
    assert all(e.call_block is None for e in rows.events if e.kind != "tool_result")
    assert [(c.seq, c.block, c.turn, c.program, c.ok) for c in rows.commands] == [
        (4, 0, 0, "pytest", 0),  # the failing call
        (10, 0, 0, "pytest", 1),
        (20, 0, 2, "git", 1),
        (27, 0, 2, "git", None),  # no result was recorded
    ]
    assert rows.commands[0].command == f"cd {DEFAULT_CWD} && FOO=1 pytest -q tests/test_retry.py"
    # A commands row is at the tool_call event it came from.
    for command in rows.commands:
        event = next(e for e in rows.events if (e.seq, e.block) == (command.seq, command.block))
        assert (event.kind, event.tool, event.text) == ("tool_call", "Bash", command.command)


def test_result_with_no_call_keeps_no_tool_name() -> None:
    rows = session_rows("claude-code", [claude_tool_result("toolu_unknown", "orphan output")])
    assert [(e.kind, e.tool, e.text, e.call_seq, e.call_block) for e in rows.events] == [
        ("tool_result", None, "orphan output", None, None)
    ]


def test_result_names_the_place_of_its_call() -> None:
    records = [
        claude_user("Run both."),
        claude_assistant(
            [
                "Two calls at once.",
                claude_tool_use("Bash", {"command": "make lint"}, id="first"),
                claude_tool_use("Bash", {"command": "make test"}, id="second"),
            ]
        ),
        # The results come back in the reverse order, the second with a text beside it.
        claude_tool_result("second", "tests ok"),
        claude_user(
            ["A note.", {"type": "tool_result", "tool_use_id": "first", "content": "lint ok"}],
            isMeta=True,
        ),
        claude_tool_result("nowhere", "no call has this id"),
        # A result that is written before its call still finds it.
        claude_tool_result("late", "early output"),
        claude_assistant([claude_tool_use("Read", {"file_path": "/repo/a.py"}, id="late")]),
    ]
    rows = session_rows("claude-code", records)
    assert [(e.seq, e.block, e.kind, e.tool, e.call_seq, e.call_block) for e in rows.events] == [
        (0, 0, "prompt", None, None, None),
        (1, 0, "answer", None, None, None),
        (1, 1, "tool_call", "Bash", None, None),
        (1, 2, "tool_call", "Bash", None, None),
        (2, 0, "tool_result", "Bash", 1, 2),
        (3, 0, "injected", None, None, None),
        (3, 1, "tool_result", "Bash", 1, 1),
        (4, 0, "tool_result", None, None, None),
        (5, 0, "tool_result", "Read", 6, 0),
        (6, 0, "tool_call", "Read", None, None),
    ]

    # The same in Codex, where a call and its output are records of their own.
    codex = [
        codex_session_meta(),
        codex_function_call("shell", {"command": ["bash", "-lc", "ls"]}, "c1"),
        codex_custom_tool_call("exec", "print(1)", "c2"),
        codex_custom_tool_output("c2", "1"),
        codex_function_output("c1", "a.rs"),
        codex_command("ls", 0),
    ]
    rows = session_rows("codex", codex)
    assert [(e.seq, e.kind, e.call_seq, e.call_block) for e in rows.events] == [
        (1, "tool_call", None, None),
        (2, "tool_call", None, None),
        (3, "tool_result", 2, 0),
        (4, "tool_result", 1, 0),
        (5, "command", None, None),
    ]


@pytest.mark.parametrize(
    ("command", "program"),
    [
        ("cd /repo && FOO=1 pytest -q", "pytest"),
        ("pytest -q", "pytest"),
        ("cd /repo && cd sub && A=1 B='two words' ./bin/tool --flag", "tool"),
        ('cd "/my repo" && /usr/local/bin/cocomem search x', "cocomem"),
        ("cd /repo; make test", "make"),
        ("  uv run pytest", "uv"),
        # An assignment is never the program, with or without a command after it.
        ("FOO=bar", ""),
        ("API_KEY=[redacted]; curl x", "curl"),
        ("OPENAI_API_KEY=[redacted]", ""),
        ("A=1 && B=2 make all", "make"),
        ("FOO=bar|cat", ""),
        ("FOO=bar& wait", ""),
        ('X=`date` "A=b"', ""),
        ("OUT=$(cat a b) 'my tool' x", "my tool"),
        ("cd /repo", "cd"),
        ("git status|head", "git"),
        ("(cd sub && ls)", "ls"),
        ("", ""),
    ],
)
def test_command_program(command: str, program: str) -> None:
    assert command_program(command) == program


def test_file_touches_relative_paths(cocomem_home: Paths, tmp_path: Path) -> None:
    repo = git_repo(tmp_path / "repo", remote="git@github.com:acme/widgets.git")
    worktree = git_worktree(repo, repo / ".claude" / "worktrees" / "task")
    outside = str(tmp_path / "elsewhere" / "notes.txt")

    def rows_in(cwd: Path, session_id: str) -> SessionRows:
        records = [
            claude_user("Edit the module.", cwd=str(cwd)),
            claude_assistant(
                [
                    claude_tool_use("Read", {"file_path": f"{cwd}/src/a.py"}),
                    claude_tool_use(
                        "Edit",
                        {"file_path": f"{cwd}/src/a.py", "old_string": "a", "new_string": "b"},
                    ),
                    claude_tool_use("Write", {"file_path": f"{cwd}/docs/new.md", "content": "x"}),
                    claude_tool_use("NotebookEdit", {"notebook_path": f"{cwd}/nb.ipynb"}),
                    claude_tool_use("Read", {"file_path": outside}),
                    claude_tool_use("Grep", {"pattern": "x", "path": f"{cwd}/src"}),
                ],
                cwd=str(cwd),
            ),
        ]
        checkout = resolve_checkout(str(cwd), paths=cocomem_home)
        path = PurePath("-slug") / f"{session_id}.jsonl"
        return session_rows("claude-code", records, rel_path=path, checkout=checkout)

    main = rows_in(repo, "aaaaaaaa-0000-4000-8000-000000000001")
    linked = rows_in(worktree, "aaaaaaaa-0000-4000-8000-000000000002")
    assert main.session.project_id == linked.session.project_id == "github.com/acme/widgets"

    for rows, root in ((main, repo), (linked, worktree)):
        assert [(f.seq, f.block, f.turn, f.path, f.abs_path, f.op) for f in rows.file_touches] == [
            (1, 0, 0, "src/a.py", f"{root}/src/a.py", "read"),
            (1, 1, 0, "src/a.py", f"{root}/src/a.py", "edit"),
            (1, 2, 0, "docs/new.md", f"{root}/docs/new.md", "write"),
            (1, 3, 0, "nb.ipynb", f"{root}/nb.ipynb", "edit"),
            (1, 4, 0, outside, outside, "read"),  # outside the checkout: absolute
        ]
        # No result was recorded for these calls.
        assert {(f.ok, f.via) for f in rows.file_touches} == {(None, "tool")}
        assert rows.turns[0].n_files_edited == 3

    # The same file of the two checkouts joins on `path`.
    assert main.file_touches[1].path == linked.file_touches[1].path == "src/a.py"
    assert main.file_touches[1].abs_path != linked.file_touches[1].abs_path


def test_relative_path() -> None:
    assert relative_path("/repo/src/a.py", "/repo") == "src/a.py"
    assert relative_path("/repo/src/a.py", "/repo/") == "src/a.py"
    assert relative_path("/repo/src/../lib/a.py", "/repo") == "lib/a.py"
    assert relative_path("/repository/a.py", "/repo") == "/repository/a.py"
    assert relative_path("/repo", "/repo") == "/repo"
    assert relative_path("/other/a.py", "/repo") == "/other/a.py"
    assert relative_path("/repo/a.py", None) == "/repo/a.py"


def test_relative_tool_path_is_resolved_against_cwd() -> None:
    records = [
        claude_user("Read it."),
        claude_assistant([claude_tool_use("Read", {"file_path": "src/a.py"})]),
    ]
    rows = session_rows("claude-code", records)
    assert [(f.path, f.abs_path) for f in rows.file_touches] == [
        ("src/a.py", f"{DEFAULT_CWD}/src/a.py")
    ]


def test_file_touch_ok_comes_from_the_result_of_the_call() -> None:
    edit = {"old_string": "a", "new_string": "b"}
    records = [
        claude_user("Edit the modules."),
        claude_assistant(
            [
                claude_tool_use("Edit", {"file_path": "/repo/applied.py", **edit}, id="applied"),
                claude_tool_use("Edit", {"file_path": "/repo/refused.py", **edit}, id="refused"),
                claude_tool_use("Write", {"file_path": "/repo/failed.md", "content": "x"}, id="w"),
                claude_tool_use("Read", {"file_path": "/repo/missing.py"}, id="missing"),
                claude_tool_use("Read", {"file_path": "/repo/found.py"}, id="found"),
                claude_tool_use("Edit", {"file_path": "/repo/pending.py", **edit}, id="pending"),
            ]
        ),
        claude_tool_result("applied", "The file has been updated."),  # no is_error field
        claude_tool_result("refused", "The user doesn't want to proceed with this edit.", True),
        claude_tool_result("w", "Error: the file was not read first.", True),
        claude_tool_result("missing", "File does not exist.", True),
        claude_tool_result("found", "x = 1", False),
        claude_user("Try the refused one again."),
        claude_assistant(
            [claude_tool_use("Edit", {"file_path": "/repo/refused.py", **edit}, id="again")]
        ),
        claude_tool_result("again", "The file has been updated.", False),
    ]
    rows = session_rows("claude-code", records)
    assert [(f.seq, f.block, f.abs_path, f.op, f.ok, f.via) for f in rows.file_touches] == [
        (1, 0, "/repo/applied.py", "edit", 1, "tool"),
        (1, 1, "/repo/refused.py", "edit", 0, "tool"),
        (1, 2, "/repo/failed.md", "write", 0, "tool"),
        (1, 3, "/repo/missing.py", "read", 0, "tool"),
        (1, 4, "/repo/found.py", "read", 1, "tool"),
        (1, 5, "/repo/pending.py", "edit", None, "tool"),  # no result was recorded
        (8, 0, "/repo/refused.py", "edit", 1, "tool"),
    ]
    # A change that was refused did not edit the file.
    assert [t.n_files_edited for t in rows.turns] == [2, 1]


def test_files_git_brought_in_are_marked_and_not_counted_as_edits() -> None:
    cwd = DEFAULT_CWD
    records = [
        claude_user("Update the branch, then fix the import."),
        claude_assistant(
            [
                claude_tool_use("Bash", {"command": "git fetch && git rebase origin/main"}, id="g"),
                claude_tool_use(
                    "Bash", {"command": "git checkout -b fix && sed -i s/a/b/ src/c.py"}, id="s"
                ),
            ]
        ),
        claude_tool_result("g", "", bash_edit_diff=claude_bash_edit_diff(["src/a.py", "src/b.py"])),
        claude_tool_result("s", "", bash_edit_diff=claude_bash_edit_diff(["src/c.py"])),
    ]
    rows = session_rows("claude-code", records)
    assert sorted((f.path, f.via) for f in rows.file_touches) == [
        ("src/a.py", "git"),
        ("src/b.py", "git"),
        ("src/c.py", "shell"),
    ]
    # Only the file the agent's own command changed counts as edited in the turn.
    assert [t.n_files_edited for t in rows.turns] == [1]
    assert all(f.abs_path.startswith(cwd) for f in rows.file_touches)


def test_a_session_header_with_no_blank_line_keeps_the_text_under_it() -> None:
    records = [claude_user("[Referenced session: Earlier work]\nPlease fix the import.")]
    rows = session_rows("claude-code", records)
    assert [(e.kind, e.text) for e in rows.events] == [
        ("injected", "[Referenced session: Earlier work]"),
        ("prompt", "Please fix the import."),
    ]
    assert [t.prompt for t in rows.turns] == ["Please fix the import."]


def test_many_wrappers_split_in_linear_time() -> None:
    import time

    text = "<system-reminder>x</system-reminder>\n" * 60_000 + "The question."
    started = time.perf_counter()
    rows = session_rows("claude-code", [claude_user(text)])
    assert time.perf_counter() - started < 5
    assert rows.turns[0].prompt == "The question."


def test_shell_edits_are_touches_of_the_bash_call() -> None:
    cwd = DEFAULT_CWD
    diff = claude_bash_edit_diff([f"{cwd}/src/a.py", "src/b.py"], ["src/b.py", "/elsewhere/c.py"])
    records = [
        claude_user("Rename the function everywhere."),
        claude_assistant(
            [
                "With sed.",
                claude_tool_use("Bash", {"command": "sed -i s/old/new/ src/*.py"}, id="sed"),
                claude_tool_use(
                    "Edit", {"file_path": f"{cwd}/src/a.py", "new_string": "x"}, id="e"
                ),
            ],
            ts="2026-01-02T10:00:01.000Z",
        ),
        claude_tool_result("e", "The file has been updated."),
        claude_user("And the tests."),
        # The result arrives in the next turn; the touches are at the call all the same.
        claude_tool_result("sed", "", bash_edit_diff=diff, ts="2026-01-02T10:00:09.000Z"),
        # A result that lists the same file again, and one with no call.
        claude_tool_result("sed", "", bash_edit_diff=claude_bash_edit_diff(["src/b.py"])),
        claude_tool_result("gone", "", bash_edit_diff=claude_bash_edit_diff(["src/d.py"])),
    ]
    rows = session_rows("claude-code", records)
    call_ts = "2026-01-02T10:00:01.000Z"
    assert [
        (f.seq, f.block, f.turn, f.ts, f.path, f.abs_path, f.op, f.ok, f.via)
        for f in rows.file_touches
    ] == [
        (1, 2, 0, call_ts, "src/a.py", f"{cwd}/src/a.py", "edit", 1, "tool"),
        (1, 1, 0, call_ts, "src/a.py", f"{cwd}/src/a.py", "edit", 1, "shell"),
        (1, 1, 0, call_ts, "src/b.py", f"{cwd}/src/b.py", "edit", 1, "shell"),
        (1, 1, 0, call_ts, "/elsewhere/c.py", "/elsewhere/c.py", "edit", 1, "shell"),
        # With no call, the touch is at the result itself.
        (6, 0, 1, "2026-01-02T10:00:00.000Z", "src/d.py", f"{cwd}/src/d.py", "edit", 1, "shell"),
    ]
    # The place of a shell touch is the Bash tool_call event.
    sed = next(e for e in rows.events if (e.seq, e.block) == (1, 1))
    assert (sed.kind, sed.tool) == ("tool_call", "Bash")
    # Files a shell command changed count as edited, in the turn of the call.
    assert [t.n_files_edited for t in rows.turns] == [3, 1]
    # The Bash call still gives its commands row.
    assert [(c.seq, c.block, c.program, c.ok) for c in rows.commands] == [(1, 1, "sed", 1)]


def test_repeated_pr_link_gives_one_event() -> None:
    records = [
        claude_user("Open a pull request."),
        claude_pr_link("acme/widgets", 7, ts="2026-01-02T10:00:01.000Z"),
        claude_pr_link("acme/widgets", 7, ts="2026-01-02T10:00:02.000Z"),
        claude_assistant("It is open."),
        claude_pr_link("acme/widgets", 7, ts="2026-01-02T10:00:03.000Z"),
        claude_pr_link("acme/widgets", 8, ts="2026-01-02T10:00:04.000Z"),
    ]
    rows = session_rows("claude-code", records)
    assert [(e.seq, e.text) for e in rows.events if e.kind == "link"] == [
        (1, "acme/widgets#7 https://github.com/acme/widgets/pull/7"),
        (5, "acme/widgets#8 https://github.com/acme/widgets/pull/8"),
    ]
    assert [(link.ref, link.seq, link.ts) for link in rows.links] == [
        ("acme/widgets#7", 1, "2026-01-02T10:00:01.000Z"),
        ("acme/widgets#8", 5, "2026-01-02T10:00:04.000Z"),
    ]
    assert rows.session.n_events == 4


def test_links_from_tool_results() -> None:
    pr_url = "https://github.com/acme/widgets/pull/7"
    records = [
        claude_user("Commit and open a pull request."),
        claude_assistant([claude_tool_use("Bash", {"command": "git commit -m fix"}, id="c1")]),
        claude_tool_result(
            "c1", "[main (root-commit) 1a2b3c4] fix\n 1 file changed", ts="2026-01-02T10:00:05.000Z"
        ),
        claude_assistant([claude_tool_use("Bash", {"command": "gh pr create --fill"}, id="c2")]),
        claude_tool_result(
            "c2", f"Creating pull request\n{pr_url}\n", ts="2026-01-02T10:00:07.000Z"
        ),
        claude_assistant([claude_tool_use("Bash", {"command": "gh pr view 7"}, id="c3")]),
        claude_tool_result("c3", f"{pr_url}\nsee also https://github.com/other/lib/pull/88/files"),
        claude_pr_link("acme/widgets", 7),
        # Not from git: a "[word number]" line of another tool is not a commit.
        claude_assistant([claude_tool_use("Bash", {"command": "tail app.log"}, id="c4")]),
        claude_tool_result("c4", "[worker 1234567] started"),
        # An answer that mentions a pull request is not a tool result.
        claude_assistant("See https://github.com/acme/widgets/pull/999 for the old attempt."),
    ]
    rows = session_rows("claude-code", records)
    # One row for each link, at the first record that mentions it.
    assert [(link.kind, link.ref, link.seq, link.ts) for link in rows.links] == [
        ("commit", "1a2b3c4", 2, "2026-01-02T10:00:05.000Z"),
        ("pr", "acme/widgets#7", 4, "2026-01-02T10:00:07.000Z"),
        ("pr", "other/lib#88", 6, "2026-01-02T10:00:00.000Z"),
    ]
    assert [e.seq for e in rows.events if e.kind == "link"] == [7]


def test_codex_file_changes_and_commands_outside_a_turn() -> None:
    records = [
        codex_session_meta(cwd="/repo"),
        codex_command("FOO=1 /usr/bin/make test", 2),
        codex_file_change({"/repo/a.rs": "add", "/elsewhere/b.rs": "update"}),
    ]
    rows = session_rows(
        "codex", records, checkout=Checkout("path:/repo", "repo", checkout_root="/repo")
    )
    assert [(c.seq, c.turn, c.program, c.ok) for c in rows.commands] == [(1, None, "make", 0)]
    assert [(f.seq, f.turn, f.path, f.op) for f in rows.file_touches] == [
        (2, None, "a.rs", "write"),
        (2, None, "/elsewhere/b.rs", "edit"),
    ]
    assert rows.turns == []
    assert rows.session.n_prompts == 0


def test_codex_file_change_ops_and_status() -> None:
    no_status = codex_file_change({"/repo/later.rs": "update"})
    del no_status["payload"]["item"]["status"]
    records = [
        codex_session_meta(cwd="/repo"),
        codex_message("user", "Tidy the crate."),
        codex_file_change(
            {"/repo/new.rs": "add", "/repo/old.rs": "update", "/repo/gone.rs": "delete"}
        ),
        codex_file_change({"/repo/kept.rs": "delete", "/repo/same.rs": "update"}, status="failed"),
        no_status,
    ]
    rows = session_rows(
        "codex", records, checkout=Checkout("path:/repo", "repo", checkout_root="/repo")
    )
    assert [(f.seq, f.block, f.path, f.op, f.ok, f.via) for f in rows.file_touches] == [
        (2, 0, "new.rs", "write", 1, "tool"),
        (2, 0, "old.rs", "edit", 1, "tool"),
        (2, 0, "gone.rs", "delete", 1, "tool"),
        (3, 0, "kept.rs", "delete", 0, "tool"),
        (3, 0, "same.rs", "edit", 0, "tool"),
        (4, 0, "later.rs", "edit", None, "tool"),
    ]
    assert (
        events_at(rows, 2)[0].text == "add /repo/new.rs\nupdate /repo/old.rs\ndelete /repo/gone.rs"
    )
    # Changed and not refused: new.rs, old.rs, later.rs, and gone.rs, which was deleted.
    assert rows.turns[0].n_files_edited == 4


# --- caps, redaction, echo removal -------------------------------------------------------


def test_caps_and_truncation() -> None:
    long_command = "echo " + "c" * 50_000
    records = [
        claude_user("p" * 50_000),
        claude_assistant(
            ["a" * 50_000, claude_tool_use("Bash", {"command": long_command}, id="big")]
        ),
        claude_tool_result("big", "r" * 50_000),
        claude_assistant("short"),
    ]
    rows = session_rows("claude-code", records)
    assert [(e.kind, len(e.text), e.truncated) for e in rows.events] == [
        ("prompt", 16_000, 1),
        ("answer", 16_000, 1),
        ("tool_call", 4_000, 1),
        ("tool_result", 4_000, 1),
        ("answer", 5, 0),
    ]
    assert rows.events[3].text == "r" * 4_000
    assert rows.turns[0].prompt == "p" * 16_000
    assert rows.commands[0].command == long_command[:4_000]
    # The cap does not change what the program is.
    assert rows.commands[0].program == "echo"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (f"key {SK_KEY} here", "key [redacted] here"),
        (f"push with {GITHUB_TOKEN}.", "push with [redacted]."),
        (f"pat={GITHUB_PAT}", "pat=[redacted]"),
        (f"aws_access_key_id = {AWS_KEY}", "aws_access_key_id = [redacted]"),
        (f"Authorization: Bearer {BEARER}", "Authorization: Bearer [redacted]"),
        ("export STRIPE_API_KEY=live_abc123 && run", "export STRIPE_API_KEY=[redacted] && run"),
        ("GH_TOKEN=tok456 gh pr list", "GH_TOKEN=[redacted] gh pr list"),
        ('CLIENT_SECRET="two words" next', "CLIENT_SECRET=[redacted] next"),
        ("DB_PASSWORD='hunter two' next", "DB_PASSWORD=[redacted] next"),
        ("TOKEN = abc123", "TOKEN = [redacted]"),
        (f"a\n{KEY_BEGIN}\n{KEY_LINE}\n{KEY_END}\nb", "a\n[redacted]\nb"),
        # A key block with no end marker is redacted to the end of the text.
        (f"a\n{KEY_BEGIN}\n{KEY_LINE}\n{KEY_LINE}", "a\n[redacted]"),
    ],
)
def test_redact_secret_formats(text: str, expected: str) -> None:
    assert redact(text) == expected
    assert redact(expected) == expected


@pytest.mark.parametrize(
    "text",
    [
        f"session {A_UUID}",
        f"commit {A_GIT_HASH} and short 9fceb02",
        "task-list-with-a-long-hyphenated-name and risk-assessment-document",
        "src/sk-learn-extensions-for-pipelines/model.py",
        "sorted(items, key=lambda item: item.name)",
        "if TOKEN == expected: MAX_TOKENS = 5",
        "A Bearer token is sent in the Authorization header.",
        "TOKEN=",
        "The highest_priority ghost_writer",
    ],
)
def test_redact_leaves_ordinary_text(text: str) -> None:
    assert redact(text) == text


def test_redaction() -> None:
    key_block = f"{KEY_BEGIN}\n{KEY_LINE}\n{KEY_LINE}\n{KEY_END}"
    command = (
        f"STRIPE_API_KEY=live_abc123 DB_PASSWORD='hunter two' "
        f'curl -H "Authorization: Bearer {BEARER}" https://api.example.com'
    )
    records = [
        claude_custom_title("Deploy with DEPLOY_TOKEN=tok456"),
        claude_user(f"Use {SK_KEY} for session {A_UUID} at commit {A_GIT_HASH}."),
        claude_assistant(
            [
                f"I stored {GITHUB_TOKEN} and {GITHUB_PAT} in the vault.",
                claude_tool_use("Bash", {"command": command}, id="curl"),
            ]
        ),
        claude_tool_result(
            "curl", f'aws_access_key_id = {AWS_KEY}\nCLIENT_SECRET="two words"\n{key_block}\ndone'
        ),
        # The key is where the program of a command would be.
        claude_assistant(
            [
                claude_tool_use("Bash", {"command": f"API_KEY={SK_KEY}; curl x"}, id="first"),
                claude_tool_use("Bash", {"command": f"OPENAI_API_KEY={SK_KEY}"}, id="only"),
                claude_tool_use("Bash", {"command": f"{SK_KEY} --help"}, id="bare"),
            ]
        ),
    ]
    rows = session_rows("claude-code", records)

    secrets = [SK_KEY, GITHUB_TOKEN, GITHUB_PAT, AWS_KEY, BEARER, KEY_LINE, KEY_BEGIN]
    secrets += ["live_abc123", "hunter two", "tok456", "two words"]
    for column, value in all_stored_strings(rows):
        for secret in secrets:
            assert secret not in value, (column, secret)

    # Every place a text is stored was redacted, not just the events.
    turn = rows.turns[0]
    assert turn.prompt == f"Use [redacted] for session {A_UUID} at commit {A_GIT_HASH}."
    assert rows.events[0].text == turn.prompt
    assert turn.answer == "I stored [redacted] and [redacted] in the vault."
    assert rows.session.title == "Deploy with DEPLOY_TOKEN=[redacted]"
    assert rows.events[3].text == (
        "aws_access_key_id = [redacted]\nCLIENT_SECRET=[redacted]\n[redacted]\ndone"
    )
    # The program is taken from the redacted command: it is the same program, and it is
    # never the secret or an assignment.
    assert [(c.command, c.program) for c in rows.commands] == [
        (
            "STRIPE_API_KEY=[redacted] DB_PASSWORD=[redacted] "
            'curl -H "Authorization: Bearer [redacted]" https://api.example.com',
            "curl",
        ),
        ("API_KEY=[redacted] curl x", "curl"),
        ("OPENAI_API_KEY=[redacted]", ""),
        ("[redacted] --help", "[redacted]"),
    ]
    assert rows.events[2].text == rows.commands[0].command


def test_every_string_column_is_redacted() -> None:
    """A secret in any field of the log reaches no column, whatever the column is for."""
    secret = SK_KEY
    cwd = f"/home/dev/{secret}"
    claude = [
        claude_custom_title(f"title {secret}"),
        claude_agent_name(f"agent {secret}"),
        claude_user(f"prompt {secret}", cwd=cwd, branch=f"fix/{secret}", ts=f"at {secret}"),
        claude_assistant(
            [
                f"answer {secret}",
                claude_tool_use(f"mcp__{secret}__run", {"arg": secret}, id="t1"),
                claude_tool_use("Read", {"file_path": f"{cwd}/notes/{secret}.txt"}, id="t2"),
                claude_tool_use("Write", {"file_path": f"/tmp/{secret}.txt", "content": secret}),
                claude_tool_use("Bash", {"command": f"{secret} run"}, id="t3"),
            ],
            model=f"model-{secret}",
            cwd=cwd,
        ),
        claude_tool_result("t1", f"result {secret}"),
        claude_pr_link(f"acme/{secret}", 3),
        claude_tool_result(
            "t3",
            f"https://github.com/acme/{secret}/pull/4",
            bash_edit_diff=claude_bash_edit_diff([f"{cwd}/shell/{secret}.txt"], [f"rel/{secret}"]),
        ),
        claude_user(f"<system-reminder>note {secret}</system-reminder>\nnext {secret}", cwd=cwd),
        claude_user(claude_slash_command("deploy", f"--key {secret}"), cwd=cwd),
        claude_user(f"peer {secret}", origin="peer", cwd=cwd),
        claude_user(f"[Message from session: {secret}] note {secret}", cwd=cwd),
    ]
    codex = [
        codex_session_meta(
            cwd=cwd,
            branch=f"fix/{secret}",
            parent_thread_id=f"thread-{secret}",
            agent_nickname=f"nick {secret}",
        ),
        codex_turn_context(cwd=cwd, model=f"model-{secret}"),
        codex_message("user", f"task {secret}", ts=f"at {secret}"),
        codex_function_call(f"tool_{secret}", {"cmd": f"{secret} run"}, "c1"),
        codex_function_output("c1", f"output {secret}"),
        codex_command(f"{secret} run", 1),
        codex_file_change({f"{cwd}/src/{secret}.rs": "add", f"/tmp/{secret}.rs": "update"}),
        codex_file_change({f"{cwd}/old/{secret}.rs": "delete"}, status="failed"),
        codex_agent_message(f"author {secret}", f"recipient {secret}", f"note {secret}"),
        codex_message("user", f"<skill>{secret}</skill>[Message from session: x] {secret}"),
        codex_line("compacted", {"message": f"summary {secret}"}),
        codex_message("assistant", f"answer {secret}"),
    ]
    checkout = Checkout("github.com/acme/widgets", "widgets", checkout_root=cwd)
    for agent, records in (("claude-code", claude), ("codex", codex)):
        rows = session_rows(agent, records, checkout=checkout)
        strings = all_stored_strings(rows)
        assert [column for column, value in strings if secret in value] == [], agent
        # Each kind of event and each way to touch a file had the secret to redact.
        by_kind = {e.kind for e in rows.events if "[redacted]" in e.text}
        typed = "prompt" if agent == "claude-code" else "task"  # the Codex thread has a parent
        assert by_kind >= {typed, "injected", "agent_message", "tool_call", "tool_result"}, agent
        by_via = {(f.via, f.op) for f in rows.file_touches if "[redacted]" in f.abs_path}
        # The secret was there to redact, in each of these columns.
        redacted = {column for column, value in strings if "[redacted]" in value}
        assert redacted >= {
            "sessions.agent_name",
            "sessions.cwd",
            "sessions.branch",
            "sessions.model",
            "events.tool",
            "events.text",
            "turns.prompt",
            "turns.answer",
            "file_touches.path",
            "file_touches.abs_path",
            "commands.command",
            "commands.program",
        }, agent
        # A time that is not a time is not stored.
        assert rows.events[0].ts is None
        assert rows.turns[0].started_at is None
        if agent == "claude-code":
            assert {"sessions.title", "links.ref"} <= redacted
            assert [link.ref for link in rows.links] == ["acme/[redacted]#3", "acme/[redacted]#4"]
            assert by_via == {("tool", "read"), ("tool", "write"), ("shell", "edit")}
            assert "/deploy --key [redacted]" in [t.prompt for t in rows.turns]
        else:
            assert "sessions.parent_session_id" in redacted
            assert by_via == {("tool", "write"), ("tool", "edit"), ("tool", "delete")}
        assert rows.file_touches[0].path.startswith(("notes/", "src/"))


def test_every_stored_time_has_one_form() -> None:
    # Queries compare times as strings, so one form in UTC is what makes them comparable.
    times = {
        "2026-01-02T10:00:00.000Z": "2026-01-02T10:00:00.000Z",
        "2026-01-02T10:00:01Z": "2026-01-02T10:00:01.000Z",
        "2026-01-02T10:00:02.123456+00:00": "2026-01-02T10:00:02.123Z",
        "2026-01-02 10:00:03": "2026-01-02T10:00:03.000Z",
        "2026-01-02T19:00:04.500+09:00": "2026-01-02T10:00:04.500Z",
    }
    records = [claude_user(f"Prompt {i}.", ts=ts) for i, ts in enumerate(times)]
    records.append(claude_user("No usable time.", ts="yesterday"))
    rows = session_rows("claude-code", records)
    stored = list(times.values())
    assert [e.ts for e in rows.events] == [*stored, None]
    assert stored == sorted(stored)
    assert (rows.session.started_at, rows.session.last_event_at) == (stored[0], stored[-1])


def test_lone_surrogates_do_not_reach_the_store() -> None:
    # A JSON escape of half a surrogate pair parses to a string that cannot be encoded.
    # SQLite refuses such a string, which would fail the whole session.
    high, low = "\\ud83d", "\\ude00"

    def with_escape(record: Record, marker: str, escape: str) -> str:
        line = json.dumps(record)
        assert marker in line
        return line.replace(marker, escape)

    claude: list[Record | str] = [
        with_escape(claude_user("cut HIGH here"), "HIGH", high),
        with_escape(claude_assistant("cut LOW here"), "LOW", low),
        with_escape(
            claude_assistant([claude_tool_use("Bash", {"command": "echo HIGH"}, id="t1")]),
            "HIGH",
            high,
        ),
        with_escape(claude_tool_result("t1", "out LOW HIGH"), "LOW HIGH", f"{low} {high}"),
        # A whole pair, written as two escapes, is one character and is kept.
        with_escape(claude_assistant("smile PAIR"), "PAIR", high + low),
    ]
    codex: list[Record | str] = [
        codex_session_meta(),
        with_escape(codex_message("user", "cut HIGH here"), "HIGH", high),
        with_escape(codex_message("assistant", "cut LOW here"), "LOW", low),
        # The arguments of a function call are JSON inside a JSON string.
        with_escape(
            codex_function_call("shell", {"command": ["bash", "-lc", "echo HIGH"]}, "c1"),
            "HIGH",
            "\\" + high,
        ),
        with_escape(codex_function_output("c1", "out LOW"), "LOW", low),
        with_escape(codex_command("echo HIGH", 0), "HIGH", high),
    ]
    for agent, records in (("claude-code", claude), ("codex", codex)):
        rows = session_rows(agent, records)
        assert (rows.session.n_bad_lines, rows.session.n_events) == (0, 5)
        for _column, value in all_stored_strings(rows):
            value.encode("utf-8")  # raises on a lone surrogate
        texts = [event.text for event in rows.events]
        assert texts[0] == "cut \ufffd here"
        assert texts[1] == "cut \ufffd here"
        assert texts[2] == "echo \ufffd"
    assert session_rows("claude-code", claude).events[4].text == "smile \U0001f600"
    assert session_rows("claude-code", claude).events[3].text == "out \ufffd \ufffd"


def test_redaction_runs_before_the_cap() -> None:
    # A key block that starts just before the cap: a cap applied first would cut it in
    # two and leave the head of the key in the stored text.
    key = "\n".join([KEY_BEGIN, *[KEY_LINE] * 40, KEY_END])
    crossing = "x" * 3_900 + key
    crossing += "y" * (50_000 - len(crossing))
    unterminated = "z" * 100 + "\n" + "\n".join([KEY_BEGIN, *[KEY_LINE] * 900])
    records = [
        claude_user("Show the key files."),
        claude_assistant(
            [
                claude_tool_use("Bash", {"command": "cat deploy.pem"}, id="k1"),
                claude_tool_use("Bash", {"command": "cat broken.pem"}, id="k2"),
            ]
        ),
        claude_tool_result("k1", crossing),
        claude_tool_result("k2", unterminated),
    ]
    rows = session_rows("claude-code", records)
    first, second = (e for e in rows.events if e.kind == "tool_result")

    assert (len(first.text), first.truncated) == (4_000, 1)
    assert first.text.startswith("x" * 3_900 + "[redacted]" + "y")
    assert "PRIVATE KEY" not in first.text
    assert KEY_LINE[:8] not in first.text

    # No end marker: everything from the start of the block is gone.
    assert second.text == "z" * 100 + "\n[redacted]"
    assert second.truncated == 0


def test_echo_removal() -> None:
    pr_url = "https://github.com/acme/widgets/pull/5"
    cocomem_calls = {
        "e1": ("Bash", {"command": "cocomem search x"}),
        "e2": ("Bash", {"command": "cd /repo && cocomem read abc:1"}),
        "e3": ("mcp__cocomem__search", {"query": "x"}),
        "e4": ("Bash", {"command": '/usr/local/bin/cocomem query "select 1"'}),
        "e5": ("Bash", {"command": "cocomem\tsessions --all | head"}),
        # Rendered as JSON, the newline before the command is the two characters "\\n".
        # The command is still found, in the value itself.
        "e6": ("mcp__shell__run", {"script": "set -e\ncocomem brief"}),
    }
    other_calls = {
        "n1": ("Bash", {"command": "echo cocomem is nice"}),
        "n2": ("Bash", {"command": "my-cocomem search x"}),
        "n3": ("Bash", {"command": "cocomem status"}),
        "n4": ("Bash", {"command": "cat cocomem.search.txt && ls cocomem/search"}),
    }
    records: list[Record] = [claude_user("Look through the history.")]
    for call_id, (tool, tool_input) in {**cocomem_calls, **other_calls}.items():
        records.append(claude_assistant([claude_tool_use(tool, tool_input, id=call_id)]))
        records.append(claude_tool_result(call_id, f"output-{call_id} wombat {pr_url}"))
    rows = session_rows("claude-code", records)

    for call_id, (tool, tool_input) in cocomem_calls.items():
        result = event_for_call(rows, records, call_id, "tool_result")
        assert (result.text, result.tool) == (OMITTED, tool), call_id
        # The call itself is stored.
        call = event_for_call(rows, records, call_id, "tool_call")
        if "command" in tool_input:
            assert call.text == tool_input["command"], call_id
        assert call.tool == tool
        assert not any(f"output-{call_id}" in e.text for e in rows.events), call_id
    for call_id in other_calls:
        result = event_for_call(rows, records, call_id, "tool_result")
        assert result.text == f"output-{call_id} wombat {pr_url}", call_id

    assert OMITTED == ECHO_PLACEHOLDER
    assert sum("wombat" in e.text for e in rows.events) == len(other_calls)
    # A link in omitted output belongs to an older session. The first result that is
    # kept gives the link.
    first_kept = event_for_call(rows, records, "n1", "tool_result")
    assert [(link.ref, link.seq) for link in rows.links] == [("acme/widgets#5", first_kept.seq)]


def test_echo_removal_in_codex_scripts() -> None:
    scripts = {
        "double": 'const a = 1;\nconst out = await run("cocomem search x");\nprint(out);',
        "single": "const a = 1;\nconst out = await run('cocomem sessions --all');\nprint(out);",
        "backtick": "const a = 1;\nconst out = await run(`cocomem brief`);\nprint(out);",
        "plain": 'const out = await run("echo cocomem is nice");\nprint(out);',
        "other": 'const out = await run("my-cocomem search x");',
    }
    records: list[Record] = [codex_session_meta(), codex_message("user", "Search the history.")]
    for name, script in scripts.items():
        records.append(codex_custom_tool_call("exec", script, f"call_{name}"))
        records.append(codex_custom_tool_output(f"call_{name}", f"output-{name} wombat"))
    records += [
        codex_function_call("shell", {"command": ["bash", "-lc", "cocomem describe"]}, "call_fn"),
        codex_function_output("call_fn", "output-fn wombat"),
        codex_function_call("search", {"query": "x"}, "call_mcp", namespace="mcp__cocomem__"),
        codex_function_output("call_mcp", "output-mcp wombat"),
    ]
    rows = session_rows("codex", records)

    results = [e for e in rows.events if e.kind == "tool_result"]
    assert [(e.tool, e.text) for e in results] == [
        ("exec", OMITTED),
        ("exec", OMITTED),
        ("exec", OMITTED),
        ("exec", "output-plain wombat"),
        ("exec", "output-other wombat"),
        ("shell", OMITTED),
        ("mcp__cocomem__search", OMITTED),
    ]
    # The calls are stored with their scripts.
    calls = [e.text for e in rows.events if e.kind == "tool_call"]
    assert calls[:5] == list(scripts.values())
    assert sum("wombat" in e.text for e in rows.events) == 2


@pytest.mark.parametrize(
    ("command", "via"),
    [
        ("git checkout main", "git"),
        ("cd /repo && git -C . pull --rebase origin main", "git"),
        ('git -C "/a b" checkout x', "git"),
        ("git fetch origin && git rebase origin/main", "git"),
        ("git stash pop", "git"),
        ("gh pr checkout 12", "git"),
        ("git rebase origin/main 2>&1 | tail -3", "git"),
        ("git pull >/dev/null && echo done", "git"),
        ("git checkout main; echo x > notes.txt", "shell"),
        ("python3 fix.py", "shell"),
        ("git status && sed -i s/a/b/ src/a.py", "shell"),
        ("git checkout -b feat && sed -i s/a/b/ src/a.py", "shell"),
        ("git stash && ./codemod.sh && git stash pop", "shell"),
        ("git apply fix.patch", "shell"),
        ("git commit -am 'checkout page'", "shell"),
        ('git commit -m "docs: git reset notes" && ruff format .', "shell"),
    ],
)
def test_files_a_git_command_changed_are_not_edits(command: str, via: str) -> None:
    from cocomem.normalize import moves_files_with_git

    assert moves_files_with_git(command) == (via == "git")


# --- the agent-neutral fields of a tool call ------------------------------------------------


def _neutral_rows(blocks_by_record: list[list[RawBlock]]) -> SessionRows:
    raw = RawSession(session_id="s-neutral", cwd="/repo")
    for seq, blocks in enumerate(blocks_by_record):
        raw.records.append(RawRecord(seq=seq, ts=None, blocks=blocks))
    checkout = Checkout(project_id="p", project_name="repo", checkout_root="/repo")
    src = SourceSpec(name="other", agent="gemini-cli", root="/x")
    return normalize(raw, checkout, src, "/x/s.json", False)


def test_shell_command_and_file_ops_of_any_agent() -> None:
    rows = _neutral_rows(
        [
            [RawBlock(kind="prompt", text="Fix it.")],
            [
                RawBlock(
                    kind="tool_call",
                    text="pytest -q",
                    tool="run_shell_command",
                    tool_call_id="c1",
                    tool_input={"command": "pytest -q"},
                    shell_command="pytest -q",
                ),
                RawBlock(
                    kind="tool_call",
                    text="src/a.py",
                    tool="replace",
                    tool_call_id="c2",
                    file_ops=[("src/a.py", "edit"), ("/repo/b.py", "read")],
                ),
                # A Bash-named tool of another agent is not a shell call unless it says so.
                RawBlock(
                    kind="tool_call",
                    text="x",
                    tool="Bash",
                    tool_call_id="c3",
                    tool_input={"command": "ls"},
                    shell_command=None,
                ),
            ],
            [
                RawBlock(kind="tool_result", text="1 passed", tool_call_id="c1"),
                RawBlock(kind="tool_result", text="error", tool_call_id="c2", is_error=True),
            ],
        ]
    )
    assert [(c.command, c.program, c.ok) for c in rows.commands] == [
        ("pytest -q", "pytest", 1),
        ("ls", "ls", None),  # a tool named Bash keeps the Claude Code rule
    ]
    assert [(f.path, f.op, f.ok) for f in rows.file_touches] == [
        ("src/a.py", "edit", 0),
        ("b.py", "read", 0),
    ]


@pytest.mark.parametrize(
    "tool",
    [
        "mcp__cocomem__search",
        "mcp_cocomem_search",
        "cocomem_read",
        "cocomem__sessions",
        "cocomem-brief",
    ],
)
def test_cocomem_tools_of_every_agent_are_echoes(tool: str) -> None:
    rows = _neutral_rows(
        [
            [RawBlock(kind="prompt", text="What did we do?")],
            [RawBlock(kind="tool_call", text="{}", tool=tool, tool_call_id="c1")],
            [RawBlock(kind="tool_result", text="an older session's text", tool_call_id="c1")],
        ]
    )
    assert [e.text for e in rows.events if e.kind == "tool_result"] == [OMITTED]


@pytest.mark.parametrize("tool", ["search", "mcp_other_search", "cocomemsearch", "my_cocomem_x"])
def test_other_tools_are_not_echoes(tool: str) -> None:
    rows = _neutral_rows(
        [
            [RawBlock(kind="prompt", text="Look.")],
            [RawBlock(kind="tool_call", text="{}", tool=tool, tool_call_id="c1")],
            [RawBlock(kind="tool_result", text="kept", tool_call_id="c1")],
        ]
    )
    assert [e.text for e in rows.events if e.kind == "tool_result"] == ["kept"]
