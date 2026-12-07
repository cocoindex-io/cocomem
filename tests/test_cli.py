"""The command line, end to end: setup, the read commands, and the settings commands."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

import builders
from cocomem import discovery
from cocomem.cli import app
from cocomem.daemon import client
from cocomem.paths import Paths
from cocomem.settings import load_settings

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
    assert data["exclude"] == {
        "paths": ["~/private/*"],
        "projects": ["github.com/a/b"],
        "sessions": [],
    }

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
    assert cocomem_home.settings.read_text() == saved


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
    assert "is not a claude-code session file" in result.output
