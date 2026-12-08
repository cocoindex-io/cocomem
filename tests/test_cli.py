"""The command line, end to end: setup, the read commands, and the settings commands."""

from __future__ import annotations

import json
import os
import re
import shlex
import sqlite3
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

import builders
from cocomem import cli, discovery
from cocomem.cli import app
from cocomem.daemon import client, protocol, service
from cocomem.paths import Paths
from cocomem.settings import Settings, SettingsError, load_settings, save_settings
from store_builder import Cmd, Ev, add_session, create_store

runner = CliRunner()


def cocomem(*args: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    """Run the real command in a child process, as a user or an agent would."""
    return subprocess.run(
        [sys.executable, "-m", "cocomem", *args],
        capture_output=True,
        text=True,
        cwd=cwd,
        timeout=120,
        check=False,
    )


@pytest.fixture
def agent_homes(cocomem_home: Paths) -> Iterator[Path]:
    """A home with one Claude Code session and one Codex session, and a daemon to stop."""
    home = Path(os.environ["HOME"])
    builders.write_jsonl(
        builders.claude_session_path(home / ".claude" / "projects"), builders.sample_claude_main()
    )
    builders.write_jsonl(builders.codex_session_path(home / ".codex"), builders.sample_codex())
    try:
        yield home
    finally:
        if cocomem_home.settings.exists():
            client.stop_running_daemon(cocomem_home)


def test_not_set_up(cocomem_home: Paths) -> None:
    for args in (["search", "x"], ["read", "abc"], ["sessions"], ["query", "select 1"], ["brief"]):
        result = runner.invoke(app, args)
        assert result.exit_code == 2, args
        assert "cocomem is not set up. Run: cocomem init" in result.output
    assert runner.invoke(app, ["status"]).exit_code == 2
    assert runner.invoke(app, ["--help"]).exit_code == 0
    assert runner.invoke(app, ["describe"]).exit_code == 0
    # Hooks never block an agent session: nothing printed, status 0.
    for args in (["brief", "--hook"], ["hook", "post-compact"]):
        result = runner.invoke(app, args)
        assert result.exit_code == 0 and result.output == ""


def test_discovery(cocomem_home: Paths) -> None:
    home = Path(os.environ["HOME"])
    for profile in (".claude", ".claude-x"):
        builders.write_jsonl(
            builders.claude_session_path(home / profile / "projects"), builders.sample_claude_main()
        )
    (home / ".claude-y").symlink_to(home / ".claude-x")
    builders.write_jsonl(builders.codex_session_path(home / ".codex"), builders.sample_codex())

    found = [f for f in discovery.discover() if f.supported]
    assert sorted((f.agent, f.name, f.n_sessions) for f in found) == [
        ("claude-code", "claude", 1),
        ("claude-code", "claude-x", 1),
        ("codex", "codex", 1),
    ]
    specs = tuple(f.source().spec() for f in found)
    assert list(discovery.duplicate_session_ids(specs).values()) == [["claude", "claude-x"]] or [
        sorted(v) for v in discovery.duplicate_session_ids(specs).values()
    ] == [["claude", "claude-x"]]


@pytest.mark.daemon
def test_init_yes_end_to_end(cocomem_home: Paths, agent_homes: Path) -> None:
    result = cocomem("init", "--yes")
    assert result.returncode == 0, result.stderr + result.stdout
    assert "2 sessions" in result.stdout

    settings = load_settings(cocomem_home)
    assert [(s.name, s.agent, s.enabled) for s in settings.sources] == [
        ("claude", "claude-code", True),
        ("codex", "codex", True),
    ]
    before = cocomem_home.settings.read_text()

    listed = cocomem("sessions", "--all")
    assert listed.returncode == 0 and len(listed.stdout.strip().splitlines()) == 2

    hits = json.loads(cocomem("search", "--all", "--json", "lexer").stdout)["hits"]
    assert hits, "the Codex fixture mentions the lexer"
    address = f"{hits[0]['short_id']}:{hits[0]['seq']}"
    shown = cocomem("read", address)
    assert shown.returncode == 0 and "lexer" in shown.stdout

    project = json.loads(cocomem("query", "--json", "select project_id from sessions").stdout)
    brief = cocomem("brief", "--project", project["rows"][0][0])
    assert brief.stdout.startswith("Notes from earlier sessions in this project.")

    refused = cocomem("query", "delete from sessions")
    assert refused.returncode == 2
    assert "TABLE events" in cocomem("describe").stdout

    assert cocomem("init", "--yes").returncode == 0  # a second run changes nothing
    assert cocomem_home.settings.read_text() == before

    stopped = cocomem("daemon", "stop")
    assert stopped.returncode == 0 and "Stopped" in stopped.stdout


@pytest.mark.daemon
def test_read_works_when_the_daemon_cannot_start(
    cocomem_home: Paths, agent_homes: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert cocomem("init", "--yes").returncode == 0
    client.stop_running_daemon(cocomem_home)

    monkeypatch.setenv(
        "COCOMEM_TEST_DAEMON_CMD", json.dumps([sys.executable, "-c", "raise SystemExit(7)"])
    )
    result = cocomem("sessions", "--all")
    assert result.returncode == 0 and len(result.stdout.strip().splitlines()) == 2
    assert "warning" in result.stderr

    monkeypatch.setenv("COCOMEM_NO_DAEMON", "1")
    quiet = cocomem("sessions", "--all")
    assert quiet.returncode == 0 and quiet.stderr == ""


# --- the read commands, over a store built by hand ------------------------------------------

FIRST = "3f9a1c2b-aaaa-4222-8333-444444444444"
SECOND = "7bc80254-bbbb-4222-8333-444444444444"


@pytest.fixture
def indexed(cocomem_home: Paths, monkeypatch: pytest.MonkeyPatch) -> Paths:
    """A store with two sessions, set up, and no daemon to wait for."""
    conn = create_store(cocomem_home)
    add_session(
        conn,
        FIRST,
        [
            Ev("prompt", "is the wallaby test flaky"),
            Ev("tool_call", "pytest -q", tool="Bash"),
            Ev("tool_result", "wallaby: 1 failed", tool="Bash", is_error=True, call_seq=1),
            Ev("answer", "yes, the wallaby test fails one time in ten"),
        ],
        started_at="2026-11-20T10:00:00Z",
        started_by="user",
        commands=[Cmd(seq=1, command="pytest -q", ok=False)],
    )
    add_session(
        conn,
        SECOND,
        [Ev("agent_message", "look at the wallaby test again"), Ev("answer", "wallaby fixed")],
        started_at="2026-11-28T10:00:00Z",
        started_by="agent",
    )
    conn.close()
    save_settings(cocomem_home, Settings())
    monkeypatch.setenv("COCOMEM_NO_DAEMON", "1")
    return cocomem_home


def test_search_sorts_by_time_and_takes_a_range_of_records(indexed: Paths) -> None:
    def addresses(*options: str) -> list[str]:
        result = cocomem("search", "--all", "wallaby", *options)
        assert result.returncode == 0, result.stderr
        return [line.split()[0] for line in result.stdout.splitlines() if line[:1].strip()]

    first, second = FIRST[:8], SECOND[:8]
    assert addresses("--sort", "newest") == [f"{second}:1", f"{second}:0", f"{first}:3"] + [
        f"{first}:2",
        f"{first}:0",
    ]
    assert addresses("--sort", "oldest", "-n", "2") == [f"{first}:0", f"{first}:2", "Hits"]
    assert addresses("--sort", "oldest", "-n", "2", "--offset", "4") == [f"{second}:1"]
    assert addresses("--session", first, "--from", "1", "--to", "2") == [f"{first}:2"]
    assert addresses("--kind", "agent_message") == [f"{second}:0"]
    as_json = json.loads(cocomem("search", "--all", "--json", "--sort", "oldest", "wallaby").stdout)
    assert (as_json["sort"], as_json["total"]) == ("oldest", 5)

    # A record number without its session is a usage error, and so is an unknown sort.
    for options in (["--from", "1"], ["--to", "2"], ["--from", "1", "--to", "2"]):
        refused = cocomem("search", "--all", "wallaby", *options)
        assert refused.returncode == 2 and refused.stdout == "", options
        assert "--session" in refused.stderr
    assert cocomem("search", "--all", "wallaby", "--sort", "latest").returncode == 2


def test_search_counts(indexed: Paths) -> None:
    def count(*options: str) -> str:
        result = cocomem("search", "--all", "wallaby", "--count", *options)
        assert result.returncode == 0, result.stderr
        return result.stdout

    first, second = FIRST[:8], SECOND[:8]
    assert count() == "5 events match.\n"
    assert count("--since", "2026-11-25") == "2 events match.\n"
    assert count("--session", first, "--from", "1") == "2 events match.\n"
    assert count("--by", "session").splitlines() == [
        "5 events match, in 2 sessions.",
        f"3  {first}  latest 2026-11-20 10:03  app",
        f"2  {second}  latest 2026-11-28 10:01  app",
    ]
    assert count("--by", "kind").splitlines() == [
        "5 events match, in 4 kinds.",
        "2  answer",
        "1  agent_message",
        "1  prompt",
        "1  tool_result",
    ]
    assert count("--by", "day").splitlines()[1:] == ["2  2026-11-28", "3  2026-11-20"]
    assert count("--by", "project").splitlines()[1:] == ["5  github.com/acme/app"]
    assert count("--by", "kind", "-n", "1").splitlines()[1:] == [
        "2  answer",
        "These are the 1 largest of 4 kinds. Raise -n to see more.",
    ]
    as_json = json.loads(count("--by", "session", "--json"))
    assert (as_json["count"], as_json["n_groups"]) == (5, 2)
    assert [g["count"] for g in as_json["groups"]] == [3, 2]
    assert json.loads(count("--json")) == {"count": 5, "other_projects_hits": None}
    assert cocomem("search", "--all", "wallaby", "--count", "--by", "month").returncode == 2


THIRD = "c0ffee00-cccc-4222-8333-444444444444"
HIT_LINE = re.compile(r"^[0-9a-f]{8}:\d+  ")
TURN_LINE = re.compile(r"^  (\d+)  [0-9a-f]{8}:\d+  ")


def printed(command: str) -> list[str]:
    """The lines a printed ``cocomem`` command prints, run with the words a shell would pass."""
    words = shlex.split(command)
    assert words[0] == "cocomem"
    result = runner.invoke(app, words[1:])
    assert result.exit_code == 0, result.output
    return result.stdout.splitlines()


# The command a cut output ends with: after the first ": " that is followed by it.
NEXT_COMMAND = re.compile(r": (cocomem (?:search|read) .*)$")


def follow(command: str, item: re.Pattern[str]) -> tuple[list[str], list[str]]:
    """Run a command, then the command its output ends with, until it ends with none.

    Returns the lines that match ``item``, and the last line of each page.
    """
    items: list[str] = []
    last_lines: list[str] = []
    for _ in range(50):
        lines = printed(command)
        items += [line for line in lines if item.match(line)]
        last_lines.append(lines[-1])
        found = NEXT_COMMAND.search(lines[-1])
        if found is None:
            return items, last_lines
        command = found.group(1)
    raise AssertionError("the next pages do not end")


def run_in_bash(command: str) -> list[str]:
    """What a shell prints for a command exactly as cocomem printed it."""
    bin_dir = str(Path(sys.executable).parent)  # where this checkout's cocomem is installed
    env = {**os.environ, "PATH": bin_dir + os.pathsep + os.environ.get("PATH", "")}
    shell = subprocess.run(
        ["bash", "-c", command], capture_output=True, text=True, env=env, timeout=120
    )
    assert shell.returncode == 0, shell.stderr
    return shell.stdout.splitlines()


def test_a_cut_list_ends_with_the_command_for_the_next_page(indexed: Paths) -> None:
    conn = sqlite3.connect(indexed.store_db, isolation_level=None)
    add_session(
        conn,
        THIRD,
        [Ev("prompt", f"kangaroo question {n}") for n in range(30)],
        started_at="2026-11-25T10:00:00Z",
    )
    conn.close()

    # Search: a cut page ends with the command for the rest, and the rest ends with none.
    hits, last_lines = follow("cocomem search wallaby --all -n 2", HIT_LINE)
    assert last_lines[0] == (
        "Hits 1-2 of 5, best matches first. A question about every match "
        "(how many, list all, in what order) "
        "needs the other 3: cocomem search wallaby --all -n 3 --offset 2"
    )
    assert len(last_lines) == 2 and "cocomem search" not in last_lines[1]
    whole = printed("cocomem search wallaby --all")
    assert hits == [line for line in whole if HIT_LINE.match(line)] and len(hits) == 5
    assert "cocomem search" not in "\n".join(whole) and "Hits" not in "\n".join(whole)

    # The words, the filters and the order are all in the command.
    first = "cocomem search kangaroo question --all --kind prompt --since 2026-11-01 "
    hits, last_lines = follow(first + "--sort oldest -n 8", HIT_LINE)
    assert last_lines[0] == (
        "Hits 1-8 of 30, oldest first. A question about every match "
        "(how many, list all, in what order) needs the other 22: "
        "cocomem search 'kangaroo question' --all --kind prompt --since 2026-11-01 "
        "--sort oldest -n 22 --offset 8"
    )
    assert [line.split()[0] for line in hits] == [f"{THIRD[:8]}:{n}" for n in range(30)]
    # A query that starts with "-" comes after "--", so it is not read as an option.
    hits, last_lines = follow("cocomem search --all -- -kangaroo", HIT_LINE)
    assert last_lines[0].endswith(
        "needs the other 20: cocomem search --all -n 20 --offset 10 -- -kangaroo"
    )
    assert len(set(hits)) == 30

    # A shell runs the command as it is printed.
    command = NEXT_COMMAND.search(last_lines[0]).group(1)  # type: ignore[union-attr]
    assert run_in_bash(command) == printed(command)

    # The list of every match: one line each, oldest first, paged within --max-chars.
    listed, last_lines = follow(first + "--list --max-chars 400", HIT_LINE)
    assert [line.split()[0] for line in listed] == [f"{THIRD[:8]}:{n}" for n in range(30)]
    assert listed[0] == f"{THIRD[:8]}:0  2026-11-25 10:00  prompt  kangaroo question 0"
    assert len(last_lines) > 2 and last_lines[-1].endswith("of 30, oldest first. No more.")
    first_page = [
        line for line in printed(first + "--list --max-chars 400") if HIT_LINE.match(line)
    ]
    command = NEXT_COMMAND.search(last_lines[0]).group(1)  # type: ignore[union-attr]
    assert command == (
        "cocomem search 'kangaroo question' --all --kind prompt --since 2026-11-01 --list "
        f"--max-chars 400 --offset {len(first_page)}"
    )
    assert run_in_bash(command) == printed(command)

    # The user's standing instructions: in short pages, each command run by a shell.
    conn = sqlite3.connect(indexed.store_db, isolation_level=None)
    add_session(
        conn,
        "d00dfeed-dddd-4222-8333-444444444444",
        [
            Ev("prompt" if n % 2 == 0 else "answer", f"always check the gauge {n} first")
            for n in range(160)
        ],
        started_at="2026-11-26T10:00:00Z",
    )
    conn.close()
    command = "cocomem search gauge --all --instructions"
    marked, last_lines = follow(command, HIT_LINE)
    # Only the prompts, newest first, each once, across the pages.
    assert [int(line.split()[0].split(":")[1]) for line in marked] == list(range(158, -1, -2))
    first_page = [line for line in printed(command) if HIT_LINE.match(line)]
    next_page = f"{command} --offset {len(first_page)}"
    assert len(last_lines) > 1 and last_lines[0] == (
        f"Marked prompts 1-{len(first_page)} of 80, best topic matches first, "
        f"then the rest newest first. Next page: {next_page}"
    )
    assert last_lines[-1].endswith(
        "of 80, best topic matches first, then the rest newest first. No more."
    )
    # The command works as printed, in a shell.
    assert run_in_bash(next_page) == printed(next_page)
    # A longer page when asked for.
    longer = printed(f"{command} --max-chars 24000")
    assert [line for line in longer if HIT_LINE.match(line)] == marked
    assert runner.invoke(app, ["search", "--all"]).exit_code == 2

    # The turns of a session: the list stops at --max-chars, and goes on with --turns-from.
    turns, last_lines = follow(f"cocomem read {THIRD[:8]} --max-chars 500", TURN_LINE)
    numbers = [int(found.group(1)) for line in turns if (found := TURN_LINE.match(line))]
    assert numbers == list(range(30))
    assert len(last_lines) > 2 and "Next page" not in last_lines[-1]
    first_page = re.fullmatch(
        rf"Turns 0-(\d+) of 30\. Next page: cocomem read {THIRD} --turns-from (\d+) "
        r"--max-chars 500",
        last_lines[0],
    )
    assert first_page is not None
    assert int(first_page.group(2)) == int(first_page.group(1)) + 1
    refused = runner.invoke(app, ["read", THIRD[:8], "--turns-from", "3", "--turn", "3"])
    assert refused.exit_code == 2 and "--turns-from" in refused.output


def test_query_says_when_it_reads_all_the_text(indexed: Paths) -> None:
    scan = "SELECT e.seq FROM events e WHERE e.text LIKE '%wallaby test%' ORDER BY e.ts"
    result = cocomem("query", scan)
    assert result.returncode == 0
    assert result.stdout.split() == ["seq", "---", "0", "3", "0"]
    assert result.stderr.startswith("note: this query reads the text of every row with LIKE.")
    assert "events_fts MATCH '\"wallaby test\"'" in result.stderr

    as_json = cocomem("query", "--json", scan)
    assert as_json.stderr == ""
    parsed = json.loads(as_json.stdout)
    assert parsed["rows"] == [[0], [3], [0]] and len(parsed["notes"]) == 1

    for quiet in (
        "SELECT e.seq FROM events_fts JOIN events e ON e.rowid = events_fts.rowid "
        "WHERE events_fts MATCH '\"wallaby test\"'",
        "SELECT session_id FROM sessions WHERE title LIKE '%wallaby%'",
    ):
        result = cocomem("query", quiet)
        assert result.returncode == 0 and result.stderr == "", quiet

    # The join that pairs a command with what it printed.
    printed = cocomem(
        "query",
        "--json",
        "SELECT c.command, r.text FROM commands c JOIN events r ON r.source = c.source "
        "AND r.session_id = c.session_id AND r.call_seq = c.seq AND r.call_block = c.block",
    )
    assert json.loads(printed.stdout)["rows"] == [["pytest -q", "wallaby: 1 failed"]]


def test_read_and_sessions_show_the_new_columns(indexed: Paths) -> None:
    first, second = FIRST[:8], SECOND[:8]
    shown = cocomem("read", f"{first}:2", "--around", "0").stdout.splitlines()
    assert (
        shown[2] == f"{first}:2  tool_result(Bash)  2026-11-20 10:02  turn 0  error  call {first}:1"
    )
    assert f"{second}:0  agent_message  " in cocomem("read", second, "--from", "0").stdout

    def listed(*options: str) -> list[str]:
        result = cocomem("sessions", "--all", *options)
        assert result.returncode == 0, result.stderr
        return [line.split()[0] for line in result.stdout.splitlines()]

    assert listed() == [second, first]
    assert listed("--started-by", "user") == [first]
    assert listed("--started-by", "agent") == [second]
    as_json = json.loads(cocomem("sessions", "--all", "--json").stdout)
    assert [s["started_by"] for s in as_json] == ["agent", "user"]
    refused = cocomem("sessions", "--all", "--started-by", "robot")
    assert refused.returncode == 2 and "user, agent" in refused.stderr

    described = cocomem("describe").stdout
    assert "HOW TO QUERY" in described and "VIEW event_details " in described


def test_sources_and_exclude_commands(cocomem_home: Paths) -> None:
    cocomem_home.settings.write_text(
        yaml.safe_dump(
            {
                "version": 1,
                "sources": [
                    {"name": "claude", "agent": "claude-code", "root": "~/.claude/projects"}
                ],
                "future_option": {"keep": "me"},
            }
        )
    )
    assert runner.invoke(app, ["sources", "add", "codex", "codex", "~/.codex"]).exit_code == 0
    assert runner.invoke(app, ["sources", "disable", "claude"]).exit_code == 0
    assert runner.invoke(app, ["exclude", "add", "path", "~/private/*"]).exit_code == 0
    assert runner.invoke(app, ["exclude", "add", "project", "github.com/a/b"]).exit_code == 0
    assert runner.invoke(app, ["exclude", "add", "session", "abc"]).exit_code == 0
    assert runner.invoke(app, ["exclude", "remove", "session", "abc"]).exit_code == 0

    data = yaml.safe_load(cocomem_home.settings.read_text())
    assert data["future_option"] == {"keep": "me"}
    assert [(s["name"], s["enabled"]) for s in data["sources"]] == [
        ("claude", False),
        ("codex", True),
    ]
    home = os.environ["HOME"]
    assert data["exclude"] == {
        "paths": [f"{home}/private/*"],  # as the pipeline matches it: ~ is expanded
        "projects": ["github.com/a/b"],
        "sessions": [],
    }
    # A trailing slash is not part of the path, so it is the same entry added and removed.
    assert runner.invoke(app, ["exclude", "add", "path", "~/work/"]).exit_code == 0
    assert f"{home}/work\n" in runner.invoke(app, ["exclude", "list"]).output
    assert runner.invoke(app, ["exclude", "remove", "path", "~/work"]).exit_code == 0

    listing = runner.invoke(app, ["sources", "list"]).output
    assert "disabled" in listing and "codex" in listing
    assert "github.com/a/b" in runner.invoke(app, ["exclude", "list"]).output

    # A root inside another root, and a repeated name, are refused and nothing is saved.
    saved = cocomem_home.settings.read_text()
    assert (
        runner.invoke(app, ["sources", "add", "inner", "codex", "~/.codex/sessions"]).exit_code == 2
    )
    assert runner.invoke(app, ["sources", "add", "codex", "codex", "~/other"]).exit_code == 2
    assert runner.invoke(app, ["sources", "remove", "nope"]).exit_code == 2
    # So are an agent that cocomem cannot read, and an exclusion that could match nothing.
    unknown = runner.invoke(app, ["sources", "add", "other", "claud-code", "~/other"])
    assert unknown.exit_code == 2 and "claude-code, codex" in unknown.output
    relative = runner.invoke(app, ["exclude", "add", "path", "private"])
    assert relative.exit_code == 2 and "not absolute" in relative.output
    assert cocomem_home.settings.read_text() == saved


def _write_settings(paths: Paths, data: object) -> None:
    paths.settings.write_text(yaml.safe_dump(data))


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (["a list"], "the file must be a mapping"),
        ({"sources": {"name": "x"}}, "sources must be a list"),
        ({"sources": [{"name": "a", "agent": "codex"}]}, "sources[0] needs name, agent and root"),
        ({"sources": [{"name": "a", "agent": "codex", "root": 7}]}, "sources[0].root must be"),
        (
            {"sources": [{"name": "a", "agent": "codex", "root": "/x", "enabled": "false"}]},
            "sources[0].enabled must be true or false",
        ),
        ({"sources": [{"name": "a", "agent": "cursor", "root": "/x"}]}, "must be one of"),
        ({"exclude": ["/a"]}, "exclude must be a mapping"),
        ({"exclude": {"paths": "/a"}}, "exclude.paths must be a list"),
        ({"exclude": {"paths": ["a/b"]}}, "not absolute"),
        ({"exclude": {"sessions": [7]}}, "exclude.sessions[0] must be a string"),
        ({"daemon": {"idle_timeout_minutes": "abc"}}, "daemon.idle_timeout_minutes must be"),
        ({"daemon": {"supervised": "no"}}, "daemon.supervised must be true or false"),
        ({"version": 2}, "upgrade cocomem"),
        ({"version": "one"}, "version must be a whole number"),
    ],
)
def test_settings_that_are_not_valid_name_the_key(
    cocomem_home: Paths, data: object, message: str
) -> None:
    _write_settings(cocomem_home, data)
    with pytest.raises(SettingsError) as failure:
        load_settings(cocomem_home)
    assert message in str(failure.value) and str(cocomem_home.settings) in str(failure.value)
    result = runner.invoke(app, ["sources", "list"])  # a message for the user, not a traceback
    assert result.exit_code == 2 and message in result.output


def test_unknown_settings_survive_a_save_at_every_level(cocomem_home: Paths) -> None:
    data = {
        "version": 1,
        "sources": [
            {"name": "codex", "agent": "codex", "root": "~/.codex", "enabled": True, "note": "n"}
        ],
        "exclude": {"paths": [], "projects": [], "sessions": [], "branches": ["tmp"]},
        "daemon": {
            "idle_timeout_minutes": 30.0,
            "keep_alive_with_mcp": False,
            "supervised": False,
            "log_level": "debug",
        },
        "future_option": {"keep": "me"},
    }
    _write_settings(cocomem_home, data)
    assert runner.invoke(app, ["exclude", "add", "session", "abc"]).exit_code == 0
    data["exclude"]["sessions"] = ["abc"]  # type: ignore[index]
    assert yaml.safe_load(cocomem_home.settings.read_text()) == data


# --- init, run again ------------------------------------------------------------------------


@pytest.fixture
def init_without_daemon(cocomem_home: Paths, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A home with one session of each agent; ``init`` writes the settings and stops there."""
    home = Path(os.environ["HOME"])
    builders.write_jsonl(
        builders.claude_session_path(home / ".claude" / "projects"), builders.sample_claude_main()
    )
    builders.write_jsonl(builders.codex_session_path(home / ".codex"), builders.sample_codex())
    monkeypatch.setattr(cli, "_wait_until_live", lambda paths: None)
    return home


def _sources(paths: Paths) -> list[tuple[str, str, bool]]:
    return [(s.name, s.root, s.enabled) for s in load_settings(paths).sources]


def test_init_again_finds_a_source_whose_root_is_written_another_way(
    cocomem_home: Paths, init_without_daemon: Path
) -> None:
    home = init_without_daemon
    (home / "link").symlink_to(home / ".claude")
    _write_settings(
        cocomem_home,
        {
            "sources": [
                # The same folders that discovery finds: one absolute, one through a link.
                {"name": "mine", "agent": "codex", "root": str(home / ".codex")},
                {
                    "name": "work",
                    "agent": "claude-code",
                    "root": str(home / "link" / "projects"),
                    "enabled": False,
                },
            ]
        },
    )
    before = _sources(cocomem_home)
    result = runner.invoke(app, ["init", "--yes"])
    assert result.exit_code == 0, result.output
    assert _sources(cocomem_home) == before  # no second source, and the choices are kept


def test_init_again_gives_a_new_source_a_name_that_is_free(
    cocomem_home: Paths, init_without_daemon: Path
) -> None:
    _write_settings(
        cocomem_home,
        {"sources": [{"name": "claude", "agent": "claude-code", "root": "/elsewhere/projects"}]},
    )
    result = runner.invoke(app, ["init", "--yes"])
    assert result.exit_code == 0, result.output
    assert _sources(cocomem_home) == [
        ("claude", "/elsewhere/projects", True),
        # Found now, and not chosen by anyone: added, not enabled.
        ("claude-2", "~/.claude/projects", False),
        ("codex", "~/.codex", False),
    ]
    assert runner.invoke(app, ["init", "--yes"]).exit_code == 0
    assert len(_sources(cocomem_home)) == 3


# --- what the commands say when something is wrong -----------------------------------------


def _status(phase: str, errors: list[str]) -> protocol.StatusOk:
    return protocol.StatusOk(phase=phase, instance_id="i", store_id="s", errors=errors)


def test_a_failed_update_is_reported_and_not_waited_for(
    cocomem_home: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_settings(cocomem_home, {"sources": []})
    failed = _status(protocol.PHASE_FAILED, ["the live update stopped: RuntimeError: boom"])
    monkeypatch.setattr(client, "status", lambda paths=None: failed)
    monkeypatch.setattr(client, "request_rebuild", lambda paths=None: None)

    for command in (["reindex"], ["status"], ["daemon", "status"]):
        result = runner.invoke(app, command)
        assert result.exit_code == 1, command
        assert "the live update stopped: RuntimeError: boom" in result.output
    report = runner.invoke(app, ["doctor"])
    assert report.exit_code == 1
    assert "problem  the daemon no longer updates the index" in report.output
    assert "RuntimeError: boom" in report.output


def test_a_daemon_that_cannot_be_reached_is_an_error_not_a_traceback(
    cocomem_home: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_settings(cocomem_home, {"sources": []})

    def unreachable(paths: Paths | None = None) -> None:
        raise client.DaemonStartError("The cocomem daemon could not be started (no).")

    for name in ("status", "request_rebuild", "restart_daemon", "stop_running_daemon"):
        monkeypatch.setattr(client, name, unreachable)
    for command in (["status"], ["reindex"], ["daemon", "restart"], ["daemon", "stop"]):
        result = runner.invoke(app, command)
        assert result.exit_code == 1 and "could not be started" in result.output, command
        assert not isinstance(result.exception, client.DaemonError), command


def test_daemon_install_that_fails_exits_with_an_error(
    cocomem_home: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_settings(cocomem_home, {"sources": []})

    def refuse(paths: Paths) -> list[str]:
        raise service.ServiceError("launchctl said no")

    monkeypatch.setattr(service, "install_service", refuse)
    monkeypatch.setattr(service, "uninstall_service", refuse)
    for command in ("install", "uninstall"):
        result = runner.invoke(app, ["daemon", command])
        assert result.exit_code == 1 and "launchctl said no" in result.output


def test_install_into_settings_that_are_not_json_changes_nothing(cocomem_home: Paths) -> None:
    profile = Path(os.environ["HOME"]) / ".claude"
    profile.mkdir()
    (profile / "settings.json").write_text("{bad")
    for command in ("install", "uninstall"):
        result = runner.invoke(app, [command, "claude-code", "--profile", str(profile)])
        assert result.exit_code == 1 and "is not valid JSON" in result.output
        assert [p.name for p in profile.iterdir()] == ["settings.json"]
    assert runner.invoke(app, ["install", "cursor", "--profile", str(profile)]).exit_code == 2


def test_install_uses_the_enabled_sources(cocomem_home: Paths) -> None:
    home = Path(os.environ["HOME"])
    _write_settings(
        cocomem_home,
        {
            "sources": [
                {"name": "claude", "agent": "claude-code", "root": "~/.claude/projects"},
                {
                    "name": "old",
                    "agent": "claude-code",
                    "root": "~/.claude-old/projects",
                    "enabled": False,
                },
                {"name": "codex", "agent": "codex", "root": "~/.codex"},
            ]
        },
    )
    assert runner.invoke(app, ["install", "claude-code"]).exit_code == 0
    assert (home / ".claude" / "skills" / "cocomem" / "SKILL.md").exists()
    assert not (home / ".claude-old").exists() and not (home / ".codex").exists()
    assert runner.invoke(app, ["install", "codex"]).exit_code == 0
    assert (home / ".codex" / "AGENTS.md").exists()
    assert runner.invoke(app, ["uninstall", "claude-code"]).exit_code == 0
    assert not (home / ".claude" / "skills").exists() or not any(
        (home / ".claude" / "skills").iterdir()
    )


def test_daemon_stop_is_refused_under_a_login_service(cocomem_home: Paths) -> None:
    cocomem_home.settings.write_text(
        yaml.safe_dump({"version": 1, "sources": [], "daemon": {"supervised": True}})
    )
    result = runner.invoke(app, ["daemon", "stop"])
    assert result.exit_code == 2
    assert "login service" in result.output and "daemon restart" in result.output


def test_doctor_file_shows_what_a_session_file_gives(cocomem_home: Paths) -> None:
    home = Path(os.environ["HOME"])
    codex_file = builders.compress_file(
        builders.write_jsonl(builders.codex_session_path(home / ".codex"), builders.sample_codex())
    )
    result = runner.invoke(app, ["doctor", "--agent", "codex", "--file", str(codex_file)])
    assert result.exit_code == 0, result.output
    assert "response_item / message" in result.output and "events" in result.output

    claude_file = builders.write_jsonl(
        builders.claude_session_path(home / ".claude" / "projects"), builders.sample_claude_main()
    )
    result = runner.invoke(app, ["doctor", "--file", str(claude_file)])
    assert result.exit_code == 0 and "turns" in result.output

    result = runner.invoke(app, ["doctor", "--file", str(cocomem_home.home / "x.txt")])
    assert result.exit_code == 2 and "is not a claude-code session file" in result.output
    missing = claude_file.with_name("22222222-2222-4222-8222-222222222222.jsonl")
    result = runner.invoke(app, ["doctor", "--file", str(missing)])
    assert result.exit_code == 2 and f"{missing} cannot be read: No such file" in result.output
    result = runner.invoke(app, ["doctor", "--agent", "cursor", "--file", str(claude_file)])
    assert result.exit_code == 2 and "claude-code, codex" in result.output
    damaged = codex_file.with_name(codex_file.name.replace("10-00-00", "11-00-00"))
    damaged.write_bytes(b"not zstd at all")
    result = runner.invoke(app, ["doctor", "--agent", "codex", "--file", str(damaged)])
    assert result.exit_code == 2 and "cannot be decoded" in result.output
