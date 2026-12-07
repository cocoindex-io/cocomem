"""The shared read operations: what the CLI and the MCP server both run."""

from __future__ import annotations

import time

import pytest

import store_builder
from cocomem import ops
from cocomem.paths import Paths
from cocomem.settings import Settings, save_settings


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
