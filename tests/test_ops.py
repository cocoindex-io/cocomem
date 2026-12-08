"""The shared read operations: what the CLI and the MCP server both run."""

from __future__ import annotations

import time
from typing import Any

import pytest

import store_builder
from cocomem import ops
from cocomem.paths import Paths
from cocomem.settings import Settings, save_settings
from store_builder import Ev, add_session


def test_hook_brief_does_not_wait_for_a_slow_daemon(
    cocomem_home: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    save_settings(cocomem_home, Settings())
    store_builder.create_store(cocomem_home).close()

    def never_ready(paths: Paths, timeout_s: float = 10.0) -> list[str]:
        time.sleep(30)
        return ["warning: too late"]

    monkeypatch.setattr(ops, "ready_notes", never_ready)
    monkeypatch.setattr(ops, "HOOK_READY_BUDGET_S", 0.2)

    started = time.monotonic()
    outcome = ops.brief(hook=True, paths=cocomem_home)
    assert time.monotonic() - started < 5
    assert outcome.code == ops.EXIT_OK and outcome.notes == []


def test_search_options_reach_the_store(
    cocomem_home: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = "3f9a1c2b-aaaa-4222-8333-444444444444"
    conn = store_builder.create_store(cocomem_home)
    add_session(conn, session, [Ev("answer", f"dingo {i}") for i in range(6)])
    conn.close()
    save_settings(cocomem_home, Settings())
    monkeypatch.setenv("COCOMEM_NO_DAEMON", "1")

    def search(**options: Any) -> ops.Outcome:
        return ops.search("dingo", all_projects=True, paths=cocomem_home, **options)

    def seqs(outcome: ops.Outcome) -> list[int]:
        assert outcome.code == ops.EXIT_OK, outcome.text
        hits = [line for line in outcome.text.splitlines() if line.startswith(session[:8])]
        return [int(line.split()[0].split(":")[1]) for line in hits]

    assert seqs(search(sort="newest")) == [5, 4, 3, 2, 1, 0]
    paged = search(sort="oldest", limit=2, offset=2)
    assert seqs(paged) == [2, 3]
    assert paged.text.splitlines()[-1] == (
        "Hits 3-4 of 6, oldest first. A question about every match "
        "(how many, list all, in what order) "
        "needs the other 2: cocomem search dingo --all --sort oldest -n 2 --offset 4"
    )
    listed = search(listing=True, max_chars=80)
    assert seqs(listed) == [0]
    assert listed.text.splitlines()[-1] == (
        "Matches 1-1 of 6, oldest first. "
        "Next page: cocomem search dingo --all --list --max-chars 80 --offset 1"
    )
    assert seqs(search(sort="oldest", session=session, from_seq=2, to_seq=3)) == [2, 3]
    assert search(count=True).text == "6 events match."
    assert search(count=True, session=session, to_seq=1).text == "2 events match."
    assert search(count_by="kind").text.splitlines() == ["6 events match, in 1 kind.", "6  answer"]
    bad: list[dict[str, Any]] = [
        {"from_seq": 2},
        {"sort": "latest"},
        {"count_by": "week"},
        {"count": True, "offset": 1},
        {"listing": True, "limit": 5},
        {"max_chars": 100},
    ]
    for options in bad:
        refused = search(**options)
        assert refused.code == ops.EXIT_USAGE and refused.text, options
    nothing = ops.search(" ", all_projects=True, paths=cocomem_home)
    assert nothing.code == ops.EXIT_USAGE and "--instructions" in nothing.text
    instructions = ops.search("", instructions=True, all_projects=True, paths=cocomem_home)
    assert instructions.code == ops.EXIT_OK and "No prompt of the user" in instructions.text
